"""Causal scaling on small, explicit simulator timelines."""

from dataclasses import replace

from traffictwin.env import SCALINGS, PolicySet, run_benchmark, simulate
from traffictwin.env.model import MICROSECONDS, ExplicitTask, MobilityTrace, Rsu, Scenario
from traffictwin.env.policies import AlwaysOffload, Ingress, ProactiveUnits
from traffictwin.env.simulator import RsuState


def _scenario(delay: int = 2) -> Scenario:
    return Scenario(
        name="scale",
        description="One long task at a two-unit RSU",
        duration_s=8,
        scaling_delay_s=delay,
        mobility=MobilityTrace("fixture", MICROSECONDS, {"v": (0,)}, {"v": (0.0,)}, {"v": (0.0,)}),
        rsus=(Rsu(rsu_id="a", x_m=0, y_m=0, units=2, max_units=4, unit_speed_mcycles_s=1),),
        explicit_tasks=(
            ExplicitTask(
                task_id="one",
                vehicle_id="v",
                arrival_us=1,
                cycles=4 * MICROSECONDS,
                size_bytes=0,
                deadline_us=5 * MICROSECONDS,
            ),
        ),
    )


def test_growth_needs_history_and_uses_delay_without_stacking_requests() -> None:
    idle = RsuState("a", 2, 0, 0, 8, 4, 1)
    busy = replace(idle, busy=1)
    policy = ProactiveUnits()
    policy.reset(_scenario(delay=0), seed=1)
    assert policy.units(0, (idle,)) is None
    # Projecting one interval gives exactly two tasks, which still fit.
    assert policy.units(MICROSECONDS, (busy,)) is None

    policy.reset(_scenario(), seed=1)
    assert policy.units(0, (idle,)) is None
    assert policy.units(MICROSECONDS, (busy,)) == {"a": 3}
    assert policy.units(2 * MICROSECONDS, (replace(busy, busy=2, queued=3),)) is None
    # Reset during a pending change. No stale target or rising trend survives.
    policy.reset(_scenario(), seed=2)
    assert policy.units(0, (idle,)) is None
    policy.reset(_scenario(), seed=3)
    assert policy.units(MICROSECONDS, (busy,)) is None
    assert policy.units(2 * MICROSECONDS, (replace(busy, busy=2),)) == {"a": 3}


def test_backlog_ceiling_and_independent_idle_floor() -> None:
    scenario = _scenario(delay=0)
    other = Rsu(rsu_id="b", x_m=1, y_m=1, units=1, max_units=2)
    policy = ProactiveUnits()
    policy.reset(scenario.model_copy(update={"rsus": (*scenario.rsus, other)}), seed=1)
    idle = RsuState("a", 2, 0, 0, 8, 4, 1)
    full = RsuState("b", 1, 1, 5, 8, 2, 1)
    assert policy.units(0, (idle, full)) == {"b": 2}
    assert policy.units(MICROSECONDS, (replace(full, units=2, busy=2), idle)) is None
    quiet = replace(full, units=2, busy=0, queued=0)
    assert policy.units(2 * MICROSECONDS, (idle, quiet)) is None
    assert policy.units(3 * MICROSECONDS, (idle, quiet)) == {"b": 1}
    for tick in range(4, 10):
        assert policy.units(tick * MICROSECONDS, (idle, replace(quiet, units=1))) is None


def test_simulator_applies_both_changes_after_delay_without_future_tasks() -> None:
    scenario = _scenario()
    policy = ProactiveUnits()
    result = simulate(
        scenario, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress(), scaling=policy
    )
    assert all(sample.queued == 0 for sample in result.infra)
    # Rise at t=1, spare at t=3 and 4. Changes arrive at t=3 and 6.
    assert [sample.units for sample in result.infra] == [2, 2, 2, 3, 3, 3, 2, 2, 2]
    assert result.unit_seconds == 19
    (task,) = scenario.explicit_tasks
    later = task.model_copy(update={"task_id": "later", "arrival_us": 6 * MICROSECONDS + 1})
    changed = scenario.model_copy(update={"explicit_tasks": (task, later)})
    replay = simulate(
        changed, seed=2, vehicle_policy=AlwaysOffload(), placement=Ingress(), scaling=policy
    )
    assert replay.infra[:7] == result.infra[:7]


def test_registered_baselines_in_full_benchmark() -> None:
    assert tuple(SCALINGS) == ("fixed", "max", "reactive", "proactive")
    policies = [PolicySet(name, scaling=name) for name in SCALINGS]
    policies.append(PolicySet.parse("peer=peer-if-available/ingress/proactive"))
    report = run_benchmark(_scenario(), policies, [1, 2, 3], repetitions=1000)
    assert report["evidence"] == "SIMULATED_EXPLORATORY"
    assert report["baseline"] == "fixed"
    rows = report["policy_sets"]
    assert [row["scaling"] for row in rows] == [*SCALINGS, "proactive"]
    assert rows[-1]["vehicle"] == "peer-if-available"
    for row, expected in zip(rows, (16, 28, 16, 19, 16), strict=True):
        assert [run["unit_seconds"] for run in row["per_seed"]] == [expected] * 3
