"""Contract and simulator parity checks for the optional parallel adapter."""

from typing import Any

import numpy as np
import pytest
from pettingzoo.test import parallel_api_test  # type: ignore[import-untyped]

from traffictwin.env import (
    SCENARIOS,
    ExplicitTask,
    Link,
    MobilityTrace,
    PolicySet,
    Rsu,
    Scenario,
    TaskOutcome,
    run_policy_set,
)
from traffictwin.env.pettingzoo_env import VehicleEnv


def task(name: str, vehicle: str, time: int, cycles: int = 1) -> ExplicitTask:
    return ExplicitTask(
        task_id=name,
        vehicle_id=vehicle,
        arrival_us=time,
        cycles=cycles,
        deadline_us=1_000_000,
        size_bytes=0,
    )


def scenario(*tasks: ExplicitTask) -> Scenario:
    return Scenario(
        name="parallel",
        description="Two vehicles share one server without waiting spaces.",
        duration_s=3,
        mobility=MobilityTrace(
            "synthetic",
            3_000_000,
            {"a": (0,), "b": (0,)},
            {"a": (0,), "b": (0,)},
            {"a": (0,), "b": (0,)},
        ),
        rsus=(Rsu(rsu_id="r", x_m=0, y_m=0, unit_speed_mcycles_s=1, waiting_spaces=0),),
        link=Link(return_ms=500),
        local_speed_mcycles_s=1,
        explicit_tasks=tasks,
    )


def test_parallel_api() -> None:
    env = VehicleEnv(scenario(task("t", "a", 0)))
    parallel_api_test(env, num_cycles=5)


@pytest.mark.parametrize(("action", "policy"), [(0, "always-local"), (1, "always-offload")])
def test_matches_core_action_for_action(action: int, policy: str) -> None:
    spec = SCENARIOS["grid-small"]().model_copy(
        update={"duration_s": 5, "control_interval_s": 2, "state_age_ms": 100}
    )
    env = VehicleEnv(spec, placement="random", scaling="max")
    reference = run_policy_set(spec, PolicySet("ref", policy, "random", "max"), 13)
    for _ in range(2):
        obs, infos = env.reset(seed=13)
        assert all(info == {"workload_seed": 13} for info in infos.values())
        outcomes: list[TaskOutcome] = []
        windows = 0
        offered = 0
        while env.agents:
            agents = env.agents.copy()
            obs, rewards, terminated, truncated, infos = env.step(dict.fromkeys(agents, action))
            windows += 1
            assert set(obs) == set(agents)
            assert all(env.observation_space(a).contains(obs[a]) for a in agents)
            assert all(done == (windows == 3) for done in terminated.values())
            assert not any(truncated.values())
            for agent in agents:
                items = infos[agent]["outcomes"]
                offered += infos[agent]["offered"]
                assert all(item.task.vehicle_id == agent for item in items)
                assert rewards[agent] == sum(1 if item.on_time else -1 for item in items)
                outcomes.extend(items)
        assert windows == 3
        assert offered == len(reference.outcomes)
        assert sorted(outcomes, key=lambda x: x.task.index) == list(reference.outcomes)
        assert all(info["summary"] == reference.summary for info in infos.values())


def test_boundary_actions_drops_and_delayed_rewards() -> None:
    env = VehicleEnv(
        scenario(
            task("upload", "a", 0, 900_000),
            task("drop", "a", 0),
            task("local", "b", 0, 1_500_000),
            task("switch", "b", 1_000_000),
            task("drain", "a", 2_999_999, 2_000_000),
        )
    )
    env.reset(seed=0)
    obs, rewards, _, _, infos = env.step({"b": 0, "a": 1})
    assert rewards == {"a": -1, "b": 0}
    assert [infos[a]["offered"] for a in ("a", "b")] == [2, 1]
    assert infos["a"]["outcomes"][0].drop_reason == "queue_full"
    assert infos["b"]["outcomes"] == [] and obs["b"][2] == 0.5
    _, rewards, _, _, infos = env.step({"a": 0, "b": 1})
    assert rewards == {"a": -1, "b": 0}
    assert [item.decision for item in infos["b"]["outcomes"]] == ["local", "v2i"]
    assert infos["a"]["outcomes"][0].task.task_id == "upload"
    _, rewards, done, _, infos = env.step({"a": 0, "b": 0})
    assert rewards == {"a": -1, "b": 0} and all(done.values())
    assert infos["a"]["outcomes"][0].completion_us == 4_999_999
    assert not env.agents
    with pytest.raises(RuntimeError, match="reset"):
        env.step({})


def test_future_arrivals_are_hidden_and_age_applies_to_rsu_only() -> None:
    first = task("current", "a", 800_000, 900_000)

    def observe(spec: Scenario) -> tuple[Any, ...]:
        env = VehicleEnv(spec)
        initial, info = env.reset(seed=5)
        obs, rewards, _, _, infos = env.step({"a": 1, "b": 0})
        return initial["a"].tolist(), info, obs["a"].tolist(), rewards, infos

    base = scenario(first)
    current = observe(base)
    assert current == observe(scenario(first, task("future", "b", 1_000_000)))
    assert current[2][4] == 1
    assert observe(base.model_copy(update={"state_age_ms": 300}))[2][4] == 0


def test_validation_reset_and_no_coverage() -> None:
    env = VehicleEnv(scenario(task("outside", "c", 0, 2_000_000)))
    with pytest.raises(RuntimeError, match="reset"):
        env.step({})
    with pytest.raises(ValueError, match="seed"):
        env.reset(seed=-1)
    env.reset(seed=10)
    actions = dict.fromkeys(env.agents, 1)
    invalid: list[dict[str, Any]] = [{}, {**actions, "extra": 0}]
    invalid.extend({**actions, "c": v} for v in [-1, 2, True, 0.5])
    for bad in invalid:
        with pytest.raises(ValueError, match="action"):
            env.step(bad)
    env.step(actions)
    obs, infos = env.reset()
    assert infos["c"]["workload_seed"] == 11 and not np.any(obs["c"][:3])
    env.step(actions)
    _, rewards, _, _, infos = env.step(actions)
    assert rewards["c"] == -1
    assert [item.decision for item in infos["c"]["outcomes"]] == ["local"]


def test_empty_workload_and_seeded_spaces() -> None:
    base = SCENARIOS["grid-small"]()
    assert base.workload is not None
    workload = base.workload.model_copy(update={"arrival_rate_per_vehicle_s": 1e-12})
    env = VehicleEnv(base.model_copy(update={"duration_s": 1, "workload": workload}))
    env.reset(seed=123)
    actions = {a: env.action_space(a).sample() for a in env.agents}
    env.reset(seed=123)
    assert actions == {a: env.action_space(a).sample() for a in env.agents}
    obs, rewards, done, truncated, infos = env.step(actions)
    assert not env.agents and all(done.values()) and not any(truncated.values())
    assert all(env.observation_space(a).contains(value) for a, value in obs.items())
    assert not any(rewards.values())
    assert all(info == {"offered": 0, "outcomes": [], "summary": None} for info in infos.values())
