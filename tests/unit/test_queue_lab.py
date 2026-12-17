"""Small hand-computed schedules and adversarial inputs for the optional queue planner."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.queue_lab import (
    CASES,
    Offer,
    Plan,
    QueueSettings,
    compare_plans,
    explain_change,
    offers_for,
    run_queue,
)
from traffictwin.synthetic.queue_receipt import verify_comparison
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.task_timeline import TaskTimeline

BASE = QueueSettings(
    pace=1, server_mcycles_s=1, vehicle_mcycles_s=2, uplink_mbps=1, return_ms=1, waiting_spaces=1
)


def offer(name: str, at: float = 0) -> Offer:
    # 8 ms upload, 10 ms work, 1 ms return, exactly on time if the queue is empty.
    return Offer(name, "v1", "a", at, 19, 10000, 1000)


def test_fifo_waiting_room_excludes_in_service_and_retains_rejections() -> None:
    jobs = tuple(offer(str(i)) for i in range(3))
    first, second, third = run_queue(jobs, 0, BASE, Plan(), 0)
    assert first.on_time and first.available_us == first.due_us == 19000
    assert first.stages() == (8000, 0, 10000, 1000)
    assert second.admitted and not second.on_time and second.status == "Late"
    assert second.stages() == (8000, 10000, 10000, 1000)
    assert third.admitted is False and third.status == "Rejected"
    assert third.waiting_ahead == 1 and not third.on_time
    assert third.stages() == (8000, None, None, None)
    assert third.started_us is third.computed_us is third.available_us is None
    assert "same" in explain_change(first, first)
    with pytest.raises(ValueError):
        explain_change(first, second)
    fast = run_queue(jobs, 0, BASE, Plan(1), 0)
    assert fast[1].on_time and not fast[2].admitted
    more_space = run_queue(jobs, 0, BASE.model_copy(update={"waiting_spaces": 2}), Plan(), 0)
    assert more_space[2].admitted and not more_space[2].on_time
    assert "full queue" in explain_change(third, more_space[2])
    assert "faster" in explain_change(second, fast[1])
    assert "slower" in explain_change(fast[1], second)
    assert more_space[2].stages() == (8000, 20000, 10000, 1000)


def test_arrival_order_differs_from_upload_order_and_servers_are_independent() -> None:
    cfg = BASE.model_copy(update={"waiting_spaces": 0})
    jobs = (
        offer("long"),
        replace(offer("short", 0.001), size_bytes=125),
        replace(offer("other"), target="b"),
        offer("boundary", 0.004),
    )
    long, short, other, boundary = run_queue(jobs, 0, cfg, Plan(), 0)
    assert short.uploaded_us == 2000 and short.computed_us == 12000
    assert long.uploaded_us == 8000 and long.admitted is False
    assert other.admitted and other.on_time
    assert boundary.uploaded_us == short.computed_us and boundary.admitted
    boosted = run_queue(jobs, 0, cfg, Plan(2, "b"), 0)
    assert boosted[0] == long and boosted[1] == short and boosted[3] == boundary
    assert boosted[2].computed_us == 8000 + 3334


def test_local_policy_keeps_a_vehicle_queue_and_checks_the_deadline_before_admission() -> None:
    jobs = (
        offer("first"),
        offer("second"),
        offer("third"),
        offer("fourth"),
        replace(offer("another"), vehicle="v2"),
    )
    a, b, c, d, e = run_queue(jobs, 0, BASE, Plan(allow_local=True), 0)
    assert a.path == b.path == c.path == e.path == "vehicle" and d.path == "rsu"
    assert a.uploaded_us is None and a.admitted is None
    assert b.stages() == (0, 5000, 5000, 0)
    assert c.available_us == 15000
    assert e.started_us == 0 and d.on_time
    # The routing decision cannot consult a previous job's *future* finish time.
    # Repeated offers at the same instant have identical paths in all cases.
    for case in CASES:
        assert [e.path for e in run_queue(jobs, 0, BASE, Plan(allow_local=True), case)] == [
            "vehicle",
            "vehicle",
            "vehicle",
            "rsu",
            "vehicle",
        ]
    # The first job is already in service when the next offer is changed.
    warm = (offer("warm"), offer("new", 0.011))
    before, after = run_queue(warm, 1, BASE, Plan(1), 0)
    assert before == run_queue(warm, 0, BASE, Plan(), 0)[0]
    assert after.stages() == (8000, 0, 5000, 1000)


@pytest.fixture()
def timeline(tmp_path: Path) -> TaskTimeline:
    directory = write_synthetic_bundle(preset_config("stressed_demand"), tmp_path / "lab")
    return TaskTimeline(validate_bundle(directory))


def test_same_offers_across_every_plan_case_and_cost_change(timeline: TaskTimeline) -> None:
    cfg = QueueSettings()
    results = compare_plans(timeline, cfg)
    assert len(results.plans) == 14
    i = next(i for i, o in enumerate(results.workload) if o.task.endswith("-0052"))
    receipt = json.loads(results.export(2, focus=i))
    assert receipt["focus_explanation"] == (
        "The alternative is 567.013 ms faster. Queue wait falls by 421.180 ms."
    )
    assert results.plans[0].successes == (11, 15, 14, 14, 12)
    assert results.plans[1].successes == (28, 21, 22, 22, 19)
    assert results.plans[2].successes == (28,) * 5
    assert results.lowest_cost == 10
    assert compare_plans(timeline, QueueSettings(budget=5)).lowest_cost is None
    change = compare_plans(timeline, cfg, from_task=results.workload[i].task)
    assert change.plans[2].offers == 1 and change.replay(2)[i].elapsed_us == 703312
    assert results.excluded + len(results.workload) == 54
    assert [o.task for o in results.workload] == [
        t.task_id for t in timeline.tasks if t.decision.value == "v2i"
    ]
    assert results.export(2) == compare_plans(timeline, cfg).export(2)
    data = json.loads(results.export(2))
    assert data["source_fingerprint"] == timeline.fingerprint and data["selected_index"] == 2
    assert data["workload"][0]["task"] == data["selected_schedule"][0]["task"]
    assert data["reference_schedule"] != data["selected_schedule"]
    other = json.loads(results.export(1, 4, focus=1))
    assert other["selected_case"] == 4 and other["focus_task"] == results.workload[1].task
    assert other["reference_schedule"] != data["reference_schedule"]
    assert sum(t["on_time"] for t in other["selected_schedule"]) == results.plans[1].successes[4]
    with pytest.raises(ValueError):
        results.export(1, focus=-1)

    def facts(plan: int, case: int) -> list[tuple[str, int, int]]:
        return [(e.task, e.offered_us, e.due_us) for e in results.replay(plan, case)]

    for which, p in enumerate(results.plans):
        for case in CASES:
            assert facts(which, case) == facts(0, 0)
            assert p.successes[case] == sum(e.on_time for e in results.replay(which, case))
        assert p.gained - p.lost == p.successes[0] - results.plans[0].successes[0]
        assert p.reaches_target == (100 * min(p.successes) >= cfg.target_percent * p.offers)
        assert p.on_budget == (p.cost <= cfg.budget)
    assert results.plans[2].cost == 2 * cfg.block_cost
    assert results.plans[4].cost == cfg.block_cost
    assert results.plans[5].cost == cfg.block_cost + cfg.local_cost
    expensive = compare_plans(timeline, QueueSettings(budget=0, target_percent=100))
    assert expensive.lowest_cost is None
    assert expensive.replay(5) == results.replay(5)
    assert all(not p.on_budget for p in expensive.plans[1:])
    with pytest.raises(ValueError):
        results.replay(-1)
    with pytest.raises(ValueError):
        results.replay(0, 5)


def test_verification_replays_the_source_and_rejects_changed_numbers(
    timeline: TaskTimeline,
) -> None:
    cfg = QueueSettings(pace=50, target_percent=80)
    model = compare_plans(timeline, cfg, from_task=offers_for(timeline)[4].task)
    data = model.export(2, 3, focus=7).encode()
    saved = verify_comparison(timeline, data)
    assert saved.report == model and saved.which == 2 and saved.case == 3 and saved.focus == 7
    assert verify_comparison(timeline, model.export(1).encode()).focus is None
    for broken in (b"", b"null", b"{", b"{}", b"[" * 2500, b"\xff", data + b" "):
        with pytest.raises(ValueError):
            verify_comparison(timeline, broken)
    for field, new in (
        ("score_from_task", "other"),
        ("selected_index", -1),
        ("selected_case", True),
        ("source_fingerprint", "wrong"),
        ("focus_task", "missing"),
        ("settings", {}),
    ):
        payload = json.loads(data)
        payload[field] = new
        with pytest.raises(ValueError):
            verify_comparison(timeline, json.dumps(payload, sort_keys=True, indent=2).encode())
    payload = json.loads(data)
    payload["selected_schedule"][0]["computed_us"] = -1
    with pytest.raises(ValueError, match="differs"):
        verify_comparison(timeline, json.dumps(payload, sort_keys=True, indent=2).encode())


def test_branch_counts_the_selected_and_later_arrivals_only(timeline: TaskTimeline) -> None:
    offers = offers_for(timeline)
    at = offers[5].arrival_s
    branched = compare_plans(timeline, QueueSettings(), from_task=offers[5].task)
    assert branched.start == 5
    for i, r in enumerate(branched.plans):
        assert r.offers == sum(o.arrival_s >= at for o in offers)
        for case in CASES:
            assert r.successes[case] == sum(e.on_time for e in branched.replay(i, case)[5:])
            assert branched.replay(i, case)[:5] == branched.replay(0, case)[:5]
    with pytest.raises(ValueError, match="infrastructure task"):
        compare_plans(timeline, QueueSettings(), from_task="missing")


def test_planner_refuses_missing_semantics_and_never_uses_recorded_results(
    timeline: TaskTimeline,
) -> None:
    cfg = QueueSettings()
    original = compare_plans(timeline, cfg)
    timeline.tasks[0].completed = not timeline.tasks[0].completed
    timeline.tasks[0].latency_ms = 8000
    assert compare_plans(timeline, cfg) == original
    timeline.tasks[0].workload_cycles = None
    with pytest.raises(ValueError, match="work cycles"):
        offers_for(timeline)
    timeline.synthetic = False
    with pytest.raises(ValueError, match="synthetic run"):
        offers_for(timeline)
    with pytest.raises(ValidationError):
        QueueSettings(uplink_mbps=0)
    with pytest.raises(ValidationError):
        QueueSettings(budget=-1)
