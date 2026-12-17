"""Optional parallel vehicle decisions on the open core's control clock."""

from __future__ import annotations

import heapq
import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

try:
    import numpy as np
    from gymnasium import spaces
    from pettingzoo import ParallelEnv  # type: ignore[import-untyped]
except ImportError as exc:
    raise ImportError(
        "For parallel vehicle control run uv sync --extra rl from a checkout"
    ) from exc

from traffictwin.env.bench import _build
from traffictwin.env.model import MICROSECONDS, Scenario
from traffictwin.env.policies import PLACEMENTS, SCALINGS, AlwaysOffload
from traffictwin.env.scenarios import SCENARIOS
from traffictwin.env.simulator import Placement, Simulation, TaskOutcome, VehicleView

Observations = dict[str, Any]
Infos = dict[str, dict[str, Any]]


class _WindowPolicy(AlwaysOffload):
    """Use the core's fastest-link rule only for vehicles requesting V2I."""

    name = "parallel-vehicles"

    def __init__(self) -> None:
        self.actions: dict[str, int] = {}
        self.offered: Counter[str] = Counter()

    def decide(self, view: VehicleView) -> str | None:
        agent = view.task.vehicle_id
        self.offered[agent] += 1
        return super().decide(view) if self.actions[agent] else None


class _BoundaryReachedError(Exception):
    """Suspend advance() just after a complete, nonterminal control tick."""


class _WindowSimulation(Simulation):
    """Keep the private simulator hooks here. No event is replayed or reordered."""

    def _tick(self) -> None:
        super()._tick()
        # Ticks follow completions and precede creations at the same timestamp.
        # At the horizon let advance() drain the remaining work instead.
        if 0 < self._now < self._horizon:
            raise _BoundaryReachedError

    def run_window(self, placement: Placement) -> bool:
        try:
            while (request := self.advance()) is not None:
                self.place(placement.place(request))
        except _BoundaryReachedError:
            return False
        return True

    def observe(self, agents: list[str]) -> Observations:
        now = self._now
        seen = now - self.scenario.state_age_ms * 1000
        loads = [node.state(seen) for node in self._nodes.values()]
        observations: Observations = {}
        for agent in agents:
            position = self.scenario.mobility.position(agent, now)
            wait = max(0, self._vehicle_free.get(agent, 0) - now)
            values = [now / self._horizon, float(position is not None), wait / MICROSECONDS]
            for rsu, load in zip(self.scenario.rsus, loads, strict=True):
                covered = (
                    position is not None
                    and math.hypot(position[0] - rsu.x_m, position[1] - rsu.y_m) <= rsu.coverage_m
                )
                values.extend((float(covered), load.busy, load.queued, load.units))
            observations[agent] = np.asarray(values, dtype=np.float32)
        return observations

    def collect(
        self, pending: list[tuple[int, int, TaskOutcome]], ended: bool
    ) -> dict[str, list[TaskOutcome]]:
        # The core reports local work at creation and uploads at compute finish.
        # Withhold both until the actual completion time. Drops are already final.
        resolved: dict[str, list[TaskOutcome]] = {}
        for item in self.take_finished():
            due = item.completion_us if item.completion_us is not None else self._now
            heapq.heappush(pending, (due, item.task.index, item))
        while pending and (ended or pending[0][0] <= self._now):
            _, _, item = heapq.heappop(pending)
            resolved.setdefault(item.task.vehicle_id, []).append(replace(item))
        return resolved


class VehicleEnv(ParallelEnv[str, Any, int]):  # type: ignore[misc]
    """One local (0) or fastest available V2I (1) preference per vehicle per tick.

    An episode spans the scenario, including draining outstanding work. Each
    resolved task earns its vehicle +1 on time or -1 otherwise. See docs/learning.md.
    """

    metadata = {"name": "traffictwin_vehicles_v1", "render_modes": []}
    render_mode = None

    def __init__(
        self,
        scenario: Scenario | str = "grid-small",
        *,
        placement: str = "ingress",
        scaling: str = "fixed",
    ) -> None:
        self.scenario = SCENARIOS[scenario]() if isinstance(scenario, str) else scenario
        self._placement_spec = placement
        self._scaling_spec = scaling
        self.possible_agents = sorted(
            set(self.scenario.mobility.vehicles)
            | {t.vehicle_id for t in self.scenario.explicit_tasks}
        )
        self.agents: list[str] = []
        size = 3 + 4 * len(self.scenario.rsus)
        self.observation_spaces = {
            a: spaces.Box(0.0, np.inf, (size,), np.float32) for a in self.possible_agents
        }
        self.action_spaces = {a: spaces.Discrete(2) for a in self.possible_agents}
        self._seed = 0
        self._simulation: _WindowSimulation | None = None
        self._pending: list[tuple[int, int, TaskOutcome]] = []

    def observation_space(self, agent: str) -> spaces.Box:
        return self.observation_spaces[agent]

    def action_space(self, agent: str) -> spaces.Discrete:
        return self.action_spaces[agent]

    def reset(
        self, seed: int | None = None, options: dict[str, Any] | None = None
    ) -> tuple[Observations, Infos]:
        """Start a fresh workload, advancing the seed by one when omitted."""
        if seed is None:
            seed = self._seed + 1
        if type(seed) is not int or seed < 0:
            raise ValueError("seed must be a nonnegative integer")
        self._policy = _WindowPolicy()
        self._placement: Placement = _build("placement", self._placement_spec, PLACEMENTS)
        self._placement.reset(self.scenario, seed)
        self._simulation = _WindowSimulation(
            self.scenario,
            seed=seed,
            vehicle_policy=self._policy,
            scaling=_build("scaling", self._scaling_spec, SCALINGS),
        )
        self._seed = seed
        self._pending.clear()
        self.agents = self.possible_agents.copy()
        for index, agent in enumerate(self.agents):
            self.action_space(agent).seed(seed + index)
        return self._simulation.observe(self.agents), {
            a: {"workload_seed": seed} for a in self.agents
        }

    def step(
        self, actions: Mapping[str, int | np.integer[Any]]
    ) -> tuple[Observations, dict[str, float], dict[str, bool], dict[str, bool], Infos]:
        """Apply one complete joint action and advance to the next control tick."""
        sim = self._simulation
        if sim is None or not self.agents:
            raise RuntimeError("call reset() before stepping a new episode")
        if not isinstance(actions, Mapping) or actions.keys() != set(self.agents):
            raise ValueError("provide exactly one action per live vehicle")
        for agent, action in actions.items():
            if isinstance(action, (bool, np.bool_)) or not self.action_space(agent).contains(
                action
            ):
                raise ValueError(f"invalid action for {agent!r}, expected 0 or 1")
        self._policy.actions = {a: int(value) for a, value in actions.items()}
        self._policy.offered.clear()
        ended = sim.run_window(self._placement)
        resolved = sim.collect(self._pending, ended)
        agents = self.agents
        infos: Infos = {}
        rewards = {}
        for agent in agents:
            items = resolved.get(agent, [])
            rewards[agent] = float(sum(1 if item.on_time else -1 for item in items))
            infos[agent] = {"offered": self._policy.offered[agent], "outcomes": items}
        if ended:
            labels = {
                "vehicle": self._policy.name,
                "placement": self._placement.name,
                "scaling": self._scaling_spec,
            }
            summary = sim.result(labels).summary if sim.tasks else None
            for info in infos.values():
                info["summary"] = dict(summary) if summary is not None else None
            observations: Observations = {
                a: np.zeros(self.observation_space(a).shape, dtype=np.float32) for a in agents
            }
            self.agents = []
        else:
            observations = sim.observe(agents)
        return (
            observations,
            rewards,
            dict.fromkeys(agents, ended),
            dict.fromkeys(agents, False),
            infos,
        )
