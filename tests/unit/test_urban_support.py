"""Contract tests for per-zone, per-bin mobility support under one site plan.

Every vehicle is named ``PLATE-…`` and sites ``SITE-…`` so that the privacy
checks can assert that neither reaches a row or an error message.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("pyproj")

from traffictwin.env.model import MICROSECONDS, MobilityTrace, Rsu
from traffictwin.env.policies import AlwaysOffload, Ingress
from traffictwin.env.scenarios import scenario_from_mobility
from traffictwin.env.simulator import simulate
from traffictwin.env.study_plan import StudyPlan, _expected
from traffictwin.urban.mobility import MobilityManifest, import_mobility
from traffictwin.urban.spatial import OUTSIDE, Grid, Zones, build_zones, count_cells
from traffictwin.urban.support import MAX_SUPPORT_CELLS, SUPPORT_COLUMNS, support_rows

BNG = 27700
X0, Y0 = 384_000.0, 398_000.0
A = (X0 + 50, Y0 + 50)  # zone r00c00
B = (X0 + 150, Y0 + 50)  # zone r00c01
OUT = (X0 + 250, Y0 + 50)  # outside the grid
Sample = tuple[float, tuple[float, float]]  # seconds, position


def zones() -> Zones:
    return build_zones(BNG, grid=Grid(x_m=X0, y_m=Y0, size_m=100.0, columns=2, rows=1))


def site(x: float, y: float, coverage: float = 60.0, name: str = "SITE-1") -> Rsu:
    return Rsu(rsu_id=name, x_m=x, y_m=y, coverage_m=coverage)


def trace(spans: Mapping[str, Sequence[Sample]], step_s: float = 1.0) -> MobilityTrace:
    return MobilityTrace(
        source="test",
        step_us=round(step_s * MICROSECONDS),
        times_us={k: tuple(round(t * MICROSECONDS) for t, _ in v) for k, v in spans.items()},
        xs_m={k: tuple(p[0] for _, p in v) for k, v in spans.items()},
        ys_m={k: tuple(p[1] for _, p in v) for k, v in spans.items()},
    )


def parked(position: tuple[float, float], start: int, stop: int) -> list[Sample]:
    return [(float(t), position) for t in range(start, stop)]


def rows(
    mobility: MobilityTrace,
    sites: Sequence[Rsu] = (site(*A),),
    *,
    duration_s: int = 20,
    bin_s: int = 10,
    rate: float = 0.5,
    min_spans: int = 1,
) -> list[dict[str, Any]]:
    return support_rows(
        mobility,
        zones(),
        sites,
        duration_s=duration_s,
        bin_s=bin_s,
        rate=rate,
        min_spans=min_spans,
    )


def cell(result: Sequence[dict[str, Any]], zone_id: str, bin_start_s: int) -> dict[str, Any]:
    (found,) = [
        r for r in result if r["zone_id"] == zone_id and r["bin_start_us"] == bin_start_s * 10**6
    ]
    return found


def private(text: str) -> None:
    assert "PLATE" not in text and "SITE" not in text and "384" not in text


# Shape -----------------------------------------------------------------------------------


def test_every_zone_and_bin_has_one_row_in_stable_order() -> None:
    result = rows(trace({"PLATE-1": parked(A, 0, 3)}))
    assert [tuple(r) for r in result] == [SUPPORT_COLUMNS] * 6
    assert [(r["zone_id"], r["bin_start_us"]) for r in result] == [
        ("r00c00", 0),
        ("r00c00", 10_000_000),
        ("r00c01", 0),
        ("r00c01", 10_000_000),
        (OUTSIDE, 0),
        (OUTSIDE, 10_000_000),
    ]
    empty = cell(result, "r00c01", 0)
    assert empty == {
        "zone_id": "r00c01",
        "bin_start_us": 0,
        "span_s": 0.0,
        "covered_s": 0.0,
        "spans": 0,
        "expected_tasks": 0.0,
        "low_support": True,
    }
    assert cell(result, "r00c00", 0) | {"low_support": None} == {
        "zone_id": "r00c00",
        "bin_start_us": 0,
        "span_s": 3.0,
        "covered_s": 3.0,
        "spans": 1,
        "expected_tasks": 1.5,
        "low_support": None,
    }
    assert cell(result, "r00c00", 0)["low_support"] is False


def test_result_does_not_depend_on_span_or_site_order() -> None:
    spans = {"PLATE-1": parked(A, 0, 12), "PLATE-2": parked(B, 5, 15)}
    sites = [site(*A, name="SITE-1"), site(*B, coverage=10.0, name="SITE-2")]
    forward = rows(trace(spans), sites)
    backward = rows(trace(dict(reversed(spans.items()))), sites[::-1])
    assert forward == backward


# Presence accounting ---------------------------------------------------------------------


def test_held_positions_split_across_bins_and_zones() -> None:
    # A is held from 8.5 s to the next sample at 10.5 s; B for one step to 11.5 s.
    result = rows(trace({"PLATE-1": [(8.5, A), (10.5, B)]}))
    assert cell(result, "r00c00", 0)["span_s"] == 1.5
    assert cell(result, "r00c00", 10)["span_s"] == 0.5
    assert cell(result, "r00c01", 10)["span_s"] == 1.0
    assert [r["spans"] for r in result] == [1, 1, 0, 1, 0, 0]
    assert cell(result, "r00c01", 10)["covered_s"] == 0.0


def test_a_span_counts_once_per_cell_however_often_it_returns() -> None:
    result = rows(trace({"PLATE-1": [(0, A), (1, B), (2, A)], "PLATE-2": [(4, A)]}))
    assert cell(result, "r00c00", 0)["span_s"] == 3.0
    assert cell(result, "r00c00", 0)["spans"] == 2
    assert cell(result, "r00c01", 0)["spans"] == 1


def test_a_long_hold_counts_in_every_bin_it_crosses() -> None:
    result = rows(trace({"PLATE-1": [(5, A), (25, A)]}), duration_s=30)
    assert [cell(result, "r00c00", k)["span_s"] for k in (0, 10, 20)] == [5.0, 10.0, 6.0]
    assert [cell(result, "r00c00", k)["spans"] for k in (0, 10, 20)] == [1, 1, 1]


def test_exact_bin_and_zone_edges_belong_to_the_later_side() -> None:
    edge = (X0 + 100, Y0 + 50)  # the shared edge belongs to r00c01
    result = rows(trace({"PLATE-1": [(10, edge)]}))
    assert cell(result, "r00c01", 10)["span_s"] == 1.0
    assert sum(r["span_s"] for r in result) == 1.0


def test_hold_is_clipped_at_the_horizon_and_later_samples_ignored() -> None:
    result = rows(trace({"PLATE-1": [(19.5, A), (25, B)]}, step_s=2.0))
    assert cell(result, "r00c00", 10)["span_s"] == 0.5
    assert sum(r["span_s"] for r in result) == 0.5


def test_presence_outside_every_zone_has_the_outside_row() -> None:
    result = rows(trace({"PLATE-1": parked(OUT, 0, 4)}))
    assert cell(result, OUTSIDE, 0)["span_s"] == 4.0
    assert cell(result, OUTSIDE, 0)["spans"] == 1
    assert cell(result, OUTSIDE, 0)["covered_s"] == 0.0


def test_no_presence_before_the_horizon_gives_empty_rows() -> None:
    result = rows(trace({"PLATE-1": parked(A, 20, 25)}))
    assert all(r["span_s"] == r["covered_s"] == r["expected_tasks"] == 0.0 for r in result)
    assert all(r["spans"] == 0 and r["low_support"] is True for r in result)


def test_low_support_is_spans_below_the_threshold() -> None:
    mobility = trace({"PLATE-1": parked(A, 0, 2), "PLATE-2": parked(A, 0, 2)})
    assert cell(rows(mobility, min_spans=2), "r00c00", 0)["low_support"] is False
    assert cell(rows(mobility, min_spans=3), "r00c00", 0)["low_support"] is True


def test_support_sums_to_the_study_planner_presence() -> None:
    mobility = trace(
        {
            "PLATE-1": [(0.25, A), (3, B), (9.75, OUT)],
            "PLATE-2": parked(B, 12, 25),
            "PLATE-3": [(19.999999, A)],
        }
    )
    plan = StudyPlan(mobility_seeds=(), sites=(A,), duration_s=20, rate=0.5)
    result = rows(mobility, duration_s=20, bin_s=5, rate=0.5)
    planned = _expected(plan, mobility)
    assert math.isclose(math.fsum(r["expected_tasks"] for r in result), planned, rel_tol=1e-12)
    total_us = sum(round(r["span_s"] * MICROSECONDS) for r in result)
    assert total_us == round(planned / 0.5 * MICROSECONDS) == 10_500_000 + 8_000_000 + 1


# Coverage --------------------------------------------------------------------------------


def test_disc_edge_is_covered_and_just_beyond_is_not() -> None:
    sites = [site(*A, coverage=5.0)]
    on_edge = (A[0] + 3, A[1] + 4)  # math.hypot(3.0, 4.0) == 5.0
    beyond = (A[0] + 3, A[1] + 4.001)
    result = rows(trace({"PLATE-1": [(0, on_edge), (1, beyond)]}), sites)
    assert cell(result, "r00c00", 0)["span_s"] == 2.0
    assert cell(result, "r00c00", 0)["covered_s"] == 1.0


def test_overlapping_discs_count_covered_time_once() -> None:
    mobility = trace({"PLATE-1": parked(A, 0, 4), "PLATE-2": parked(B, 0, 4)})
    one = rows(mobility, [site(*A)])
    both = rows(mobility, [site(*A, name="SITE-1"), site(A[0] + 1, A[1], name="SITE-2")])
    assert cell(both, "r00c00", 0)["covered_s"] == cell(one, "r00c00", 0)["covered_s"] == 4.0
    union = rows(mobility, [site(*A, name="SITE-1"), site(*B, name="SITE-2")])
    assert sum(r["covered_s"] for r in union) == sum(r["span_s"] for r in union) == 8.0


def test_shifting_sites_moves_coverage_but_not_support() -> None:
    mobility = trace({"PLATE-1": parked(A, 0, 15), "PLATE-2": parked(B, 3, 20)})
    west = rows(mobility, [site(*A)])
    east = rows(mobility, [site(*B)])
    support = ("zone_id", "bin_start_us", "span_s", "spans", "expected_tasks", "low_support")
    assert [[r[k] for k in support] for r in west] == [[r[k] for k in support] for r in east]
    assert cell(west, "r00c00", 0)["covered_s"] == 10.0
    assert cell(west, "r00c01", 10)["covered_s"] == 0.0
    assert cell(east, "r00c00", 0)["covered_s"] == 0.0
    assert cell(east, "r00c01", 10)["covered_s"] == 10.0


def test_coverage_agrees_with_simulator_ingress() -> None:
    edge = (A[0] + 3, A[1] + 4)
    mobility = trace(
        {"PLATE-1": parked(A, 0, 20), "PLATE-2": parked(edge, 0, 20), "PLATE-3": parked(B, 0, 20)}
    )
    rsus = (site(*A, coverage=5.0),)
    scenario = scenario_from_mobility(
        "support", mobility, rsus, duration_s=20, arrival_rate_per_vehicle_s=2.0
    )
    run = simulate(scenario, seed=3, vehicle_policy=AlwaysOffload(), placement=Ingress())
    counts = count_cells(run.outcomes, mobility, zones(), 10, 20)
    support = rows(mobility, rsus, rate=2.0)
    by_cell: dict[tuple[str, int], dict[str, int]] = {}
    for row in counts:
        key = "covered" if row["ingress"] else "uncovered"
        entry = by_cell.setdefault((row["zone_id"], row["bin_start_us"]), {})
        entry[key] = entry.get(key, 0) + row["offered"]
    assert sum(r["offered"] for r in counts) > 100
    for row in support:
        entry = by_cell[(row["zone_id"], row["bin_start_us"])]
        if row["covered_s"] == row["span_s"] > 0:
            assert entry.get("uncovered", 0) == 0 and entry["covered"] > 0
        elif row["span_s"] > 0:
            assert row["covered_s"] == 0.0
            assert entry.get("covered", 0) == 0 and entry["uncovered"] > 0
        else:
            assert sum(entry.values()) == 0


# Imported traces -------------------------------------------------------------------------


def test_imported_gap_makes_two_spans_and_excludes_the_silence() -> None:
    start_s = int(datetime(2026, 1, 31, 8, tzinfo=UTC).timestamp())
    lines = ["vehicle_id,t_utc,x_m,y_m"]
    for offset in (*range(0, 4), *range(20, 23)):
        lines.append(f"PLATE-9,{start_s + offset},{A[0]},{A[1]}")
    manifest = MobilityManifest(
        source_class="synthetic",
        fleet_population="fixture shuttles",
        penetration=1.0,
        terms_reference="first-party fixture",
        wall_clock_start_utc="2026-01-31T08:00:00Z",
        gap_ceiling_s=5,
        speed_flag_mps=40.0,
        step_s=1,
        epsg=BNG,
        coordinates="xy",
    )
    imported = import_mobility(("\n".join(lines) + "\n").encode(), manifest)
    result = rows(imported.trace, duration_s=30, bin_s=30)
    assert cell(result, "r00c00", 0)["spans"] == 2
    assert cell(result, "r00c00", 0)["span_s"] == 7.0
    assert cell(result, "r00c00", 0)["covered_s"] == 7.0
    private(repr(result))


# Refusals --------------------------------------------------------------------------------


def _refused(match: str, mobility: object = None, **changes: object) -> None:
    arguments: dict[str, Any] = {
        "duration_s": 20,
        "bin_s": 10,
        "rate": 0.5,
        "min_spans": 1,
        "sites": [site(*A)],
        "zones": zones(),
    }
    arguments.update(changes)
    if mobility is None:
        mobility = trace({"PLATE-1": parked(A, 0, 3)})
    with pytest.raises(ValueError, match=match) as caught:
        support_rows(mobility, **arguments)  # type: ignore[arg-type]
    private(str(caught.value))


@pytest.mark.parametrize(
    ("match", "changes"),
    [
        ("duration_s", {"duration_s": 0}),
        ("duration_s", {"duration_s": 20.0}),
        ("bin_s", {"bin_s": True}),
        ("bin_s", {"bin_s": 21}),
        ("divide", {"bin_s": 3}),
        ("rate", {"rate": 0.0}),
        ("rate", {"rate": math.nan}),
        ("rate", {"rate": 2.5}),
        ("rate", {"rate": "0.5"}),
        ("min_spans", {"min_spans": 0}),
        ("min_spans", {"min_spans": True}),
        ("1 to 256 sites", {"sites": []}),
        ("unique", {"sites": [site(*A), site(*B)]}),
        ("Rsu records", {"sites": [(A[0], A[1], 60.0)]}),
        ("Rsu records", {"sites": "SITE-1"}),
        ("finite", {"sites": [site(*A, coverage=math.inf)]}),
        ("finite", {"sites": [site(math.nan, A[1])]}),
        ("build_zones", {"zones": "zones"}),
        ("150,000", {"duration_s": 31 * 86_400, "bin_s": 1}),
    ],
)
def test_invalid_arguments_are_refused(match: str, changes: dict[str, Any]) -> None:
    _refused(match, **changes)


def test_cell_cap_is_150k() -> None:
    assert MAX_SUPPORT_CELLS == 150_000
    _refused("150,000", duration_s=50_001, bin_s=1)  # 3 zones x 50,001 bins
    assert len(rows(trace({"PLATE-1": [(0, A)]}), duration_s=50_000, bin_s=1)) == 150_000


def test_trace_times_must_be_whole_non_negative_microseconds() -> None:
    _refused("microseconds", trace({"PLATE-1": [(-1.0, A)]}))
    fractional = MobilityTrace(
        source="test",
        step_us=MICROSECONDS,
        times_us={"PLATE-1": (0.5,)},  # type: ignore[dict-item]
        xs_m={"PLATE-1": (A[0],)},
        ys_m={"PLATE-1": (A[1],)},
    )
    _refused("microseconds", fractional)


def test_non_trace_and_non_finite_positions_are_refused() -> None:
    _refused("MobilityTrace", {"PLATE-1": [(0, A)]})
    _refused("finite", trace({"PLATE-1": [(0, (math.inf, A[1]))]}))


def test_work_bounds_refuse_before_summarising() -> None:
    many_sites = [site(*A, name=f"SITE-{i}") for i in range(256)]
    _refused("too large", trace({"PLATE-1": parked(A, 0, 80_000)}), sites=many_sites)
    long_holds = trace({f"PLATE-{i}": [(0, A), (49_999, A)] for i in range(401)})
    _refused("too many time bins", long_holds, duration_s=50_000, bin_s=1)
