"""P95/P99 investigation reproduces the engine's recorded values from its own population."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction

import pytest

from traffictwin.canonical.records import TaskRecord
from traffictwin.evidence.availability import EvidenceStatus
from traffictwin.metrics.statistics import percentile_linear
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.task_timeline import TaskOutcome
from traffictwin.ui.services import validate_bundle_for_ui
from traffictwin.ui.services.latency_investigation import (
    NEIGHBOURS,
    TAIL_LIMIT,
    PercentileLabel,
    RecordedPercentile,
    build_latency_investigation,
    distribution,
    format_weight,
    investigate,
    ranked_rows,
    recorded_percentile,
)
from traffictwin.ui.services.metrics import compute_run_metrics_for_ui
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.task_drilldown import DrilldownTask, build_task_drilldown


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, BundleAnalysis]:
    root = tmp_path_factory.mktemp("latency")
    return {
        name: validate_bundle_for_ui(write_synthetic_bundle(preset_config(name), root / name))
        for name in ("stressed_demand", "baseline")
    }


def _with_tasks(analysis: BundleAnalysis, tasks: list[TaskRecord]) -> BundleAnalysis:
    validation = analysis.validation
    changed = replace(
        validation, canonical=validation.canonical.model_copy(update={"tasks": tasks})
    )
    return replace(analysis, validation=changed, metrics=compute_run_metrics_for_ui(changed))


def _task(
    i: int, latency: float | None, outcome: TaskOutcome = TaskOutcome.ON_TIME
) -> DrilldownTask:
    return DrilldownTask(
        index=i,
        task_id=f"task-{i:03d}",
        vehicle_id=f"veh-{i % 7}",
        task_class="T1",
        decision="local",
        rsu_target=None,
        arrival_s=float(i),
        completion_s=None if outcome is TaskOutcome.INCOMPLETE else float(i) + 1,
        latency_ms=latency,
        deadline_ms=1e9,
        outcome=outcome,
        drop_reason=None,
        source_row=1000 + i,
    )


def _recorded(label: PercentileLabel, values: list[float]) -> RecordedPercentile:
    fraction = 0.95 if label == "P95" else 0.99
    key = f"task.latency.{label.lower()}_ms"
    return RecordedPercentile(
        label, key, percentile_linear(values, fraction), len(values), "available"
    )


@pytest.mark.parametrize(
    ("name", "label", "n", "position", "lower_weight"),
    [
        ("stressed_demand", "P95", 12, Fraction(1145, 100), Fraction(55, 100)),
        ("stressed_demand", "P99", 12, Fraction(1189, 100), Fraction(11, 100)),
        ("baseline", "P95", 31, Fraction(2950, 100), Fraction(1, 2)),
        ("baseline", "P99", 31, Fraction(3070, 100), Fraction(3, 10)),
    ],
)
def test_reproduces_recorded_engine_values(
    runs: dict[str, BundleAnalysis],
    name: str,
    label: PercentileLabel,
    n: int,
    position: Fraction,
    lower_weight: Fraction,
) -> None:
    analysis = runs[name]
    assert analysis.metrics is not None
    metric = analysis.metrics.by_key()[f"task.latency.{label.lower()}_ms"]
    item = build_latency_investigation(analysis, label)
    assert item.unavailable is None and item.matches_recorded
    assert item.recorded.value == metric.value and item.recorded.sample_size == n
    assert item.timed == n and item.recomputed == metric.value
    assert item.position == position and item.lower_weight == lower_weight
    assert item.upper_weight is not None
    assert item.lower_weight + item.upper_weight == 1
    lower, upper = item.lower, item.upper
    assert lower and upper and upper.position == lower.position + 1
    rebuilt = (
        float(item.lower_weight) * lower.latency_ms + float(item.upper_weight) * upper.latency_ms
    )
    assert rebuilt == pytest.approx(metric.value, rel=1e-12)
    # Every shown task is the canonical drill-down record, with distinct ID and source row.
    canonical = {t.index: t for t in build_task_drilldown(analysis).tasks}
    for ranked in (*item.contributors, *item.tail, *item.neighbourhood):
        assert canonical[ranked.task.index] == ranked.task
        assert ranked.task.task_id != str(ranked.task.source_row)
    assert [r.latency_ms for r in item.tail] == sorted(
        (r.latency_ms for r in item.tail), reverse=True
    )
    assert isinstance(metric.value, float)
    assert all(r.latency_ms >= metric.value for r in item.tail)
    assert len(item.neighbourhood) <= 2 * NEIGHBOURS + 2
    assert sum(b.count for b in item.distribution) == n


def test_exclusions_are_explicit(runs: dict[str, BundleAnalysis]) -> None:
    item = build_latency_investigation(runs["stressed_demand"], "P95")
    assert item.total_tasks == 54 and item.timed == 12
    assert item.exclusions is not None
    assert (item.exclusions.incomplete, item.exclusions.untimed, item.exclusions.invalid) == (
        42,
        0,
        0,
    )
    assert item.exclusions.incomplete_timed == 0 and not item.caveats


def test_untimed_invalid_and_unfinished_timed_follow_the_engine(
    runs: dict[str, BundleAnalysis],
) -> None:
    base = runs["baseline"]
    tasks = sorted(base.validation.canonical.tasks, key=lambda t: (t.arrival_time_s, t.task_id))
    completed = [i for i, t in enumerate(tasks) if t.completed]
    changed = list(tasks)
    changed[completed[0]] = tasks[completed[0]].model_copy(update={"latency_ms": None})
    changed[completed[1]] = tasks[completed[1]].model_copy(update={"latency_ms": -5.0})
    changed[completed[2]] = tasks[completed[2]].model_copy(
        update={"completed": False, "latency_ms": 9999.0}
    )
    analysis = _with_tasks(base, changed)
    assert analysis.metrics is not None
    metric = analysis.metrics.by_key()["task.latency.p99_ms"]
    item = build_latency_investigation(analysis, "P99")
    assert item.matches_recorded and item.recorded.value == metric.value
    assert item.timed == metric.metadata["sample_count"] == 29
    ex = item.exclusions
    assert ex and (ex.untimed, ex.invalid, ex.incomplete_timed) == (1, 1, 1)
    assert any("unfinished tasks carry a recorded latency" in c for c in item.caveats)
    # The unfinished-but-timed task is the slowest and therefore in the tail.
    assert item.tail[0].latency_ms == 9999.0
    assert item.tail[0].task.outcome is TaskOutcome.INCOMPLETE


def test_engine_ties_are_reported(runs: dict[str, BundleAnalysis]) -> None:
    base = runs["baseline"]
    tasks = [
        t.model_copy(update={"latency_ms": 100.0}) if t.latency_ms else t
        for t in base.validation.canonical.tasks
    ]
    analysis = _with_tasks(base, tasks)
    item = build_latency_investigation(analysis, "P95")
    assert item.matches_recorded and item.recorded.value == 100.0
    assert all(r.ties == item.timed for r in item.contributors)
    assert item.tail_total == item.timed and len(item.tail) == item.timed
    assert len(item.distribution) == 1 and item.distribution[0].count == item.timed
    positions = [r.position for r in item.tail]
    assert positions == sorted(positions, reverse=True)  # Deterministic tie order.


def test_whole_position_single_contributor_and_bounds() -> None:
    tasks = [_task(i, float(i * 10)) for i in range(21)]
    item = investigate(tasks, _recorded("P95", [t.latency_ms or 0.0 for t in tasks]))
    assert item.position == 20 and item.lower == item.upper
    assert len(item.contributors) == 1 and item.lower_weight == 1
    assert item.contributors[0].latency_ms == 190.0
    rows = ranked_rows(item.neighbourhood, item)
    assert [r["Weight"] for r in rows if r["Weight"]] == ["1"]
    assert {r["Source row"] for r in rows}.isdisjoint({r["Task"] for r in rows})

    many = [_task(i, float(i)) for i in range(400)]
    large = investigate(many, _recorded("P95", [float(i) for i in range(400)]))
    assert large.tail_total == 20 and len(large.tail) == 20
    assert len(large.neighbourhood) == 2 * NEIGHBOURS + 2
    flat = [_task(i, 1.0) for i in range(300)]
    full = investigate(flat, _recorded("P99", [1.0] * 300))
    assert full.tail_total == 300 and len(full.tail) == TAIL_LIMIT


def test_single_timed_task() -> None:
    tasks = [_task(0, 42.0), _task(1, None, TaskOutcome.INCOMPLETE)]
    item = investigate(tasks, _recorded("P99", [42.0]))
    assert item.matches_recorded and item.position == 1 and item.contributors[0].latency_ms == 42.0
    assert item.exclusions and item.exclusions.incomplete == 1


def test_mismatched_or_missing_records_refuse(runs: dict[str, BundleAnalysis]) -> None:
    tasks = [_task(i, float(i)) for i in range(10)]
    good = _recorded("P95", [float(i) for i in range(10)])
    wrong_n = investigate(tasks, replace(good, sample_size=11))
    assert wrong_n.unavailable and "11" in wrong_n.unavailable and wrong_n.lower is None
    wrong_value = investigate(tasks, replace(good, value=(good.value or 0) + 1))
    assert wrong_value.unavailable and not wrong_value.matches_recorded and not wrong_value.tail

    analysis = runs["baseline"]
    assert analysis.metrics is not None
    stale = analysis.metrics.model_copy(update={"input_fingerprint": "other"})
    assert "different source" in (
        recorded_percentile(replace(analysis, metrics=stale), "P95").unavailable or ""
    )
    assert recorded_percentile(replace(analysis, metrics=None), "P99").unavailable
    redefined = analysis.metrics.model_copy(
        update={
            "results": [
                m.model_copy(update={"metadata": {**m.metadata, "percentile_fraction": 0.9}})
                if m.metric_key == "task.latency.p95_ms"
                else m
                for m in analysis.metrics.results
            ]
        }
    )
    assert "different percentile" in (
        recorded_percentile(replace(analysis, metrics=redefined), "P95").unavailable or ""
    )
    with pytest.raises(ValueError):
        build_latency_investigation(analysis, "P50")  # type: ignore[arg-type]


def test_unavailable_metrics_and_empty_evidence(runs: dict[str, BundleAnalysis]) -> None:
    base = runs["baseline"]
    untimed = _with_tasks(
        base, [t.model_copy(update={"latency_ms": None}) for t in base.validation.canonical.tasks]
    )
    item = build_latency_investigation(untimed, "P95")
    assert item.unavailable and "no task has a recorded latency" in item.unavailable
    assert item.timed == 0 and item.exclusions and item.exclusions.untimed == 31

    empty = build_latency_investigation(_with_tasks(base, []), "P99")
    assert empty.unavailable == "This run has no task records."

    validation = base.validation
    partial_validation = replace(
        validation,
        evidence=validation.evidence.model_copy(update={"tasks": EvidenceStatus.PARTIAL}),
    )
    partial = replace(
        base, validation=partial_validation, metrics=compute_run_metrics_for_ui(partial_validation)
    )
    item = build_latency_investigation(partial, "P95")
    assert item.unavailable and "partly available" in item.unavailable
    assert any("incomplete" in c for c in item.caveats)

    rejected = replace(base, validation=replace(validation, manifest=None))
    assert build_latency_investigation(rejected, "P95").unavailable


def test_distribution_and_weight_formatting() -> None:
    bins = distribution([0.0, 1.0, 2.0, 10.0], bins=5)
    assert [b.count for b in bins] == [2, 1, 0, 0, 1] and bins[-1].high_ms == 10.0
    assert distribution([]) == ()
    assert format_weight(Fraction(55, 100)) == "0.55" and format_weight(Fraction(1)) == "1"
    assert format_weight(Fraction(0)) == "0" and format_weight(Fraction(1, 3)) == "1/3"


def test_empty_population_with_recorded_value_refuses() -> None:
    item = investigate([], _recorded("P95", [1.0]))
    assert item.unavailable and item.timed == 0
