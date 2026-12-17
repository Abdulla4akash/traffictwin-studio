"""Small, hand-calculated open-core timelines."""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from traffictwin.env.model import (
    Energy,
    ExplicitTask,
    Link,
    MobilityTrace,
    PeerLink,
    RateSample,
    Rsu,
    Scenario,
    TaskClass,
    Workload,
)
from traffictwin.env.policies import VEHICLE_POLICIES, AlwaysOffload, Ingress, PeerIfAvailable
from traffictwin.env.scenarios import SCENARIOS
from traffictwin.env.simulator import (
    PeerOption,
    PlacementRequest,
    Task,
    VehicleView,
    generate_tasks,
    simulate,
    uplink_mbps,
)


def case(*times: int) -> Scenario:
    return Scenario(
        name="case",
        description="Manual timeline",
        duration_s=1,
        mobility=MobilityTrace(
            "test",
            1_000_000,
            {"v": (0,), "b": (0,)},
            {"v": (0.0,), "b": (3.0,)},
            {"v": (0.0,), "b": (4.0,)},
        ),
        rsus=tuple(
            Rsu(rsu_id=name, x_m=0, y_m=0, waiting_spaces=0, unit_speed_mcycles_s=10)
            for name in ("a", "b")
        ),
        local_speed_mcycles_s=5,
        explicit_tasks=tuple(
            ExplicitTask(
                task_id=f"t{i}",
                vehicle_id="v",
                cycles=100,
                size_bytes=4,
                arrival_us=t,
                deadline_us=24,
            )
            for i, t in enumerate(times)
        ),
        link=Link(model="fixed", fixed_uplink_mbps=8, return_ms=0, backhaul_ms=1),
        energy=Energy(transmit_mw=2, vehicle_mw=3, rsu_mw=5),
    )


def test_forwarded_rejection_preserves_exact_request_and_upload_energy() -> None:
    seen: list[PlacementRequest] = []

    class Forward(Ingress):
        def place(self, request: PlacementRequest) -> str:
            seen.append(request)
            return "b"

    scenario = case(0, 1).model_copy(update={"state_age_ms": 1})
    first, second = simulate(
        scenario, seed=0, vehicle_policy=AlwaysOffload(), placement=Forward()
    ).outcomes
    assert first.admitted_us == 1004 and first.completion_us == 2014
    assert first.energy_nj == 58
    assert second.drop_reason == "queue_full" and second.admitted_us is None
    assert second.target == "b" and second.ingress == "a"
    assert second.placement_request is seen[1] and second.observation_age_us == 5
    assert seen[1].state[1].busy == 0
    assert second.energy_nj == 8 and second.compute_energy_nj == 0


def test_clamped_observation_uses_time_zero_and_then_history() -> None:
    scenario = case(0, 1, 1009, 1010)
    tasks = tuple(t.model_copy(update={"size_bytes": 0}) for t in scenario.explicit_tasks)
    scenario = scenario.model_copy(update={"state_age_ms": 1, "explicit_tasks": tasks})
    outcomes = simulate(
        scenario, seed=0, vehicle_policy=AlwaysOffload(), placement=Ingress()
    ).outcomes
    assert [o.observation_age_us for o in outcomes] == [0, 1, 1000, 1000]
    assert [o.placement_request.state[0].busy for o in outcomes if o.placement_request] == [
        0,
        1,
        1,
        0,
    ]


def test_channel_wait_bound_and_conservation() -> None:
    scenario = case(0, 0, 0, 8)
    link = scenario.link.model_copy(update={"shared_wait_limit_us": 4})
    result = simulate(
        scenario.model_copy(update={"link": link}),
        seed=1,
        vehicle_policy=AlwaysOffload(),
        placement=Ingress(),
    )
    assert [o.upload_started_us for o in result.outcomes] == [0, 4, None, 8]
    assert [o.uploaded_us for o in result.outcomes] == [4, 8, None, 12]
    assert [o.drop_reason for o in result.outcomes] == [
        None,
        "queue_full",
        "channel_busy",
        "queue_full",
    ]
    assert [o.energy_nj for o in result.outcomes] == [58, 8, 0, 8]
    assert result.outcomes[2].placement_request is None
    assert sum(s.arrivals for s in result.infra) == 3
    assert all(o.completed != bool(o.drop_reason) for o in result.outcomes)


def test_peer_is_a_vehicle_even_when_an_rsu_has_the_same_name() -> None:
    scenario = case(0, 0, 1)
    first, second, third = scenario.explicit_tasks
    scenario = scenario.model_copy(
        update={
            "peer": PeerLink(range_m=5, mbps=8),
            "explicit_tasks": (first, second, third.model_copy(update={"vehicle_id": "b"})),
        }
    )
    result = simulate(scenario, seed=1, vehicle_policy=PeerIfAvailable(), placement=Ingress())
    peer, local, queued = result.outcomes
    assert peer.decision == "v2v" and peer.peer_id == "b"
    assert peer.ingress is None and peer.target is None
    assert peer.admitted_us is None and peer.placement_request is None
    assert peer.completion_us == 24 and peer.on_time and peer.energy_nj == 68
    assert local.decision == "local" and local.completion_us == 20 and local.energy_nj == 60
    assert queued.started_us == 24 and queued.completion_us == 44
    assert result.summary["offload_share"] == 1 / 3 and result.summary["forward_share"] == 0
    assert all(s.arrivals == 0 for s in result.infra)
    assert len(VEHICLE_POLICIES) == 5
    assert VEHICLE_POLICIES["peer-if-available"] is PeerIfAvailable


def test_unavailable_peer_cannot_be_chosen() -> None:
    class Invalid(PeerIfAvailable):
        def decide(self, view: VehicleView) -> PeerOption:
            return PeerOption("v", 0, 0)

    scenario = case(0).model_copy(update={"peer": PeerLink(range_m=4, mbps=8)})
    with pytest.raises(ValueError, match="unavailable peer"):
        simulate(scenario, seed=0, vehicle_policy=Invalid(), placement=Ingress())


def test_measured_hold_and_provenance() -> None:
    samples = (RateSample(time_us=0, mbps=8), RateSample(time_us=5, mbps=16))
    link = Link(model="measured", source="fixture", samples=samples)
    scenario = case(4, 5, 20).model_copy(update={"link": link})
    result = simulate(scenario, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress())
    assert [o.uploaded_us for o in result.outcomes] == [8, 7, 22]
    assert (
        scenario.fingerprint()
        != scenario.model_copy(
            update={"link": link.model_copy(update={"source": "other"})}
        ).fingerprint()
    )
    for bad in ((), samples[1:], samples + samples):
        with pytest.raises(ValidationError):
            Link(model="measured", source="fixture", samples=bad)
    with pytest.raises(ValidationError):
        Link(model="measured", samples=samples)
    with pytest.raises(ValidationError):
        RateSample(time_us=0, mbps=0)
    assert uplink_mbps(Link(), 100) == 54


def test_custom_rate_is_checked_and_affects_selection() -> None:
    class Custom:
        source = "fixture-v1"

        def rate_mbps(self, task: Task, rsu: Rsu, distance_m: float, seed: int) -> int:
            return seed if rsu.rsu_id == "b" else 1

    scenario = case(0).model_copy(update={"link": Link(model="custom", source="fixture-v1")})
    with pytest.raises(ValueError, match="source"):
        simulate(scenario, seed=2, vehicle_policy=AlwaysOffload(), placement=Ingress())
    with pytest.raises(ValueError, match="positive integer"):
        simulate(
            scenario,
            seed=0,
            vehicle_policy=AlwaysOffload(),
            placement=Ingress(),
            link_model=Custom(),
        )
    result = simulate(
        scenario, seed=2, vehicle_policy=AlwaysOffload(), placement=Ingress(), link_model=Custom()
    )
    assert result.outcomes[0].ingress == "b" and result.outcomes[0].uploaded_us == 16


def test_split_streams_and_legacy_identity() -> None:
    assert (
        SCENARIOS["grid-small"]().fingerprint()
        == "a8cee4257893eab5579942c3335bd28054bf9350c1d07e91732b13b4daf9a0b0"
    )
    base = case(0)
    fixed = TaskClass(name="x", weight=1, cycles=100, size_bytes=4, deadline_ms=1)
    workload = Workload(
        arrival_rate_per_vehicle_s=20,
        classes=(fixed, fixed.model_copy(update={"name": "y", "size_bytes": 20})),
        split_streams=True,
    )
    scenario = base.model_copy(update={"workload": workload, "explicit_tasks": ()})
    changed = workload.model_copy(
        update={
            "classes": tuple(
                c.model_copy(update={"cycles_distribution": "exponential"})
                for c in workload.classes
            )
        }
    )
    a = generate_tasks(scenario, 7)
    b = generate_tasks(scenario.model_copy(update={"workload": changed}), 7)
    assert a != b and a == tuple(replace(t, cycles=100) for t in b)


def test_per_ingress_channels_and_disabled_energy() -> None:
    base = case(0, 0, 0, 0)
    tasks = tuple(
        t.model_copy(update={"ingress": name})
        for t, name in zip(base.explicit_tasks, ("a", "b", "a", "b"), strict=True)
    )
    shared = base.model_copy(
        update={
            "energy": None,
            "explicit_tasks": tasks,
            "link": Link(model="fixed", shared_wait_limit_us=0),
        }
    )
    assert (
        shared.fingerprint()
        != shared.model_copy(update={"link": Link(model="fixed")}).fingerprint()
    )
    outcomes = simulate(
        shared, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress()
    ).outcomes
    assert [o.drop_reason for o in outcomes] == [None, None, "channel_busy", "channel_busy"]
    assert all(o.energy_nj is None for o in outcomes)
