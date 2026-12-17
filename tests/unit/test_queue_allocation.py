"""Custom per-RSU allocation on the shared queue workload."""

from __future__ import annotations

import json

import pytest

from traffictwin.synthetic.queue_allocation import (
    allocation_cost,
    allocation_title,
    export_allocation,
    run_allocation,
    score_allocation,
    targets_of,
    validate_allocation,
    verify_allocation,
)
from traffictwin.synthetic.queue_lab import (
    CASES,
    Comparison,
    Offer,
    Plan,
    QueueSettings,
    _compare,
    run_queue,
)

BASE = QueueSettings(
    pace=1, server_mcycles_s=1, vehicle_mcycles_s=2, uplink_mbps=1, return_ms=1, waiting_spaces=1
)


def offer(name: str, target: str = "a", at: float = 0) -> Offer:
    return Offer(name, "v1", target, at, 19, 10000, 1000)


def workload() -> tuple[Offer, ...]:
    return (
        offer("r0", "a"),
        offer("r1", "b"),
        offer("r2", "c"),
        offer("r3", "a"),
        offer("r4", "b"),
        offer("r5", "c"),
    )


def report() -> Comparison:
    jobs = workload()
    return _compare(jobs, BASE, 0, "run", "fp", 0)


def test_run_positional_api_unchanged_and_boosts_default_off() -> None:
    jobs = workload()
    assert run_queue(jobs, 0, BASE, Plan(), 0) == run_queue(jobs, 0, BASE, Plan(), 0, boosts=None)
    assert run_allocation(jobs, 0, BASE, {}, 0) == run_queue(jobs, 0, BASE, Plan(), 0)
    only_a = run_allocation(jobs, 0, BASE, {"a": 1}, 0)
    plain = run_queue(jobs, 0, BASE, Plan(), 0)
    assert only_a[0] != plain[0]
    assert [e.task for e in only_a if e.task in {"r1", "r4"}] == ["r1", "r4"]
    b_only = [e for e in only_a if e.task in {"r1", "r4"}]
    c_only = [e for e in plain if e.task in {"r1", "r4"}]
    assert b_only == c_only


def test_equal_cost_concentration_beats_spreading() -> None:
    jobs = workload()
    concentrated = run_allocation(jobs, 0, BASE, {"a": 2, "b": 1}, 0)
    spread = run_allocation(jobs, 0, BASE, {"a": 1, "b": 1, "c": 1}, 0)
    assert allocation_cost({"a": 2, "b": 1}, BASE) == allocation_cost(
        {"a": 1, "b": 1, "c": 1}, BASE
    )
    assert concentrated != spread
    assert allocation_title({"a": 2, "b": 1, "c": 0}) == "Custom 2/1/0"
    assert allocation_title({}) == "Custom (no upgrades)"


def test_validation_is_bounded_and_closed() -> None:
    assert validate_allocation({"a": 2}, ["a", "b"]) == {"a": 2, "b": 0}
    for bad in ({"a": -1}, {"a": 3}, {"a": True}, {"zzz": 1}, {"a": 1.0}):
        with pytest.raises(ValueError):
            validate_allocation(bad, ["a", "b"])
    with pytest.raises(ValueError):
        validate_allocation({}, [f"rsu-{i}" for i in range(13)])


def test_score_reports_five_cases_warmup_and_per_rsu() -> None:
    jobs = workload()
    model = report()
    score = score_allocation(jobs, 2, BASE, {"a": 2}, budget=BASE.budget)
    assert len(score.successes) == len(CASES) == 5
    assert score.offers == len(jobs) - 2
    assert score.cost == 2 * BASE.block_cost
    assert score.on_budget == (score.cost <= BASE.budget)
    assert {u.target for u in score.per_rsu} == {"a", "b", "c"}
    assert sum(u.offers for u in score.per_rsu) == score.offers
    assert all(len(u.on_time) == 5 for u in score.per_rsu)
    prefix = run_allocation(jobs, 2, BASE, {"a": 2}, 0)[:2]
    assert prefix == run_queue(jobs, 2, BASE, Plan(), 0)[:2]
    assert model.plans[0].successes[0] + len(score.gained) - len(score.lost) >= 0


def test_export_round_trip_and_tamper_refused() -> None:
    model = report()
    first = export_allocation(model, {"a": 2, "b": 1}, 0)
    assert export_allocation(model, {"a": 2, "b": 1}, 0) == first
    data = json.loads(first)
    assert data["allocation"] == {"a": 2, "b": 1, "c": 0}
    assert len(data["successes_per_case"]) == 5
    assert data["per_rsu"] and data["gained"] is not None and data["lost"] is not None
    assert verify_allocation(model, first.encode()) == ({"a": 2, "b": 1, "c": 0}, 0)
    custom = export_allocation(model, {"a": 2, "b": 1}, 0, budget=1)
    assert json.loads(custom)["budget_credits"] == 1
    assert json.loads(custom)["on_budget"] is False
    assert verify_allocation(model, custom.encode()) == ({"a": 2, "b": 1, "c": 0}, 0)
    assert targets_of(model.workload) == ["a", "b", "c"]
    tampered = json.loads(first)
    tampered["selected_schedule"][3]["computed_us"] = -1
    with pytest.raises(ValueError, match="differs"):
        verify_allocation(model, json.dumps(tampered, sort_keys=True, indent=2).encode())
    wrong = json.loads(first)
    wrong["allocation"] = {"a": 9}
    with pytest.raises(ValueError):
        verify_allocation(model, json.dumps(wrong, sort_keys=True, indent=2).encode())


def test_wait_uses_service_start_and_only_admitted_offers() -> None:
    jobs = (offer("one"), offer("two"), offer("rejected"))
    score = score_allocation(jobs, 0, BASE, {})
    assert score.per_rsu[0].rejected == 1
    # 0 and 10,000 µs, excluding the job which was never admitted.
    assert score.per_rsu[0].mean_wait_us == 5_000
    for case in CASES:
        score = score_allocation(jobs, 0, BASE, {"a": 1}, case=case)
        selected = run_allocation(jobs, 0, BASE, {"a": 1}, case)
        service = selected[1].started_us
        upload = selected[1].uploaded_us
        assert service is not None and upload is not None
        assert score.per_rsu[0].mean_wait_us == (service - upload) / 2


def test_bad_receipt_shape_is_a_recoverable_error() -> None:
    model = report()
    data = json.loads(export_allocation(model, {}, 0))
    data["allocation"] = []
    with pytest.raises(ValueError, match="cannot be replayed"):
        verify_allocation(model, json.dumps(data).encode())
