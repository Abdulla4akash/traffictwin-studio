"""Mobility support and nominal coverage per zone and time bin for one site plan.

An opt-in urban v2 step beside :func:`traffictwin.urban.spatial.count_cells`. It
reads one :class:`MobilityTrace`, one set of :class:`Zones` and one site plan, and
runs no tasks. Rows describe the exposure that the simulator's workload is drawn
from, so a reader can see how much presence stands behind each cell of a
simulated (``SIMULATED_EXPLORATORY``) result.

**Presence.** As in the simulator, a span (one pseudo-identified vehicle of the
trace) holds each sample's position until its next sample, and its last position
for one ``step_us``, clipped at the horizon ``duration_s``. A held interval is cut
at bin edges and credited to the zone of its position and each bin it overlaps.
Sample times must be whole, non-negative microseconds.

**Rows.** One row for every declared zone (``zones.ids``, then ``"outside"``) and
every half-open bin ``[k * bin_s, (k + 1) * bin_s)`` seconds after trace time zero,
empty cells included, in that order. :data:`SUPPORT_COLUMNS` are the only keys:

* ``span_s``: presence time in the cell, in seconds;
* ``covered_s``: the part of ``span_s`` whose held position lies within at least
  one site's nominal disc, ``math.hypot(x - site.x_m, y - site.y_m) <= coverage_m``
  as the simulator tests it, the edge included. Overlapping discs count once and
  outages are not deducted;
* ``spans``: how many spans have presence in the cell, each counted once however
  often it enters;
* ``expected_tasks``: ``rate * span_s``, the expected Poisson task count;
* ``low_support``: ``spans < min_spans``.

Time accumulates in integer microseconds. The ``span_s`` of all rows sum to the
trace's presence before the horizon, the quantity that the study planner multiplies
by ``rate``; any mismatch raises ``ValueError``. Rows never hold span names, site
identifiers, positions or times other than bin starts, and errors quote none.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Final

from traffictwin.env.model import MICROSECONDS, MobilityTrace, Rsu
from traffictwin.urban.spatial import MAX_DURATION_S, OUTSIDE, Zones

__all__ = [
    "MAX_RATE",
    "MAX_SITES",
    "MAX_SUPPORT_CELLS",
    "MIN_RATE",
    "SUPPORT_COLUMNS",
    "support_rows",
]

SUPPORT_COLUMNS: Final = (
    "zone_id",
    "bin_start_us",
    "span_s",
    "covered_s",
    "spans",
    "expected_tasks",
    "low_support",
)
MAX_SUPPORT_CELLS: Final = 150_000
"""Most zone and time-bin rows, ``"outside"`` included."""
MAX_SITES: Final = 256
MAX_SAMPLES: Final = 1_000_000
"""Most trace positions read."""
MAX_MIN_SPANS: Final = 1_000_000
MIN_RATE: Final = 0.001
MAX_RATE: Final = 2.0
"""Tasks per span per second, the bounds of the urban v1 settings."""

_MAX_WORK: Final = 20_000_000
"""Bound on distance tests plus held-interval pieces."""


def _whole(value: object, name: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low:,} to {high:,}")
    return value


def _finite(*values: object) -> bool:
    return all(
        isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        for value in values
    )


def _checked_sites(sites: object) -> tuple[Rsu, ...]:
    if isinstance(sites, str | bytes) or not isinstance(sites, Sequence):
        raise ValueError("sites must be a sequence of Rsu records")
    plan = tuple(sites)
    if not 1 <= len(plan) <= MAX_SITES:
        raise ValueError(f"a site plan needs 1 to {MAX_SITES} sites")
    if not all(isinstance(site, Rsu) for site in plan):
        raise ValueError("sites must be a sequence of Rsu records")
    if len({site.rsu_id for site in plan}) != len(plan):
        raise ValueError("site identifiers must be unique within a plan")
    if not all(_finite(site.x_m, site.y_m, site.coverage_m) for site in plan):
        raise ValueError("site positions and coverage must be finite metres")
    return plan


def _held(trace: MobilityTrace, name: str, horizon_us: int) -> list[tuple[int, int]]:
    """Return ``[start, stop)`` of each sample's hold before the horizon, in sample order.

    A sample is held until the next one and the last for one step, as
    :meth:`MobilityTrace.position` does. Holds that start at or after the horizon are
    omitted, so the list is a prefix of the samples.
    """
    times = trace.times_us[name]
    if not all(isinstance(t, int) and not isinstance(t, bool) and t >= 0 for t in times):
        raise ValueError("trace times must be whole, non-negative microseconds")
    end = trace.presence_us(name)[1]
    stops = (*times[1:], end)
    return [
        (start, min(stop, horizon_us))
        for start, stop in zip(times, stops, strict=True)
        if start < horizon_us
    ]


def support_rows(
    trace: MobilityTrace,
    zones: Zones,
    sites: Sequence[Rsu],
    *,
    duration_s: int,
    bin_s: int,
    rate: float,
    min_spans: int,
) -> list[dict[str, Any]]:
    """Return presence, nominal coverage and expected tasks for every zone and bin.

    ``bin_s`` must divide ``duration_s``. ``rate`` is tasks per span per second, from
    :data:`MIN_RATE` to :data:`MAX_RATE`. Rows follow the module contract. Raises
    ``ValueError`` for invalid arguments or when the work exceeds the bounds.
    """
    if not isinstance(trace, MobilityTrace):
        raise ValueError("trace must be a MobilityTrace")
    if not isinstance(zones, Zones):
        raise ValueError("zones must come from build_zones")
    plan = _checked_sites(sites)
    duration = _whole(duration_s, "duration_s", 1, MAX_DURATION_S)
    width = _whole(bin_s, "bin_s", 1, duration)
    if duration % width:
        raise ValueError("bin_s must divide duration_s")
    if not _finite(rate) or not MIN_RATE <= rate <= MAX_RATE:
        raise ValueError(f"rate must be a finite number from {MIN_RATE} to {MAX_RATE}")
    threshold = _whole(min_spans, "min_spans", 1, MAX_MIN_SPANS)

    order = (*zones.ids, OUTSIDE)
    bins = duration // width
    if bins * len(order) > MAX_SUPPORT_CELLS:
        raise ValueError(
            f"more than {MAX_SUPPORT_CELLS:,} zone and time bins; use a wider bin_s or fewer zones"
        )
    samples = sum(len(times) for times in trace.times_us.values())
    if samples > MAX_SAMPLES or samples * (len(plan) + 1) > _MAX_WORK:
        raise ValueError("the trace and site plan are too large to summarise; shorten the trace")

    horizon_us = duration * MICROSECONDS
    bin_us = width * MICROSECONDS
    held = [(name, _held(trace, name, horizon_us)) for name in trace.vehicles]
    pieces = sum(
        (stop - 1) // bin_us - start // bin_us + 1 for _, hold in held for start, stop in hold
    )
    if samples * (len(plan) + 1) + pieces > _MAX_WORK:
        raise ValueError("the trace crosses too many time bins to summarise; use a wider bin_s")

    zone_index = {zone_id: index for index, zone_id in enumerate(order)}
    span_us = [0] * (bins * len(order))
    covered_us = [0] * len(span_us)
    spans = [0] * len(span_us)
    for name, hold in held:
        xs, ys = trace.xs_m[name], trace.ys_m[name]
        visited: set[int] = set()
        for index, (start, stop) in enumerate(hold):
            x_m, y_m = xs[index], ys[index]
            row = zone_index[zones.locate(x_m, y_m)] * bins
            inside = any(
                math.hypot(x_m - site.x_m, y_m - site.y_m) <= site.coverage_m for site in plan
            )
            while start < stop:
                cell = row + start // bin_us
                piece = min(stop, (start // bin_us + 1) * bin_us) - start
                span_us[cell] += piece
                if inside:
                    covered_us[cell] += piece
                visited.add(cell)
                start += piece
        for cell in visited:
            spans[cell] += 1
    presence_us = 0
    for name in trace.vehicles:
        first, end = trace.presence_us(name)
        presence_us += max(0, min(end, horizon_us) - first)
    if sum(span_us) != presence_us or any(c > s for c, s in zip(covered_us, span_us, strict=True)):
        raise ValueError("support does not reconcile with the trace presence")

    rows: list[dict[str, Any]] = []
    for zone_number, zone_id in enumerate(order):
        for k in range(bins):
            cell = zone_number * bins + k
            seconds = span_us[cell] / MICROSECONDS
            rows.append(
                {
                    "zone_id": zone_id,
                    "bin_start_us": k * bin_us,
                    "span_s": seconds,
                    "covered_s": covered_us[cell] / MICROSECONDS,
                    "spans": spans[cell],
                    "expected_tasks": rate * seconds,
                    "low_support": spans[cell] < threshold,
                }
            )
    return rows
