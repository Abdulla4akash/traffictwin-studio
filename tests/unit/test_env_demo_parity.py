"""Replay the demo workspace's synthetic V2I offers through both FIFO models."""

from decimal import Decimal
from pathlib import Path

import pytest

from traffictwin import env
from traffictwin.env.model import MICROSECONDS
from traffictwin.env.policies import AlwaysOffload, Ingress
from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.queue_lab import Offer, Plan, QueueSettings, offers_for, run_queue
from traffictwin.synthetic.scenarios import default_workspace_configs
from traffictwin.task_timeline import TaskTimeline


def _replay(offers: tuple[Offer, ...], cfg: QueueSettings) -> env.RunResult:
    # The planner compresses only interarrival gaps and starts at the first V2I offer.
    origin = Decimal(str(offers[0].arrival_s))
    tasks = tuple(
        env.ExplicitTask(
            task_id=o.task,
            vehicle_id=o.vehicle,
            arrival_us=round((Decimal(str(o.arrival_s)) - origin) * MICROSECONDS / cfg.pace),
            deadline_us=round(Decimal(str(o.deadline_ms)) * 1000),
            cycles=o.cycles,
            size_bytes=o.size_bytes,
            ingress=o.target,
        )
        for o in offers
    )
    duration_s = tasks[-1].arrival_us // MICROSECONDS + 1
    vehicles = sorted({o.vehicle for o in offers})
    scenario = env.Scenario(
        name="demo-replay",
        description="Fixed demo targets, one server per RSU and no scaling.",
        duration_s=duration_s,
        # Explicit ingress bypasses coverage. Positions do not determine the link rate.
        mobility=env.MobilityTrace(
            source="parked",
            step_us=duration_s * MICROSECONDS,
            times_us=dict.fromkeys(vehicles, (0,)),
            xs_m=dict.fromkeys(vehicles, (0.0,)),
            ys_m=dict.fromkeys(vehicles, (0.0,)),
        ),
        rsus=tuple(
            env.Rsu(
                rsu_id=target,
                x_m=0,
                y_m=0,
                units=1,
                max_units=1,
                unit_speed_mcycles_s=cfg.server_mcycles_s,
                waiting_spaces=cfg.waiting_spaces,
            )
            for target in sorted({o.target for o in offers})
        ),
        explicit_tasks=tasks,
        link=env.Link(
            model="fixed",
            fixed_uplink_mbps=cfg.uplink_mbps,
            return_ms=cfg.return_ms,
            backhaul_ms=0,
        ),
    )
    return env.simulate(scenario, seed=0, vehicle_policy=AlwaysOffload(), placement=Ingress())


@pytest.mark.parametrize(("name", "count"), [("baseline", 18), ("stressed_demand", 28)])
@pytest.mark.parametrize(
    "cfg", [QueueSettings(), QueueSettings(pace=1000)], ids=["default", "burst"]
)
def test_demo_fifo_parity(tmp_path: Path, name: str, count: int, cfg: QueueSettings) -> None:
    config = next(c for c in default_workspace_configs() if c.scenario_id == name)
    bundle = write_synthetic_bundle(config, tmp_path / name)
    offers = offers_for(TaskTimeline(validate_bundle(bundle)))
    assert len(offers) == count
    reference = run_queue(offers, start=0, cfg=cfg, plan=Plan(), case=0)
    result = _replay(offers, cfg)
    if cfg.pace == 1000:
        assert any(e.admitted is False for e in reference)
    else:
        assert {e.status for e in reference} == {"On time", "Late"}

    for offer, expected, actual in zip(offers, reference, result.outcomes, strict=True):
        assert actual.task.task_id == expected.task == offer.task
        assert actual.task.arrival_us == expected.offered_us
        assert actual.task.arrival_us + actual.task.deadline_us == expected.due_us
        assert actual.decision == "v2i"
        assert actual.ingress == actual.target == offer.target
        assert actual.uploaded_us == expected.uploaded_us
        request = actual.placement_request
        assert request is not None
        state = next(s for s in request.state if s.rsu_id == offer.target)
        assert state.queued == expected.waiting_ahead
        assert actual.admitted_us == (expected.uploaded_us if expected.admitted else None)
        assert actual.drop_reason == (None if expected.admitted else "queue_full")
        assert actual.started_us == expected.started_us
        assert actual.finished_us == expected.computed_us
        assert actual.completion_us == expected.available_us
        assert actual.on_time == expected.on_time
