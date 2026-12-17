"""Task drill-down counts, filters, missingness and exact Replay handoff."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from traffictwin.evidence.availability import EvidenceStatus
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.task_timeline import TaskOutcome, TaskTimeline
from traffictwin.ui.services import validate_bundle_for_ui
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.task_drilldown import (
    TaskQuery,
    build_task_drilldown,
    filter_tasks,
    plan_replay_handoff,
    summary_label,
    task_label,
)


@pytest.fixture(scope="module")
def stressed(tmp_path_factory: pytest.TempPathFactory) -> BundleAnalysis:
    root = tmp_path_factory.mktemp("drill")
    return validate_bundle_for_ui(
        write_synthetic_bundle(preset_config("stressed_demand"), root / "stressed_demand")
    )


def test_counts_label_and_dropped_tasks_are_incomplete(stressed: BundleAnalysis) -> None:
    drill = build_task_drilldown(stressed)
    assert drill.trustworthy and drill.unavailable is None
    assert (len(drill.tasks), drill.completed, drill.incomplete) == (54, 12, 42)
    assert sum(drill.counts.values()) == 54
    assert drill.counts[TaskOutcome.INCOMPLETE] == 42
    assert summary_label(drill) == "Inspect 42 incomplete tasks · 12 of 54 completed"
    for task in drill.tasks:
        if task.drop_reason or task.completion_s is None:
            assert task.outcome is TaskOutcome.INCOMPLETE
    task = drill.tasks[26]
    assert task.arrival_s == 145.174 and task.outcome is TaskOutcome.INCOMPLETE
    assert task_label(task).startswith("145.174 s · veh-007 · ")


def test_filters_combine_and_empty_result_is_explicit(stressed: BundleAnalysis) -> None:
    drill = build_task_drilldown(stressed)
    late = filter_tasks(drill, TaskQuery(outcomes=frozenset({TaskOutcome.LATE})))
    assert all(t.outcome is TaskOutcome.LATE and t.completion_s is not None for t in late)
    both = filter_tasks(
        drill, TaskQuery(outcomes=frozenset({TaskOutcome.LATE, TaskOutcome.ON_TIME}))
    )
    assert len(both) == drill.counts[TaskOutcome.LATE] + drill.counts[TaskOutcome.ON_TIME]
    found = filter_tasks(
        drill,
        TaskQuery(
            outcomes=frozenset({TaskOutcome.INCOMPLETE}),
            text="VEH-007",
            task_class="T2",
            arrival_range=(145.0, 145.2),
        ),
    )
    assert [t.index for t in found] == [26]
    for rsu in drill.rsu_targets:
        assert all(t.rsu_target == rsu for t in filter_tasks(drill, TaskQuery(rsu_target=rsu)))
    assert filter_tasks(drill, TaskQuery(text="no-such-vehicle")) == ()
    assert len(filter_tasks(drill, TaskQuery())) == 54


def test_missing_and_untrustworthy_task_evidence(stressed: BundleAnalysis) -> None:
    validation = stressed.validation
    partial = replace(
        stressed,
        validation=replace(
            validation,
            evidence=validation.evidence.model_copy(update={"tasks": EvidenceStatus.PARTIAL}),
        ),
    )
    drill = build_task_drilldown(partial)
    assert not drill.trustworthy and drill.caveat and "partial" in drill.caveat
    assert summary_label(drill) == "Inspect 54 recorded tasks"
    empty = replace(
        stressed,
        validation=replace(
            validation, canonical=validation.canonical.model_copy(update={"tasks": []})
        ),
    )
    assert build_task_drilldown(empty).unavailable == "This run has no task records."
    rejected = replace(
        stressed,
        validation=replace(
            validation,
            report=validation.report.model_copy(update={"may_import": False}),
        ),
    )
    drill = build_task_drilldown(rejected)
    assert drill.unavailable and summary_label(drill) == "Inspect tasks"


def test_handoff_is_exact_paused_and_guarded(stressed: BundleAnalysis, tmp_path: Path) -> None:
    drill = build_task_drilldown(stressed)
    timeline = TaskTimeline(stressed.validation)
    plan = plan_replay_handoff(stressed, timeline, drill.tasks[26], playback_speed=2.0)
    assert plan is not None
    assert plan.index == 26 and plan.arrival_s == 145.174
    assert plan.fingerprint == stressed.validation.fingerprint
    assert plan.bundle_path == str(stressed.source_path)
    assert plan.follow_vehicle is True
    clock = plan.clock
    assert clock.current_timestamp_s == 145.174 and clock.playing is False
    assert clock.min_timestamp_s <= 145.174 <= clock.max_timestamp_s
    assert clock.playback_speed == 2.0
    # A stale selection from another row or source is refused, never redirected.
    stale = replace(drill.tasks[26], source_row=drill.tasks[25].source_row)
    assert plan_replay_handoff(stressed, timeline, stale) is None
    other = validate_bundle_for_ui(
        write_synthetic_bundle(preset_config("baseline"), tmp_path / "baseline")
    )
    assert plan_replay_handoff(other, timeline, drill.tasks[26]) is None
