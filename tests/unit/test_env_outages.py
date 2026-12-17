"""Scheduled roadside outages: admission blackouts over half-open windows."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from traffictwin.benchmark_workspace import read_decisions
from traffictwin.env.bundle import write_run_bundle
from traffictwin.env.model import (
    LIMITATIONS,
    OUTAGE_LIMITATION,
    ExplicitTask,
    Link,
    MobilityTrace,
    Outage,
    Rsu,
    Scenario,
)
from traffictwin.env.options import ModelOptions, configure_scenario
from traffictwin.env.policies import AlwaysOffload, Ingress
from traffictwin.env.scenarios import SCENARIOS
from traffictwin.env.simulator import (
    PlacementRequest,
    RunResult,
    Simulation,
    TaskOutcome,
    generate_tasks,
    simulate,
)
from traffictwin.ingestion.bundle import validate_bundle

# Captured from main 3383ac92 before outages existed.
GRID_SMALL_FINGERPRINT = "a8cee4257893eab5579942c3335bd28054bf9350c1d07e91732b13b4daf9a0b0"
GRID_RUSH_FINGERPRINT = "ac75bcc0c105ccc478f703f2b8d23dea61a1f1ef505421ef3d9c190efdcc6cb3"


def scenario(
    *arrivals: int,
    outages: tuple[Outage, ...] = (),
    size_bytes: int = 0,
    waiting_spaces: int = 0,
) -> Scenario:
    """Two co-located units. Service is 10 us, a 4-byte upload is 4 us, backhaul 1000 us."""
    return Scenario(
        name="outage",
        description="Manual outage timeline",
        duration_s=1,
        mobility=MobilityTrace("test", 1_000_000, {"v": (0,)}, {"v": (0.0,)}, {"v": (0.0,)}),
        rsus=tuple(
            Rsu(rsu_id=name, x_m=0, y_m=0, waiting_spaces=waiting_spaces, unit_speed_mcycles_s=10)
            for name in ("a", "b")
        ),
        explicit_tasks=tuple(
            ExplicitTask(
                task_id=f"t{i}",
                vehicle_id="v",
                cycles=100,
                size_bytes=size_bytes,
                arrival_us=t,
                deadline_us=100_000,
                ingress="a",
            )
            for i, t in enumerate(arrivals)
        ),
        link=Link(model="fixed", fixed_uplink_mbps=8, return_ms=0, backhaul_ms=1),
        outages=outages,
    )


class ToB(Ingress):
    name = "to-b"

    def place(self, request: PlacementRequest) -> str:
        return "b"


def run(item: Scenario, placement: Ingress | None = None) -> RunResult:
    return simulate(item, seed=0, vehicle_policy=AlwaysOffload(), placement=placement or Ingress())


def reasons(result: RunResult) -> list[str | None]:
    return [outcome.drop_reason for outcome in result.outcomes]


def assert_rejected_before_admission(outcome: TaskOutcome, target: str) -> None:
    assert outcome.drop_reason == "rsu_unavailable"
    assert outcome.target == target and outcome.ingress == "a"
    assert outcome.uploaded_us is not None and outcome.placement_request is not None
    assert outcome.admitted_us is outcome.started_us is outcome.finished_us is None
    assert outcome.completion_us is None and not outcome.on_time


# -- boundaries and timing -----------------------------------------------------


def test_window_is_half_open_at_the_moment_the_task_reaches_the_unit() -> None:
    result = run(
        scenario(99, 100, 199, 200, outages=(Outage(rsu_id="a", start_us=100, end_us=200),))
    )
    assert reasons(result) == [None, "rsu_unavailable", "rsu_unavailable", None]
    assert_rejected_before_admission(result.outcomes[1], "a")
    assert result.outcomes[3].admitted_us == 200 and result.outcomes[3].completion_us == 210
    assert sum(s.arrivals for s in result.infra) == 4
    assert sum(s.drops for s in result.infra) == 2
    assert result.summary["drop_rate"] == 0.5


def test_upload_continues_and_admission_uses_upload_completion_not_creation() -> None:
    window = (Outage(rsu_id="a", start_us=100, end_us=200),)
    result = run(scenario(95, 96, 195, 196, outages=window, size_bytes=4))
    assert [o.uploaded_us for o in result.outcomes] == [99, 100, 199, 200]
    assert [o.upload_started_us for o in result.outcomes] == [95, 96, 195, 196]
    assert reasons(result) == [None, "rsu_unavailable", "rsu_unavailable", None]


def test_each_rejected_task_finishes_exactly_once() -> None:
    item = scenario(0, 150, 160, 400, outages=(Outage(rsu_id="a", start_us=100, end_us=300),))
    simulation = Simulation(item, seed=0, vehicle_policy=AlwaysOffload())
    seen: list[str] = []
    while (request := simulation.advance()) is not None:
        simulation.place(request.ingress)
        seen.extend(outcome.task.task_id for outcome in simulation.take_finished())
    seen.extend(outcome.task.task_id for outcome in simulation.take_finished())
    assert sorted(seen) == ["t0", "t1", "t2", "t3"]
    assert [o.drop_reason for o in simulation.outcomes] == [
        None,
        "rsu_unavailable",
        "rsu_unavailable",
        None,
    ]


# -- queue and service survive --------------------------------------------------


def test_queued_and_running_work_drains_and_capacity_is_untouched() -> None:
    arrivals = (0, 0, 0, 15)
    plain = run(scenario(*arrivals, waiting_spaces=2))
    blacked = run(
        scenario(*arrivals, waiting_spaces=2, outages=(Outage(rsu_id="a", start_us=1, end_us=50),))
    )
    # Without the outage the fourth task fits in the queue, so the rejection is not queue_full.
    assert reasons(plain) == [None, None, None, None]
    assert blacked.outcomes[3].placement_request is not None
    seen = blacked.outcomes[3].placement_request.state[0]
    assert seen.queued < seen.waiting_spaces and seen.units == 1
    assert reasons(blacked) == [None, None, None, "rsu_unavailable"]
    assert [o.started_us for o in blacked.outcomes[:3]] == [0, 10, 20]
    assert [o.completion_us for o in blacked.outcomes[:3]] == [10, 20, 30]
    assert [o.completion_us for o in blacked.outcomes[:3]] == [
        o.completion_us for o in plain.outcomes[:3]
    ]
    assert blacked.unit_seconds == plain.unit_seconds
    assert [s.units for s in blacked.infra] == [s.units for s in plain.infra]


# -- forwarding ------------------------------------------------------------------


def test_forwarding_out_of_a_blacked_out_ingress_still_serves_the_task() -> None:
    result = run(
        scenario(10, outages=(Outage(rsu_id="a", start_us=0, end_us=5_000),), size_bytes=4),
        ToB(),
    )
    (outcome,) = result.outcomes
    assert outcome.drop_reason is None and outcome.ingress == "a" and outcome.target == "b"
    assert outcome.admitted_us == 1_014 and outcome.completion_us == 2_024


def test_forwarded_task_is_rejected_when_it_reaches_the_target_during_its_window() -> None:
    window = (Outage(rsu_id="b", start_us=1_000, end_us=2_000),)
    result = run(scenario(0, 999, 1_000, outages=window), ToB())
    # Placed before the window but arriving at 1000; arriving at 1999; arriving at 2000.
    assert reasons(result) == ["rsu_unavailable", "rsu_unavailable", None]
    assert_rejected_before_admission(result.outcomes[0], "b")
    assert result.outcomes[2].admitted_us == 2_000


def test_no_redirect_to_an_available_unit() -> None:
    result = run(scenario(0, 5, outages=(Outage(rsu_id="a", start_us=0, end_us=100),)))
    assert reasons(result) == ["rsu_unavailable", "rsu_unavailable"]
    assert [o.target for o in result.outcomes] == ["a", "a"]
    by_unit = {rsu: sum(s.arrivals for s in result.infra if s.rsu_id == rsu) for rsu in ("a", "b")}
    assert by_unit == {"a": 2, "b": 0}


# -- replay generation and lifecycle output --------------------------------------


def test_outages_do_not_change_the_generated_workload() -> None:
    base = SCENARIOS["grid-small"]()
    late = base.duration_s * 1_000_000
    blacked = base.model_copy(
        update={"outages": (Outage(rsu_id=base.rsus[0].rsu_id, start_us=0, end_us=late),)}
    )
    blacked = Scenario.model_validate(dict(blacked))
    assert generate_tasks(blacked, 4) == generate_tasks(base, 4)
    first, second = run(blacked), run(blacked)
    assert reasons(first) == reasons(second) and "rsu_unavailable" in reasons(first)
    assert first.summary == second.summary


def test_drop_reason_reaches_the_task_table_and_decision_records(tmp_path: Path) -> None:
    result = run(scenario(0, 150, 400, outages=(Outage(rsu_id="a", start_us=100, end_us=300),)))
    path = write_run_bundle(result, tmp_path / "run", label="x")
    with (path / "tasks.csv").open(encoding="utf-8") as handle:
        assert [row["drop_reason"] for row in csv.DictReader(handle)] == [
            "",
            "rsu_unavailable",
            "",
        ]
    lines = (path / "decisions.jsonl").read_text(encoding="utf-8").splitlines()[1:]
    rows = [json.loads(line) for line in lines]
    assert rows[1]["drop_reason"] == "rsu_unavailable" and rows[1]["admitted_us"] is None
    assert rows[1]["placement_us"] == rows[1]["uploaded_us"] == 150
    notes = (path / "manifest.yaml").read_text(encoding="utf-8")
    assert "rsu_unavailable" in notes and result.scenario.fingerprint() in notes
    bundle = validate_bundle(path)
    assert bundle.report.may_import
    decisions = read_decisions(bundle)
    assert decisions is not None and decisions["t1"].drop_reason == "rsu_unavailable"


# -- model and configuration -----------------------------------------------------


def test_default_scenarios_keep_their_identity_and_serialised_form() -> None:
    small, rush = SCENARIOS["grid-small"](), SCENARIOS["grid-rush"]()
    assert small.fingerprint() == GRID_SMALL_FINGERPRINT
    assert rush.fingerprint() == GRID_RUSH_FINGERPRINT
    assert "outages" not in small.model_dump(exclude={"mobility"})
    assert "outages" not in small.model_dump(mode="json", exclude={"mobility"})
    assert small.limitations == LIMITATIONS
    assert ModelOptions().apply(small).fingerprint() == GRID_SMALL_FINGERPRINT


def test_outages_change_identity_dump_and_disclosure_and_are_canonical() -> None:
    base = scenario(0)
    later = Outage(rsu_id="a", start_us=500, end_us=600)
    first = Outage(rsu_id="a", start_us=0, end_us=500)
    other = Outage(rsu_id="b", start_us=0, end_us=900)
    one = Scenario.model_validate({**dict(base), "outages": (later, other, first)})
    two = Scenario.model_validate({**dict(base), "outages": (first, later, other)})
    assert one.outages == (first, later, other)
    assert one.fingerprint() == two.fingerprint() != base.fingerprint()
    assert one.model_dump(mode="json", exclude={"mobility"})["outages"][0] == {
        "rsu_id": "a",
        "start_us": 0,
        "end_us": 500,
    }
    assert one.limitations == f"{LIMITATIONS} {OUTAGE_LIMITATION}"
    assert "admission blackouts" in OUTAGE_LIMITATION and "rsu_unavailable" in OUTAGE_LIMITATION


@pytest.mark.parametrize(
    ("outages", "message"),
    [
        ([{"rsu_id": "z", "start_us": 0, "end_us": 1}], "unknown roadside unit"),
        ([{"rsu_id": "a", "start_us": 5, "end_us": 5}], "end after it starts"),
        ([{"rsu_id": "a", "start_us": 6, "end_us": 5}], "end after it starts"),
        ([{"rsu_id": "a", "start_us": -1, "end_us": 5}], "greater than or equal"),
        ([{"rsu_id": "a", "start_us": 0, "end_us": 1_000_001}], "ends after the scenario"),
        ([{"rsu_id": "a b", "start_us": 0, "end_us": 1}], "should match pattern"),
        ([{"rsu_id": "a", "start_us": 0.0, "end_us": 1}], "valid integer"),
        ([{"rsu_id": "a", "start_us": "0", "end_us": 1}], "valid integer"),
        ([{"rsu_id": "a", "start_us": 0, "end_us": 1, "note": "x"}], "Extra inputs"),
        (
            [
                {"rsu_id": "a", "start_us": 0, "end_us": 10},
                {"rsu_id": "a", "start_us": 9, "end_us": 20},
            ],
            "overlap at a",
        ),
        (
            [
                {"rsu_id": "a", "start_us": 0, "end_us": 10},
                {"rsu_id": "a", "start_us": 0, "end_us": 10},
            ],
            "overlap at a",
        ),
    ],
)
def test_model_options_reject_invalid_outages(outages: list[object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ModelOptions.model_validate_json(json.dumps({"outages": outages})).apply(scenario(0))


def test_model_options_apply_replace_and_clear_outages(tmp_path: Path) -> None:
    config = tmp_path / "options.json"
    config.write_text(
        json.dumps(
            {
                "outages": [
                    {"rsu_id": "b", "start_us": 0, "end_us": 1_000_000},
                    {"rsu_id": "a", "start_us": 10, "end_us": 20},
                    {"rsu_id": "a", "start_us": 0, "end_us": 10},
                ]
            }
        ),
        encoding="utf-8",
    )
    configured = configure_scenario(scenario(0), config)
    assert [(o.rsu_id, o.start_us, o.end_us) for o in configured.outages] == [
        ("a", 0, 10),
        ("a", 10, 20),
        ("b", 0, 1_000_000),
    ]
    assert ModelOptions.model_validate_json(b'{"state_age_ms": 1}').apply(configured).outages == (
        configured.outages
    )
    cleared = ModelOptions.model_validate_json(b'{"outages": []}').apply(configured)
    assert cleared.outages == () and cleared.fingerprint() == scenario(0).fingerprint()
    with pytest.raises(ValidationError):
        ModelOptions.model_validate_json(b'{"outages": null, "unknown": 1}')
