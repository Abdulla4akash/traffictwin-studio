"""Exact stepwise comparisons on synthetic inputs only."""

import math

import pytest

from traffictwin.env import vectorized
from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import (
    Energy,
    ExplicitTask,
    Link,
    MobilityTrace,
    PeerLink,
    RateSample,
    Rsu,
    Scenario,
)
from traffictwin.env.policies import AlwaysOffload, ReactiveUnits
from traffictwin.env.scenarios import grid_rsus, scenario_from_mobility
from traffictwin.env.simulator import RunResult, Simulation, Task, VehicleView
from traffictwin.env.vectorized import VectorizedSimulation


class _Recorder(AlwaysOffload):
    def __init__(self) -> None:
        self.views: list[VehicleView] = []

    def decide(self, view: VehicleView) -> str | None:
        self.views.append(view)
        return super().decide(view)


class _Rates:
    source = "synthetic"

    def __init__(self) -> None:
        self.calls: list[tuple[Task, Rsu, float, int]] = []

    def rate_mbps(self, task: Task, rsu: Rsu, distance_m: float, seed: int) -> int:
        self.calls.append((task, rsu, distance_m, seed))
        return 8


def _compare(scenario: Scenario) -> tuple[list[VehicleView], RunResult]:
    a, b = _Recorder(), _Recorder()
    first, second = _Rates(), _Rates()
    custom = scenario.link.model == "custom"
    ref = Simulation(
        scenario,
        seed=7,
        vehicle_policy=a,
        scaling=ReactiveUnits(),
        link_model=first if custom else None,
    )
    fast = VectorizedSimulation(
        scenario,
        seed=7,
        vehicle_policy=b,
        scaling=ReactiveUnits(),
        link_model=second if custom else None,
    )
    assert ref.tasks == fast.tasks
    while True:
        request = ref.advance()
        assert fast.advance() == request
        assert fast.state() == ref.state()
        assert fast.take_finished() == ref.take_finished()
        assert fast.outcomes == ref.outcomes
        assert b.views == a.views
        assert second.calls == first.calls
        if request is None:
            break
        target = scenario.rsus[0].rsu_id
        ref.place(target)
        fast.place(target)
        assert fast.state() == ref.state()
        assert fast.outcomes == ref.outcomes
    policies = {"vehicle": a.name, "placement": "first", "scaling": "reactive"}
    result = fast.result(policies)
    assert result == ref.result(policies)
    return b.views, result


def _case(link: Link) -> Scenario:
    return Scenario(
        name="edges",
        description="Synthetic coverage and contention",
        duration_s=1,
        local_speed_mcycles_s=2000,
        mobility=MobilityTrace(
            "test",
            100,
            {"v": (0, 100), "p": (0,)},
            {"v": (0.0, 100.0), "p": (1.0,)},
            {"v": (0.0, 0.0), "p": (0.0,)},
        ),
        rsus=tuple(
            Rsu(rsu_id=name, x_m=x, y_m=y, coverage_m=5, waiting_spaces=0)
            for name, x, y in (
                ("z", 3, 4),
                ("a", -5, 0),
                ("corner", 5, 5),
                ("outside", math.nextafter(5, math.inf), 0),
                ("far", 100, 0),
            )
        ),
        explicit_tasks=tuple(
            ExplicitTask(
                task_id=f"t{i}",
                vehicle_id="v",
                cycles=100_000,
                size_bytes=4,
                deadline_us=100,
                arrival_us=t,
                ingress="far" if i == 6 else None,
            )
            for i, t in enumerate((0, 0, 4, 99, 100, 200, 201))
        ),
        link=link,
        state_age_ms=1,
        peer=PeerLink(range_m=5, mbps=10),
        energy=Energy(vehicle_mw=1, rsu_mw=2, transmit_mw=3),
    )


@pytest.mark.parametrize(
    "link",
    [
        Link(model="fixed", fixed_uplink_mbps=8, shared_wait_limit_us=0),
        Link(
            model="measured",
            source="synthetic",
            samples=(RateSample(time_us=0, mbps=8), RateSample(time_us=4, mbps=16)),
        ),
        Link(model="custom", source="synthetic"),
        Link(),
    ],
)
def test_exact_links_and_timeline(link: Link) -> None:
    views, result = _compare(_case(link))
    assert [option.rsu_id for option in views[0].links] == ["a", "z"]
    assert views[0].peer is not None
    assert views[4].links[0].rsu_id == "far"
    assert views[5].links == ()
    assert views[6].links[0].distance_m == 0
    assert result.outcomes[0].ingress == "a" and result.outcomes[0].target == "z"
    assert result.outcomes[2].drop_reason == "queue_full"
    if link.shared_wait_limit_us == 0:
        assert result.outcomes[1].drop_reason == "channel_busy"
    if link.model == "measured":
        assert views[2].links[0].uplink_mbps == 16


def test_bounded_batches_and_sparse_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    scenario = _case(Link())
    monkeypatch.setattr(vectorized, "_MAX_PAIRS", 10)
    sim = VectorizedSimulation(scenario, seed=1, vehicle_policy=AlwaysOffload())
    assert sim.advance() is not None
    assert sim._mask.shape == (2, 5)
    assert sim._mask[0].tolist() == [True, True, True, False, False]
    _compare(scenario)
    monkeypatch.setattr(vectorized, "_MAX_PAIRS", 4)
    _compare(scenario)


def test_seeded_moving_grid_across_batches() -> None:
    trace = grid_mobility(vehicles=10, blocks=4, spacing_m=200, speed_m_s=10, duration_s=4)
    scenario = scenario_from_mobility(
        "moving",
        trace,
        grid_rsus(4, 200),
        duration_s=4,
        arrival_rate_per_vehicle_s=8,
    )
    views, result = _compare(scenario)
    assert len(views) > 256
    assert any(sample.units > 1 for sample in result.infra)


def test_nan_is_still_validated_at_the_event() -> None:
    scenario = _case(Link())
    invalid = Rsu(rsu_id="invalid", x_m=math.nan, y_m=1e6)
    scenario = scenario.model_copy(update={"rsus": (*scenario.rsus, invalid)})
    for engine in (Simulation, VectorizedSimulation):
        sim = engine(scenario, seed=0, vehicle_policy=AlwaysOffload())
        with pytest.raises(ValueError, match="invalid link time or distance"):
            sim.advance()


def test_tiny_and_large_radii_retain_exact_circle_checks() -> None:
    scenario = _case(Link(model="fixed"))
    for radius in (1e-200, 1e200):
        rsus = (
            Rsu(rsu_id="edge", x_m=radius, y_m=0, coverage_m=radius),
            Rsu(rsu_id="far", x_m=radius, y_m=radius, coverage_m=radius),
        )
        views, _ = _compare(scenario.model_copy(update={"rsus": rsus}))
        assert [option.rsu_id for option in views[0].links] == ["edge"]
        assert views[0].links[0].distance_m == radius
