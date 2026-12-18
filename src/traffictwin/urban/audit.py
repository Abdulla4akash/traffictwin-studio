"""Optional deep consistency audit of an urban study report or package.

``verify_package`` proves that a ZIP is the exact canonical encoding of a report
whose digests and schemas hold. This module goes further for a package received
independently: it re-derives what the report's own frozen protocol implies and
checks that the tables agree with it and with each other.

* ``runs`` hold exactly one row per declared trace, seed, policy, age, variant and
  outage state. Runs of one trace and seed share the task digest and offered count;
  runs of one trace and condition share the scenario digest.
* ``class_counts`` hold every declared task class for every run and add up to it.
  A class's offered count is the same across policies and conditions.
* ``cells`` cover every zone and time bin of every run, carry the declared clock,
  break drops down exactly, add up to their run and have the same offered count
  per origin zone and bin under every policy.
* Rates and statuses follow from the counts.
* ``effects``, ``trace_means`` and ``method`` equal a fresh
  :func:`traffictwin.urban.inference.blocked_effects` over the runs and cells.

This checks arithmetic and internal consistency only. It says nothing about
authenticity or who produced a report, and a consistent report is not thereby
true: no study is executed and no input trajectory is consulted. Work is bounded
up front by the same run, cell and contrast budgets the study runner enforces.
Errors name a table and a row position, never a value.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable
from datetime import datetime, timedelta
from itertools import product
from typing import Any, Final
from zoneinfo import ZoneInfo

from traffictwin.env.study_plan import canonical
from traffictwin.urban import package
from traffictwin.urban.design import Design
from traffictwin.urban.inference import CELL_KEYS, RUN_KEYS, blocked_effects
from traffictwin.urban.protocol import MAX_CELLS
from traffictwin.urban.spatial import OUTSIDE

__all__ = ["LIMITATIONS", "audit_package", "audit_report"]

LIMITATIONS: Final = (
    "Checks arithmetic and internal consistency against the report's own protocol only. "
    "It does not establish authenticity, origin or truth: no study is executed and no "
    "input is consulted, so a consistent fabricated report would pass."
)
CHECKS: Final = (
    "run_grid",
    "paired_task_inputs",
    "class_totals",
    "cell_layout_and_clock",
    "cell_totals_and_drops",
    "origin_bin_denominators",
    "rates_and_statuses",
    "recomputed_effects",
)
MICROSECONDS: Final = 1_000_000
MAX_CLASSES: Final = 16
# Every run has at least one cell, so the runner's cell cap also caps runs.
MAX_RUNS: Final = MAX_CELLS
MAX_TICKS: Final = 12_000_000
MAX_CONTRAST_WORK: Final = 12_000_000
MAX_EFFECT_ROWS: Final = MAX_CONTRAST_WORK // 1000  # At least 1000 repetitions per row.
MAX_TRACE_MEAN_ROWS: Final = MAX_EFFECT_ROWS * 40  # At most 40 traces per contrast.
ROW_LIMITS: Final = {
    "runs": MAX_RUNS,
    "cells": MAX_CELLS,
    "class_counts": MAX_RUNS * MAX_CLASSES,
    "effects": MAX_EFFECT_ROWS,
    "trace_means": MAX_TRACE_MEAN_ROWS,
}
DROPS: Final = (
    "dropped_queue_full",
    "dropped_rsu_unavailable",
    "dropped_channel_busy",
    "dropped_other",
)
KEY: Final = ("trace", "seed", "policy", "age_ms", "variant", "outage")
RunKey = tuple[int, int, str, int, str, bool]


def _key(row: dict[str, Any]) -> RunKey:
    return (row["trace"], row["seed"], row["policy"], row["age_ms"], row["variant"], row["outage"])


def _counts(row: dict[str, Any]) -> tuple[int, int, int]:
    return row["offered"], row["on_time"], row["dropped"]


def _check_counts(name: str, index: int, row: dict[str, Any], *, status: bool) -> None:
    """On-time and dropped tasks are disjoint; the rate and status follow the counts."""
    offered, on_time, dropped = _counts(row)
    if on_time + dropped > offered:
        raise ValueError(f"{name}[{index}]: on-time and dropped tasks exceed those offered")
    rate = row["on_time_rate"]
    expected = on_time / offered if offered else None
    if rate != expected or type(rate) is not type(expected):
        raise ValueError(f"{name}[{index}]: on_time_rate does not follow from the counts")
    if status and row["status"] != ("complete" if offered else "no_offers"):
        raise ValueError(f"{name}[{index}]: status does not follow from the offered count")


def _same(name: str, what: str, items: Iterable[tuple[Hashable, object]]) -> None:
    """Every item sharing a group must carry the same value."""
    seen: dict[Hashable, object] = {}
    for group, value in items:
        if seen.setdefault(group, value) != value:
            raise ValueError(f"{name}: {what}")


def _bound_rows(report: object) -> None:
    if not isinstance(report, dict):
        raise ValueError("Report must be an object")
    for name, limit in ROW_LIMITS.items():
        rows = report.get(name)
        if isinstance(rows, list) and len(rows) > limit:
            raise ValueError(f"{name}: more than {limit:,} rows exceeds the audit budget")


def _budget(design: Design, zones: int) -> None:
    """Mirror the runner's budget so a tiny report cannot declare unbounded work."""
    settings = design.settings
    states = 2 if settings.outages else 1
    conditions = len(settings.ages_ms) * len(settings.variants) * states
    runs = len(settings.contexts) * settings.seeds_per_trace * len(settings.policies) * conditions
    bins = settings.duration_s // settings.bin_s
    contrasts = (len(settings.policies) - 1) * conditions * (zones + 2)
    if (
        runs > MAX_RUNS
        or (settings.duration_s + 1) * len(design.sites) * runs > MAX_TICKS
        or runs * (zones + 1) * bins > MAX_CELLS
        or contrasts * (1 + len(settings.weights)) * settings.repetitions > MAX_CONTRAST_WORK
    ):
        raise ValueError("Protocol: declared design exceeds the audit run, cell or contrast budget")


def _declared_runs(design: Design) -> set[RunKey]:
    settings = design.settings
    states = (False, True) if settings.outages else (False,)
    keys: set[RunKey] = set()
    for index in range(len(settings.contexts)):
        first = settings.first_seed + index * settings.seeds_per_trace
        for seed, policy, age, variant, outage in product(
            range(first, first + settings.seeds_per_trace),
            settings.policies,
            settings.ages_ms,
            settings.variants,
            states,
        ):
            keys.add((index + 1, seed, policy, age, variant, outage))
    return keys


def _check_runs(rows: list[dict[str, Any]], design: Design) -> dict[RunKey, tuple[int, int, int]]:
    totals: dict[RunKey, tuple[int, int, int]] = {}
    for index, row in enumerate(rows):
        key = _key(row)
        if key in totals:
            raise ValueError(f"runs[{index}]: repeats an earlier run key")
        totals[key] = _counts(row)
        _check_counts("runs", index, row, status=True)
    if set(totals) != _declared_runs(design):
        raise ValueError(
            "runs: keys differ from the declared traces, seeds, policies, ages, variants "
            "and outages"
        )
    _same(
        "runs",
        "paired runs of one trace and seed differ in task digest or offered count",
        (((row["trace"], row["seed"]), (row["tasks_sha256"], row["offered"])) for row in rows),
    )
    _same(
        "runs",
        "runs of one trace and condition differ in scenario digest",
        (
            ((row["trace"], row["age_ms"], row["variant"], row["outage"]), row["scenario_sha256"])
            for row in rows
        ),
    )
    return totals


def _check_classes(
    rows: list[dict[str, Any]], design: Design, runs: dict[RunKey, tuple[int, int, int]]
) -> None:
    names = [demand.name for demand in design.classes]
    sums: dict[RunKey, list[int]] = {key: [0, 0, 0] for key in runs}
    seen: set[tuple[RunKey, str]] = set()
    for index, row in enumerate(rows):
        key = _key(row)
        if key not in runs or (key, row["task_class"]) in seen:
            raise ValueError(f"class_counts[{index}]: unknown run or repeated task class")
        seen.add((key, row["task_class"]))
        _check_counts("class_counts", index, row, status=False)
        for position, value in enumerate(_counts(row)):
            sums[key][position] += value
    if len(seen) != len(runs) * len(names):
        raise ValueError("class_counts: every run needs one row per declared task class")
    if any(tuple(sums[key]) != totals for key, totals in runs.items()):
        raise ValueError("class_counts: class rows do not add up to their run totals")
    _same(
        "class_counts",
        "a task class has different offered counts across paired runs",
        (((row["trace"], row["seed"], row["task_class"]), row["offered"]) for row in rows),
    )


def _clock(design: Design, starts: list[datetime]) -> Callable[[int, int], tuple[str, str]]:
    local = ZoneInfo(design.settings.time_zone)
    cache: dict[tuple[int, int], tuple[str, str]] = {}

    def clock(trace: int, start_us: int) -> tuple[str, str]:
        if (trace, start_us) not in cache:
            instant = starts[trace - 1] + timedelta(microseconds=start_us)
            utc = instant.isoformat().replace("+00:00", "Z")
            cache[trace, start_us] = (utc, instant.astimezone(local).isoformat())
        return cache[trace, start_us]

    return clock


def _check_cells(
    rows: list[dict[str, Any]],
    design: Design,
    zones: tuple[str, ...],
    starts: list[datetime],
    runs: dict[RunKey, tuple[int, int, int]],
) -> None:
    settings = design.settings
    bin_us = settings.bin_s * MICROSECONDS
    layout = frozenset(product(zones, range(0, settings.duration_s * MICROSECONDS, bin_us)))
    clock = _clock(design, starts)
    sums: dict[RunKey, list[int]] = {key: [0, 0, 0] for key in runs}
    found: dict[RunKey, dict[tuple[str, int], list[int]]] = {key: {} for key in runs}
    seen: set[tuple[RunKey, str, int, str]] = set()
    for index, row in enumerate(rows):
        where = f"cells[{index}]"
        key, place = _key(row), (row["zone_id"], row["bin_start_us"])
        if key not in runs:
            raise ValueError(f"{where}: has no matching run")
        if place not in layout or row["bin_s"] != settings.bin_s:
            raise ValueError(f"{where}: zone or time bin is outside the declared layout")
        if (key, *place, row["ingress"]) in seen:
            raise ValueError(f"{where}: repeats an earlier run, zone, bin and ingress")
        seen.add((key, *place, row["ingress"]))
        if (row["bin_start_utc"], row["bin_start_local"]) != clock(row["trace"], place[1]):
            raise ValueError(f"{where}: bin clock differs from the trace start and time zone")
        if row["dropped"] != sum(row[column] for column in DROPS):
            raise ValueError(f"{where}: drop reasons do not add up to the dropped count")
        _check_counts("cells", index, row, status=True)
        if not row["offered"] and row["ingress"]:
            raise ValueError(f"{where}: an empty cell must have no ingress")
        found[key].setdefault(place, []).append(row["offered"])
        for position, value in enumerate(_counts(row)):
            sums[key][position] += value
    for key, places in found.items():
        if set(places) != layout:
            raise ValueError("cells: a run does not cover every declared zone and time bin")
        if any(0 in offered and len(offered) > 1 for offered in places.values()):
            raise ValueError("cells: an empty zone and bin must have a single row")
        if tuple(sums[key]) != runs[key]:
            raise ValueError("cells: cell rows do not add up to their run totals")
    _same(
        "cells",
        "offered counts per origin zone and bin differ between policies",
        (
            ((key[0], key[1], *key[3:], place), sum(offered))
            for key, places in found.items()
            for place, offered in places.items()
        ),
    )


def _compare(name: str, report: list[Any], expected: list[Any]) -> None:
    if len(report) != len(expected):
        raise ValueError(f"{name}: row coverage differs from the recomputed analysis")
    for index, (row, fresh) in enumerate(zip(report, expected, strict=True)):
        if canonical(row) != canonical(fresh):
            raise ValueError(f"{name}[{index}]: differs from the recomputed analysis")


def audit_report(report: dict[str, Any]) -> dict[str, Any]:
    """Deep-check a report's internal consistency; return a JSON-safe summary.

    Raises ``ValueError`` naming the first inconsistent table (and row position)
    on any mismatch. See the module docstring for what is and is not checked.
    """
    _bound_rows(report)
    checked = package._check_report(report)
    design, traces, zone_ids, _ = package._check_protocol(checked["protocol"], checked)
    zones = (*sorted(zone_ids), OUTSIDE)
    _budget(design, len(zone_ids))
    runs = _check_runs(checked["runs"], design)
    _check_classes(checked["class_counts"], design, runs)
    starts = [datetime.fromisoformat(trace["start_utc"]) for trace in traces]
    _check_cells(checked["cells"], design, zones, starts, runs)
    settings = design.settings
    try:
        fresh = blocked_effects(
            [{field: row[field] for field in RUN_KEYS} for row in checked["runs"]],
            [{field: row[field] for field in CELL_KEYS} for row in checked["cells"]],
            contexts=settings.contexts,
            weights=settings.weights,
            baseline=settings.policies[0],
            repetitions=settings.repetitions,
            seed=settings.resampling_seed,
        )
    except ValueError:
        raise ValueError("runs: tables do not form a complete paired design") from None
    if canonical(checked["method"]) != canonical(fresh["method"]):
        raise ValueError("method: differs from the recomputed analysis")
    _compare("effects", checked["effects"], fresh["effects"])
    _compare("trace_means", checked["trace_means"], fresh["trace_means"])
    return {
        "valid": True,
        "report_sha256": checked["report_sha256"],
        "protocol_sha256": checked["protocol"]["protocol_sha256"],
        "evidence": checked["evidence"],
        "mobility_source_class": checked["mobility_source_class"],
        "runs": len(checked["runs"]),
        "cells": len(checked["cells"]),
        "class_counts": len(checked["class_counts"]),
        "effects": len(checked["effects"]),
        "trace_means": len(checked["trace_means"]),
        "checks": list(CHECKS),
        "limitations": LIMITATIONS,
    }


def audit_package(raw: bytes) -> dict[str, Any]:
    """Verify a package byte-exactly, then deep-check the report it encodes."""
    return audit_report(package.load_verified_report(raw))
