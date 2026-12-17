"""Arrival pace sweep: engine equivalence, honest summaries and guarded inputs."""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from pathlib import Path

import pytest

from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.queue_capacity import (
    PACES,
    CapacitySweep,
    PacePoint,
    sweep_capacity,
    sweep_identity,
)
from traffictwin.synthetic.queue_lab import (
    BurstSource,
    Comparison,
    Offer,
    Plan,
    QueueSettings,
    _compare,
    compare_plans,
)
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.task_timeline import TaskTimeline

SMALL = QueueSettings(
    pace=1, server_mcycles_s=1, vehicle_mcycles_s=2, uplink_mbps=1, return_ms=1, waiting_spaces=1
)


def _workload() -> tuple[Offer, ...]:
    # 8 ms upload, 10 ms work, 1 ms return; 19 ms deadline. Gaps of 20 ms at 1×.
    return tuple(Offer(f"t{i}", f"v{i}", "a", i * 0.02, 19, 10000, 1000) for i in range(4))


def _small(cfg: QueueSettings = SMALL) -> Comparison:
    return _compare(_workload(), cfg, 0, "run", "fp", 0)


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> TaskTimeline:
    root: Path = tmp_path_factory.mktemp("bundles") / "stressed_demand"
    write_synthetic_bundle(preset_config("stressed_demand"), root)
    return TaskTimeline(validate_bundle(root))


def test_every_pace_matches_compare_plans_for_reference_and_selection(
    history: TaskTimeline,
) -> None:
    report = compare_plans(history, QueueSettings())
    sweep = sweep_capacity(report, 2)
    assert sweep.paces == PACES and sweep.plan == report.plans[2].plan
    for point in sweep.points:
        again = compare_plans(history, QueueSettings(pace=point.pace))
        assert point.reference_on_time == again.plans[0].successes
        assert point.selected_on_time == again.plans[2].successes
        assert len(point.selected_on_time) == 5
    summary = sweep.summary(90)
    assert summary.offers == report.plans[0].offers == 28
    assert summary.selected.passing == (1, 10, 50, 100, 200)
    assert summary.selected.fastest_meeting == 200 and summary.selected.first_failed == 500
    assert summary.reference.fastest_meeting is None and summary.reference.first_failed == 1


def test_anchor_and_same_offers_are_preserved(history: TaskTimeline) -> None:
    task = compare_plans(history, QueueSettings()).workload[10].task
    report = compare_plans(history, QueueSettings(pace=50), from_task=task)
    sweep = sweep_capacity(report, 1)
    assert sweep.start_task == report.workload[report.start].task
    assert sweep.offers == len(report.workload) - report.start
    again = compare_plans(history, QueueSettings(pace=1000), from_task=task)
    assert sweep.point(1000).selected_on_time == again.plans[1].successes


def test_rejections_counted_in_the_denominator_and_csv_is_exact() -> None:
    report = _small()
    sweep = sweep_capacity(report, 1, (1, 1000))
    slow, fast = sweep.points
    assert slow.reference_on_time[0] == 4 and slow.reference_rejected == (0,) * 5
    # 20 µs gaps: one in service and one waiting, so two uploads are turned away.
    assert fast.reference_rejected[0] == 2 and fast.reference_on_time[0] == 1
    assert sweep.plan == Plan(allow_local=True) and fast.selected_on_time[0] == 4
    rows = list(csv.DictReader(io.StringIO(sweep.to_csv(75))))
    assert len(rows) == 2 * 2 * 5
    for row in rows:
        on, late, rej = int(row["on_time"]), int(row["late"]), int(row["rejected"])
        assert on + late + rej == int(row["scored_offers"]) == 4
        assert row["sweep_id"] == sweep.sweep_id and row["source_fingerprint"] == "fp"
        assert row["case_meets_target"] == ("yes" if on * 100 >= 75 * 4 else "no")
    assert sweep.to_csv(75) == sweep.to_csv(75)
    assert '"pace"' not in rows[0]["schedule_settings"]
    unsafe = replace(sweep, run_id="=run", start_task=" +task")
    first = next(csv.DictReader(io.StringIO(unsafe.to_csv(75))))
    assert first["source_run"] == "'=run" and first["score_from_task"] == "' +task"


def test_identity_ignores_pace_target_and_costs_but_not_schedules() -> None:
    base = sweep_identity(_small(), 1)
    same = _small(SMALL.model_copy(update={"pace": 500, "target_percent": 10, "budget": 0}))
    assert sweep_identity(same, 1) == base
    assert sweep_identity(_small(SMALL.model_copy(update={"waiting_spaces": 3})), 1) != base
    assert sweep_identity(_small(), 2) != base
    other = _compare(_workload(), SMALL, 0, "run", "other", 0)
    assert sweep_identity(other, 1) != base


def test_burst_gapless_and_invalid_inputs_are_refused() -> None:
    report = _small()
    burst = replace(report, burst=BurstSource("n", "p", 1, 0.0))
    with pytest.raises(ValueError, match="burst"):
        sweep_capacity(burst, 1)
    flat = tuple(replace(o, arrival_s=0.0) for o in _workload())
    with pytest.raises(ValueError, match="no arrival gaps"):
        sweep_capacity(_compare(flat, SMALL, 0, "run", "fp", 0), 1)
    for which in (0, 99, True):
        with pytest.raises(ValueError):
            sweep_capacity(report, which)
    for paces in ((), (3,), (10, 1), (1, 1), (True,)):
        with pytest.raises(ValueError):
            sweep_capacity(report, 1, paces)
    with pytest.raises(ValueError, match="fingerprint"):
        sweep_capacity(replace(report, fingerprint=""), 1)
    sweep = sweep_capacity(report, 1, (1,))
    with pytest.raises(ValueError):
        sweep.summary(0)
    with pytest.raises(ValueError):
        sweep.point(10)


def test_non_monotone_passes_are_reported_without_interpolation() -> None:
    def point(pace: int, worst: int) -> PacePoint:
        return PacePoint(pace, (worst,) * 5, (worst, 10, 10, 10, 10), (0,) * 5, (0,) * 5)

    sweep = CapacitySweep(
        "id",
        "run",
        "fp",
        "t0",
        SMALL,
        1,
        Plan(1),
        10,
        (point(1, 10), point(10, 8), point(50, 9), point(100, 4)),
    )
    selected = sweep.summary(90).selected
    assert selected.passing == (1, 50) and selected.failing == (10, 100)
    assert selected.first_failed == 10 and selected.fastest_meeting == 50
    assert selected.recovered == (50,) and not selected.monotone
    assert sweep.summary(80).selected.monotone
    assert sweep.summary(80).selected.fastest_meeting == 50
