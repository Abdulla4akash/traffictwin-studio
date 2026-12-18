"""Per-site service ledger for one fixed-capacity urban simulation run.

:func:`service_ledger` turns the outcomes of one finished run into aggregate counts
per roadside site and half-open time bin. It is opt-in and changes no urban v1
output. Every value is simulated and exploratory.

Two clocks are used:

* Counts (``arrivals`` to ``on_time``) belong to the bin in which the task was
  *created*, ``floor(task.arrival_us / bin_us)``, at its execution site
  (``outcome.target``). The simulator drains after the horizon, so a task created
  before the horizon is counted even when it arrives, is admitted or finishes later.
* ``busy_unit_s`` is the overlap of each admitted task's service interval
  ``[started_us, finished_us)`` with each *clock* bin, clipped to ``[0, duration)``.
  It is summed in integer microseconds and divided by 1,000,000 once.
  ``utilisation`` is ``busy_unit_us / (bin_us * units)`` with the site's fixed units.

Every offered task is in exactly one class:

* ``local`` decision with a completion: counted in ``offered_local`` (and
  ``local_on_time``). A ``local`` record without one is the simulator's placeholder
  for a task not yet created, so it is rejected; pass created tasks only.
* ``v2i`` decision with ``drop_reason == "channel_busy"``: ``channel_busy``.
* ``v2i`` that has no target yet, or was forwarded and has not reached its target:
  ``in_flight``.
* ``v2i`` that reached its target: one of that site's ``arrivals``, which is
  ``admitted + rejected_queue_full + rejected_unavailable``. ``forwarded_in`` counts
  the arrivals whose target differs from their ingress.

Hence ``offered_local + offered_v2i == offered_local + channel_busy + in_flight +
sum(arrivals)`` and the run's on-time total is ``sum(on_time) + local_on_time``.
Peer (``v2v``) decisions, unknown drop reasons and inconsistent times are rejected
rather than given a default. So is any admitted schedule that has more tasks in
service than the site's units, or more waiting than its waiting spaces.

The output names sites only. It holds no task, vehicle or position values, and error
messages name no identifiers.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from traffictwin.env.model import MICROSECONDS, Rsu
from traffictwin.env.simulator import TaskOutcome
from traffictwin.urban.spatial import MAX_BINS, MAX_DURATION_S, MAX_ZONE_BINS

__all__ = ["LEDGER_KEYS", "MAX_OUTCOMES", "SITE_LOAD_KEYS", "service_ledger"]

MAX_OUTCOMES: Final = 5_000_000
LEDGER_KEYS: Final = (
    "site_load",
    "local_on_time",
    "offered_local",
    "offered_v2i",
    "in_flight",
    "channel_busy",
)
SITE_LOAD_KEYS: Final = (
    "site_id",
    "bin_start_us",
    "arrivals",
    "admitted",
    "rejected_queue_full",
    "rejected_unavailable",
    "forwarded_in",
    "compute_completed",
    "on_time",
    "busy_unit_s",
    "utilisation",
)
_COUNTS: Final = SITE_LOAD_KEYS[2:9]
_REJECTS: Final = {"queue_full": "rejected_queue_full", "rsu_unavailable": "rejected_unavailable"}
_TIMES: Final = (
    "uploaded_us",
    "admitted_us",
    "started_us",
    "finished_us",
    "completion_us",
    "upload_started_us",
)


@dataclass
class _Site:
    units: int
    waiting_spaces: int
    counts: list[dict[str, int]]
    busy_us: list[int]
    full_bins: list[int]
    service: list[tuple[int, int]]
    waiting: list[tuple[int, int | None]]


def _bounded_int(value: object, name: str, limit: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= limit:
        raise ValueError(f"{name} must be an integer from 1 to {limit}")
    return value


def _check_times(outcome: TaskOutcome) -> None:
    for name in _TIMES:
        value = getattr(outcome, name)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError("an outcome has a non-integer time")
    created = outcome.task.arrival_us
    for name in _TIMES:
        value = getattr(outcome, name)
        if value is not None and value < created:
            raise ValueError("an outcome has a time before its task was created")
    if (outcome.started_us is None) != (outcome.finished_us is None):
        raise ValueError("an outcome has a start without a finish or a finish without a start")
    started, finished = outcome.started_us, outcome.finished_us
    if started is not None and finished is not None and finished <= started:
        raise ValueError("an outcome finishes before its service starts")
    if outcome.completion_us is not None:
        if outcome.finished_us is None or outcome.completion_us < outcome.finished_us:
            raise ValueError("an outcome completes before its service finishes")
        if outcome.drop_reason is not None:
            raise ValueError("an outcome is both completed and dropped")


def _peak(intervals: Sequence[tuple[int, int | None]]) -> int:
    """Return the largest number of open half-open intervals at any instant."""
    events: list[tuple[int, int]] = []
    for start, end in intervals:
        events.append((start, 1))
        if end is not None:
            events.append((end, -1))
    events.sort()  # at equal times a departure (-1) sorts before an arrival (+1)
    peak = level = 0
    for _, step in events:
        level += step
        peak = max(peak, level)
    return peak


def _add_busy(site: _Site, start: int, end: int, horizon_us: int, bin_us: int) -> None:
    """Add ``[start, end)`` clipped to the horizon to the clock bins it overlaps."""
    start, end = max(start, 0), min(end, horizon_us)
    if start >= end:
        return
    first, last = start // bin_us, (end - 1) // bin_us
    if first == last:
        site.busy_us[first] += end - start
        return
    site.busy_us[first] += (first + 1) * bin_us - start
    site.busy_us[last] += end - last * bin_us
    if last - first > 1:  # whole bins in between, applied once via a difference array
        site.full_bins[first + 1] += 1
        site.full_bins[last] -= 1


def service_ledger(
    outcomes: Sequence[TaskOutcome], sites: Sequence[Rsu], *, duration_s: int, bin_s: int
) -> dict[str, Any]:
    """Count one run's tasks by execution site and creation bin, and busy time by clock bin.

    ``bin_s`` must divide ``duration_s``; every task must be created in
    ``[0, duration_s)``. ``sites`` are the run's roadside units with fixed ``units``.
    Returns a dict with :data:`LEDGER_KEYS`. ``site_load`` has one row per site and
    bin, empty ones included, ordered by ``site_id`` then ``bin_start_us``, with
    :data:`SITE_LOAD_KEYS` in that order. Raises ``ValueError`` on invalid input.
    """
    duration = _bounded_int(duration_s, "duration_s", MAX_DURATION_S)
    width = _bounded_int(bin_s, "bin_s", duration)
    if duration % width:
        raise ValueError("bin_s must divide duration_s")
    bins = duration // width
    if isinstance(sites, (str, bytes)) or not isinstance(sites, Sequence) or not sites:
        raise ValueError("sites must be a non-empty sequence of Rsu records")
    if not all(isinstance(site, Rsu) for site in sites):
        raise ValueError("sites must be Rsu records")
    if len({site.rsu_id for site in sites}) != len(sites):
        raise ValueError("site identifiers must be unique")
    if bins > MAX_BINS or bins * len(sites) > MAX_ZONE_BINS:
        raise ValueError("too many site and time bins; use a wider bin_s or fewer sites")
    if isinstance(outcomes, (str, bytes)) or not isinstance(outcomes, Sequence):
        raise ValueError("outcomes must be a sequence of TaskOutcome records")
    if len(outcomes) > MAX_OUTCOMES:
        raise ValueError(f"at most {MAX_OUTCOMES} outcomes are supported")
    horizon_us = duration * MICROSECONDS
    bin_us = width * MICROSECONDS
    ledger = {
        site.rsu_id: _Site(
            units=site.units,
            waiting_spaces=site.waiting_spaces,
            counts=[dict.fromkeys(_COUNTS, 0) for _ in range(bins)],
            busy_us=[0] * bins,
            full_bins=[0] * (bins + 1),
            service=[],
            waiting=[],
        )
        for site in sites
    }
    seen: set[int] = set()
    totals = dict.fromkeys(LEDGER_KEYS[1:], 0)
    on_time_total = 0
    for outcome in outcomes:
        if not isinstance(outcome, TaskOutcome):
            raise ValueError("outcomes must be TaskOutcome records")
        task = outcome.task
        if task.index in seen:
            raise ValueError("outcomes repeat a task; each task must be counted once")
        seen.add(task.index)
        created = task.arrival_us
        if not isinstance(created, int) or isinstance(created, bool):
            raise ValueError("a task has a non-integer creation time")
        if not 0 <= created < horizon_us:
            raise ValueError("a task was created outside [0, duration_s)")
        _check_times(outcome)
        on_time = outcome.on_time
        on_time_total += on_time
        reason = outcome.drop_reason
        if outcome.decision == "local":
            if outcome.ingress is not None or outcome.target is not None or reason is not None:
                raise ValueError("a local outcome has an ingress, a target or a drop reason")
            if outcome.completion_us is None:
                raise ValueError("a local outcome has no service record; was the task created?")
            totals["offered_local"] += 1
            totals["local_on_time"] += on_time
            continue
        if outcome.decision != "v2i":
            raise ValueError("an outcome has an unsupported decision; expected local or v2i")
        totals["offered_v2i"] += 1
        if outcome.ingress not in ledger:
            raise ValueError("a v2i outcome has no ingress or an unknown ingress")
        if reason == "channel_busy":
            if outcome.target is not None or outcome.uploaded_us is not None:
                raise ValueError("a channel_busy outcome has an upload or a target")
            totals["channel_busy"] += 1
            continue
        target = outcome.target
        reached = outcome.admitted_us is not None or reason is not None
        if target is None or (target != outcome.ingress and not reached):
            if reached or outcome.started_us is not None or outcome.completion_us is not None:
                raise ValueError("an in-flight outcome has an admission, a drop or a service")
            totals["in_flight"] += 1
            continue
        site = ledger.get(target)
        if site is None:
            raise ValueError("an outcome has an unknown target site")
        if not reached:
            raise ValueError("an outcome placed at its ingress was neither admitted nor dropped")
        counts = site.counts[created // bin_us]
        counts["arrivals"] += 1
        counts["forwarded_in"] += target != outcome.ingress
        if reason is not None:
            column = _REJECTS.get(reason)
            if column is None:
                raise ValueError("an outcome has an unsupported drop reason")
            if outcome.admitted_us is not None or outcome.started_us is not None:
                raise ValueError("a rejected outcome was also admitted or served")
            counts[column] += 1
            continue
        admitted = outcome.admitted_us
        assert admitted is not None
        counts["admitted"] += 1
        counts["compute_completed"] += outcome.completion_us is not None
        counts["on_time"] += on_time
        started, finished = outcome.started_us, outcome.finished_us
        if started is not None and started < admitted:
            raise ValueError("an outcome starts service before it is admitted")
        if started is None or started > admitted:
            site.waiting.append((admitted, started))
        if started is not None and finished is not None:
            site.service.append((started, finished))
            _add_busy(site, started, finished, horizon_us, bin_us)
    rows: list[dict[str, Any]] = []
    for site_id in sorted(ledger):
        site = ledger[site_id]
        if _peak(site.service) > site.units:
            raise ValueError("a site served more tasks at once than its compute units")
        if _peak(site.waiting) > site.waiting_spaces:
            raise ValueError("a site held more waiting tasks than its waiting spaces")
        whole = 0
        for index in range(bins):
            whole += site.full_bins[index]
            busy_us = site.busy_us[index] + whole * bin_us
            rows.append(
                {
                    "site_id": site_id,
                    "bin_start_us": index * bin_us,
                    **site.counts[index],
                    "busy_unit_s": busy_us / MICROSECONDS,
                    "utilisation": busy_us / (bin_us * site.units),
                }
            )
    arrivals = sum(row["arrivals"] for row in rows)
    if totals["offered_v2i"] != totals["channel_busy"] + totals["in_flight"] + arrivals:
        raise ValueError("site counts do not reconcile with the offered tasks")
    if on_time_total != sum(row["on_time"] for row in rows) + totals["local_on_time"]:
        raise ValueError("site on-time counts do not reconcile with the run")
    return {"site_load": rows, **totals}
