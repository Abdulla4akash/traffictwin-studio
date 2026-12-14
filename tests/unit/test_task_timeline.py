"""Exact joins, missing evidence and clock semantics for a single task."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from traffictwin.domain.enums import Decision
from traffictwin.ingestion.bundle import BundleValidationResult, validate_bundle
from traffictwin.rendering.task_timeline import card_html, trace_card
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.task_timeline import TaskOutcome, TaskTimeline, task_outcome


@pytest.fixture()
def run(tmp_path: Path) -> BundleValidationResult:
    return validate_bundle(
        write_synthetic_bundle(preset_config("stressed_demand"), tmp_path / "run")
    )


def test_clock_only_follows_arrivals_but_inspection_labels_subsequent_samples(
    run: BundleValidationResult,
) -> None:
    timeline = TaskTimeline(run)
    all_tasks = timeline.matching()
    assert len(all_tasks) == 54
    assert timeline.last_arrival((), 1000) is None
    assert timeline.last_arrival(all_tasks, 0) is None
    assert timeline.last_arrival(all_tasks, 145.1739) == 25
    assert timeline.last_arrival(all_tasks, 145.174) == 26
    assert timeline.last_arrival(all_tasks, 150) == 26
    assert timeline.last_arrival(timeline.matching(vehicle_id="veh-002"), 150) == 21
    assert timeline.matching(
        vehicle_id="veh-007", task_class="T2", outcome=TaskOutcome.INCOMPLETE
    ) == (26,)
    with pytest.raises(IndexError):
        timeline.trace(-1)
    with pytest.raises(IndexError):
        timeline.trace(54)
    trace = timeline.trace(26)
    assert trace.vehicle_id == "veh-007" and trace.rsu_id == "rsu-1"
    assert trace.arrival_s == 145.174 and trace.due_s == pytest.approx(145.424)
    assert trace.outcome is TaskOutcome.INCOMPLETE
    assert trace.completion_s is None and trace.latency_ms is None
    assert trace.drop_reason == "synthetic_deadline_miss"
    assert [(p.time_s, p.waiting) for p in trace.queue.before + trace.queue.after] == [
        (120, 4),
        (150, 4),
    ]
    assert [p.time_s for p in trace.vehicle.before + trace.vehicle.after] == [120, 150]
    card = trace_card(trace)
    assert [r.kind for r in card.entries] == [
        "vehicle",
        "queue",
        "arrival",
        "deadline",
        "vehicle",
        "queue",
    ]
    assert "25.174 s before" in card.entries[1].detail
    assert "4.826 s after" in card.entries[-1].detail
    assert "waiting time is unknown" in card.note
    assert str(run.source) not in json.dumps(asdict(trace))
    assert timeline.trace(21).outcome is TaskOutcome.ON_TIME
    assert timeline.trace(21).rsu_id is None and not timeline.trace(21).queue.before


def test_deadline_semantics_and_escaping(run: BundleValidationResult) -> None:
    task = run.canonical.tasks[0]
    task.completed = True
    task.latency_ms = task.deadline_ms
    assert task_outcome(task) is TaskOutcome.ON_TIME
    task.latency_ms += 0.001
    assert task_outcome(task) is TaskOutcome.LATE
    task.latency_ms = None
    assert task_outcome(task) is TaskOutcome.UNTIMED
    task.completed = False
    assert task_outcome(task) is TaskOutcome.INCOMPLETE
    malicious = '<img src="x" onerror="alert(1)">'
    task.task_id = malicious
    task.drop_reason = malicious
    run.canonical.vehicles[0].lane = malicious
    html = card_html(trace_card(TaskTimeline(run).trace(0)))
    assert malicious not in html and html.count("&lt;img") == 3


def test_joins_require_one_complete_exact_target_contract(run: BundleValidationResult) -> None:
    assert run.manifest is not None
    without = run.manifest.model_copy(update={"task_rsu_target_contract": None})
    unknown = TaskTimeline(replace(run, manifest=without)).trace(26)
    assert unknown.rsu_id is None and not unknown.queue.before and not unknown.queue.after
    assert unknown.queue_note and "does not declare" in unknown.queue_note
    run.canonical.tasks[0].target_id = "missing-rsu"
    incomplete = TaskTimeline(run).trace(26)
    assert incomplete.rsu_id is None and not incomplete.queue.before
    assert incomplete.queue_note and "unmatched" in incomplete.queue_note
    run.canonical.tasks[0].decision = Decision.V2V
    timeline = TaskTimeline(run)
    assert timeline.trace(26).rsu_id == "rsu-1"
    assert timeline.trace(0).rsu_id is None


def test_no_interpolation_or_cross_vehicle_or_cross_rsu_substitution(
    run: BundleValidationResult,
) -> None:
    tables = run.canonical
    tables.tasks[0].arrival_time_s = 0
    # Several vehicles and both RSUs share time zero.
    tables.infrastructure[0].queue_length = None
    tables.infrastructure[11].queue_length = 97
    timeline = TaskTimeline(run)
    first = timeline.trace(0)
    assert first.queue.before[0].time_s == 0 and first.queue.before[0].waiting is None
    assert first.queue.after[0].time_s == 30
    assert "Queue length unavailable" in card_html(trace_card(first))
    assert timeline.trace(1).queue.before[0].waiting == 97
    tables.infrastructure.insert(
        1, tables.infrastructure[0].model_copy(update={"queue_length": 45})
    )
    tables.vehicles = [r for r in tables.vehicles if r.vehicle_id != "veh-001" or r.timestamp_s > 0]
    first = TaskTimeline(run).trace(0)
    assert not first.vehicle.before and first.vehicle.after[0].time_s == 30
    messages = card_html(trace_card(first))
    assert "ambiguous" in messages and "45 waiting" not in messages
    assert "No vehicle sample at or before" in messages


def test_partial_fixture_is_still_inspectable(tmp_path: Path) -> None:
    path = write_synthetic_bundle(preset_config("partial_evidence"), tmp_path / "partial")
    trace = TaskTimeline(validate_bundle(path)).trace(0)
    assert not trace.vehicle.before and not trace.queue.before
    assert trace.queue_note
    assert "No vehicle sample" in trace_card(trace).note
