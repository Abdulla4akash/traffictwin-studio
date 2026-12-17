"""Gymnasium environment for the placement decision.

Install the optional dependency first, from a checkout: ``uv sync --extra rl``.

One step is one offloaded task that waits at its ingress. The action is the index
of the roadside unit that serves it. One episode is one full run of the scenario.
"""

from __future__ import annotations

from typing import Any

try:
    import gymnasium
    import numpy as np
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError(
        "The learning environment needs Gymnasium. From a checkout, run: uv sync --extra rl"
    ) from exc

from traffictwin.env.bench import _build
from traffictwin.env.model import Scenario
from traffictwin.env.policies import SCALINGS, VEHICLE_POLICIES
from traffictwin.env.scenarios import SCENARIOS
from traffictwin.env.simulator import PlacementRequest, Simulation, ceil_div

FEATURES_PER_RSU = 4
TASK_FEATURES = 3


class PlacementEnv(gymnasium.Env[Any, Any]):
    """Choose the serving roadside unit for each offloaded task.

    Observation, a float32 vector: for each roadside unit, the busy share of its
    units, the filled share of its waiting room, the active share of its largest
    size and whether it is the ingress; then the task's service time at one unit of
    the ingress, its deadline and its remaining time budget, all in seconds.

    Reward: +1 for each offloaded task that returns on time and -1 for each one that
    is late or dropped, given in the step in which the outcome becomes known. The
    undiscounted return of an episode is therefore on-time minus late offloaded tasks.
    """

    metadata: dict[str, Any] = {"render_modes": []}  # noqa: RUF012

    def __init__(
        self,
        scenario: Scenario | str = "grid-small",
        *,
        vehicle_policy: str = "always-offload",
        scaling: str = "fixed",
    ) -> None:
        self.scenario = SCENARIOS[scenario]() if isinstance(scenario, str) else scenario
        self._vehicle_policy = vehicle_policy
        self._scaling = scaling
        self._rsu_ids = tuple(rsu.rsu_id for rsu in self.scenario.rsus)
        size = FEATURES_PER_RSU * len(self._rsu_ids) + TASK_FEATURES
        self.observation_space = gymnasium.spaces.Box(0.0, np.inf, (size,), np.float32)
        self.action_space = gymnasium.spaces.Discrete(len(self._rsu_ids))
        self._simulation: Simulation | None = None
        self._episode_seed = 0

    def _observe(self, request: PlacementRequest | None) -> Any:  # noqa: ANN401
        values: Any = np.zeros(self.observation_space.shape, dtype=np.float32)
        if request is None:
            return values
        for index, state in enumerate(request.state):
            offset = index * FEATURES_PER_RSU
            values[offset] = state.busy / state.units
            values[offset + 1] = state.queued / max(state.waiting_spaces, 1)
            values[offset + 2] = state.units / state.max_units
            values[offset + 3] = float(state.rsu_id == request.ingress)
        ingress = next(item for item in request.state if item.rsu_id == request.ingress)
        task = request.task
        spent = request.time_us - task.arrival_us
        values[-3] = ceil_div(task.cycles, ingress.unit_speed_mcycles_s) / 1e6
        values[-2] = task.deadline_us / 1e6
        values[-1] = max(task.deadline_us - spent, 0) / 1e6
        return values

    def _reward(self) -> float:
        assert self._simulation is not None
        offloaded = [item for item in self._simulation.take_finished() if item.decision == "v2i"]
        return float(sum(1 if item.on_time else -1 for item in offloaded))

    def reset(
        self, *, seed: int | None = None, options: dict[str, Any] | None = None
    ) -> tuple[Any, dict[str, Any]]:
        """Start a new run. Without a seed, the next workload seed in sequence is used."""

        super().reset(seed=seed)
        self._episode_seed = seed if seed is not None else self._episode_seed + 1
        self._simulation = Simulation(
            self.scenario,
            seed=self._episode_seed,
            vehicle_policy=_build("vehicle policy", self._vehicle_policy, VEHICLE_POLICIES),
            scaling=_build("scaling", self._scaling, SCALINGS),
        )
        request = self._simulation.advance()
        if request is None:
            raise ValueError("this scenario and vehicle policy offload no tasks")
        self._simulation.take_finished()
        return self._observe(request), {"workload_seed": self._episode_seed}

    def step(self, action: Any) -> tuple[Any, float, bool, bool, dict[str, Any]]:  # noqa: ANN401
        if self._simulation is None:
            raise RuntimeError("call reset() before step()")
        if not self.action_space.contains(action):
            raise ValueError(f"action {action!r} is not a roadside unit index")
        self._simulation.place(self._rsu_ids[int(action)])
        request = self._simulation.advance()
        reward = self._reward()
        info: dict[str, Any] = {}
        if request is None:
            result = self._simulation.result(
                {"vehicle": self._vehicle_policy, "placement": "agent", "scaling": self._scaling}
            )
            info["summary"] = dict(result.summary)
        return self._observe(request), reward, request is None, False, info
