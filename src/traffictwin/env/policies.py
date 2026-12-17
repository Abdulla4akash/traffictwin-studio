"""Baseline policies. Each one is small enough to read in a minute and to copy."""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping

from traffictwin.env.model import MICROSECONDS, Scenario
from traffictwin.env.simulator import (
    PeerOption,
    Placement,
    PlacementRequest,
    RsuState,
    Scaling,
    VehiclePolicy,
    VehicleView,
    ceil_div,
)


class _Stateless:
    def reset(self, scenario: Scenario, seed: int) -> None:
        return None


# -- vehicle policies --------------------------------------------------------


class AlwaysLocal(_Stateless):
    """Run every task on the vehicle."""

    name = "always-local"

    def decide(self, view: VehicleView) -> str | None:
        return None


class PeerIfAvailable(_Stateless):
    """Use the nearest available peer, falling back to local execution."""

    name = "peer-if-available"

    def decide(self, view: VehicleView) -> PeerOption | None:
        return view.peer


class AlwaysOffload(_Stateless):
    """Upload every task over the fastest link. Run it locally when there is no coverage."""

    name = "always-offload"

    def decide(self, view: VehicleView) -> str | None:
        return view.links[0].rsu_id if view.links else None


class LocalIfFeasible(_Stateless):
    """Run a task locally when the vehicle can finish it before the deadline."""

    name = "local-if-feasible"

    def decide(self, view: VehicleView) -> str | None:
        if not view.links:
            return None
        if view.local_wait_us + view.local_service_us <= view.task.deadline_us:
            return None
        return view.links[0].rsu_id


class RandomOffload:
    """Upload each task with probability one half when there is coverage."""

    name = "random-offload"

    def __init__(self) -> None:
        self._rng = random.Random(0)  # noqa: S311 - simulation, not security

    def reset(self, scenario: Scenario, seed: int) -> None:
        self._rng = random.Random(  # noqa: S311 - simulation, not security
            f"traffictwin.env|{self.name}|{seed}"
        )

    def decide(self, view: VehicleView) -> str | None:
        if view.links and self._rng.random() < 0.5:
            return view.links[0].rsu_id
        return None


# -- placement ---------------------------------------------------------------


def expected_wait_us(state: RsuState, request: PlacementRequest) -> float:
    """Estimate the delay before service starts, from the observed load only."""

    hop = 0 if state.rsu_id == request.ingress else request.backhaul_us
    if state.busy < state.units:
        return float(hop)
    if state.queued >= state.waiting_spaces:
        return float("inf")
    typical = request.task.cycles / state.unit_speed_mcycles_s
    return hop + (state.queued + 1) * typical / max(state.units, 1)


class Ingress(_Stateless):
    """Serve every task where it arrives. No forwarding."""

    name = "ingress"

    def place(self, request: PlacementRequest) -> str:
        return request.ingress


class LeastLoaded(_Stateless):
    """Forward each task to the roadside unit with the shortest expected wait."""

    name = "least-loaded"

    def place(self, request: PlacementRequest) -> str:
        return min(
            request.state,
            key=lambda state: (
                expected_wait_us(state, request),
                state.rsu_id != request.ingress,
                state.rsu_id,
            ),
        ).rsu_id


class PowerOfTwo:
    """Compare the ingress with one random other unit and take the shorter wait."""

    name = "power-of-two"

    def __init__(self) -> None:
        self._rng = random.Random(0)  # noqa: S311 - simulation, not security

    def reset(self, scenario: Scenario, seed: int) -> None:
        self._rng = random.Random(  # noqa: S311 - simulation, not security
            f"traffictwin.env|{self.name}|{seed}"
        )

    def place(self, request: PlacementRequest) -> str:
        others = [state for state in request.state if state.rsu_id != request.ingress]
        if not others:
            return request.ingress
        other = self._rng.choice(others)
        home = next(state for state in request.state if state.rsu_id == request.ingress)
        if expected_wait_us(other, request) < expected_wait_us(home, request):
            return other.rsu_id
        return request.ingress


class RandomPlacement:
    """Serve each task at a uniformly random roadside unit."""

    name = "random"

    def __init__(self) -> None:
        self._rng = random.Random(0)  # noqa: S311 - simulation, not security

    def reset(self, scenario: Scenario, seed: int) -> None:
        self._rng = random.Random(  # noqa: S311 - simulation, not security
            f"traffictwin.env|{self.name}|{seed}"
        )

    def place(self, request: PlacementRequest) -> str:
        return self._rng.choice(request.state).rsu_id


# -- scaling -----------------------------------------------------------------


class FixedUnits(_Stateless):
    """Keep the unit counts written in the scenario."""

    name = "fixed"

    def units(self, time_us: int, state: tuple[RsuState, ...]) -> Mapping[str, int] | None:
        return None


class MaxUnits(_Stateless):
    """Run every roadside unit at its largest size for the whole run."""

    name = "max"

    def units(self, time_us: int, state: tuple[RsuState, ...]) -> Mapping[str, int] | None:
        return {item.rsu_id: item.max_units for item in state} if time_us == 0 else None


class ReactiveUnits:
    """Add a unit when tasks are waiting. Remove one after a quiet period.

    This is a threshold rule of the kind used by horizontal autoscalers: scale out
    at once on backlog, scale in only after ``cooldown_s`` seconds with an idle unit.
    """

    name = "reactive"

    def __init__(self, cooldown_s: int = 10) -> None:
        self._cooldown_us = cooldown_s * MICROSECONDS
        self._floor: dict[str, int] = {}
        self._wanted: dict[str, int] = {}
        self._quiet_since: dict[str, int] = {}

    def reset(self, scenario: Scenario, seed: int) -> None:
        self._floor = {rsu.rsu_id: rsu.units for rsu in scenario.rsus}
        self._wanted = dict(self._floor)
        self._quiet_since = {}

    def units(self, time_us: int, state: tuple[RsuState, ...]) -> Mapping[str, int] | None:
        changes: dict[str, int] = {}
        for item in state:
            wanted = self._wanted[item.rsu_id]
            if item.queued > 0:
                self._quiet_since.pop(item.rsu_id, None)
                wanted = min(wanted + 1, item.max_units)
            elif item.busy < wanted:
                since = self._quiet_since.setdefault(item.rsu_id, time_us)
                if time_us - since >= self._cooldown_us:
                    wanted = max(wanted - 1, self._floor[item.rsu_id])
                    self._quiet_since[item.rsu_id] = time_us
            else:
                self._quiet_since.pop(item.rsu_id, None)
            if wanted != self._wanted[item.rsu_id]:
                self._wanted[item.rsu_id] = changes[item.rsu_id] = wanted
        return changes or None


class ProactiveUnits:
    """Project rising load through the scaling delay and one control interval."""

    name = "proactive"

    def __init__(self) -> None:
        self._horizon_us = 0
        self._floor: dict[str, int] = {}
        self._wanted: dict[str, int] = {}
        self._previous: dict[str, tuple[int, int]] = {}
        self._spare: set[str] = set()

    def reset(self, scenario: Scenario, seed: int) -> None:
        self._horizon_us = (scenario.scaling_delay_s + scenario.control_interval_s) * MICROSECONDS
        self._floor = {rsu.rsu_id: rsu.units for rsu in scenario.rsus}
        self._wanted = dict(self._floor)
        self._previous.clear()
        self._spare.clear()

    def units(self, time_us: int, state: tuple[RsuState, ...]) -> Mapping[str, int] | None:
        changes: dict[str, int] = {}
        for item in state:
            key = item.rsu_id
            load = item.busy + item.queued
            last_time, last_load = self._previous.get(key, (time_us, load))
            self._previous[key] = (time_us, load)
            if item.units != self._wanted[key]:
                # Keep sampling while the simulator applies the outstanding request.
                continue

            forecast = load
            elapsed = time_us - last_time
            if elapsed > 0 and load > last_load:
                # Round fractional demand up to a whole compute unit.
                forecast += ceil_div((load - last_load) * self._horizon_us, elapsed)

            if forecast < item.units and item.units > self._floor[key]:
                if key not in self._spare:
                    self._spare.add(key)
                    continue
                changes[key] = item.units - 1
            elif forecast > item.units and item.units < item.max_units:
                changes[key] = item.units + 1
            self._spare.discard(key)

        self._wanted.update(changes)
        return changes or None


VEHICLE_POLICIES: Mapping[str, Callable[[], VehiclePolicy]] = {
    AlwaysLocal.name: AlwaysLocal,
    AlwaysOffload.name: AlwaysOffload,
    LocalIfFeasible.name: LocalIfFeasible,
    RandomOffload.name: RandomOffload,
    PeerIfAvailable.name: PeerIfAvailable,
}
PLACEMENTS: Mapping[str, Callable[[], Placement]] = {
    Ingress.name: Ingress,
    LeastLoaded.name: LeastLoaded,
    PowerOfTwo.name: PowerOfTwo,
    RandomPlacement.name: RandomPlacement,
}
SCALINGS: Mapping[str, Callable[[], Scaling]] = {
    FixedUnits.name: FixedUnits,
    MaxUnits.name: MaxUnits,
    ReactiveUnits.name: ReactiveUnits,
    ProactiveUnits.name: ProactiveUnits,
}
