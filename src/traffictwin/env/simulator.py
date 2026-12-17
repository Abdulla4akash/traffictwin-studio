"""Deterministic event simulator for task offloading and roadside compute.

The simulator keeps time in integer microseconds. One run is a pure function of
the scenario, the seed and the policies. The placement decision is handed back to
the caller, so the same loop serves plain Python policies and a learning
environment.
"""

from __future__ import annotations

import bisect
import heapq
import math
import random
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from traffictwin.env.model import MICROSECONDS, Link, Rsu, Scenario

_COMPLETE, _SCALE, _TICK, _CREATE, _ARRIVE = range(5)


def ceil_div(numerator: int, denominator: int) -> int:
    """Round an integer division up, as the Studio queue model does."""

    return (numerator + denominator - 1) // denominator


def uplink_mbps(link: Link, distance_m: float, *, time_us: int = 0) -> int:
    """Return the whole-megabit uplink rate at one distance."""

    if time_us < 0 or not math.isfinite(distance_m) or distance_m < 0:
        raise ValueError("invalid link time or distance")
    if link.model == "measured":
        index = bisect.bisect_right(link.samples, time_us, key=lambda sample: sample.time_us)
        return link.samples[index - 1].mbps
    if link.model == "custom":
        raise ValueError("custom links require a link_model in Simulation")
    if link.model == "fixed":
        return link.fixed_uplink_mbps
    distance = max(distance_m, 1.0)
    path_loss_db = (
        32.4
        + 10.0 * link.path_loss_exponent * math.log10(distance)
        + 20.0 * math.log10(link.carrier_ghz)
    )
    noise_dbm = -174.0 + 10.0 * math.log10(link.bandwidth_mhz * 1e6) + link.noise_figure_db
    snr = 10.0 ** ((link.tx_power_dbm - path_loss_db - noise_dbm) / 10.0)
    efficiency = min(math.log2(1.0 + snr), link.max_spectral_efficiency)
    return max(1, math.floor(link.bandwidth_mhz * efficiency))


@dataclass(frozen=True)
class Task:
    """One computing request. ``deadline_us`` is relative to ``arrival_us``."""

    index: int
    task_id: str
    vehicle_id: str
    task_class: str
    arrival_us: int
    deadline_us: int
    cycles: int
    size_bytes: int
    ingress: str | None = None


class LinkModel(Protocol):
    """Pure user model. The source identifies the implementation and settings."""

    source: str

    def rate_mbps(self, task: Task, rsu: Rsu, distance_m: float, seed: int) -> int: ...


@dataclass(frozen=True)
class PeerOption:
    vehicle_id: str
    distance_m: float
    upload_us: int


@dataclass(frozen=True)
class LinkOption:
    """One roadside unit that covers the vehicle when the task is created."""

    rsu_id: str
    distance_m: float
    uplink_mbps: int
    upload_us: int


@dataclass(frozen=True)
class VehicleView:
    """What a vehicle knows when it decides where a task runs."""

    task: Task
    local_wait_us: int
    local_service_us: int
    links: tuple[LinkOption, ...]
    peer: PeerOption | None = None


@dataclass(frozen=True)
class RsuState:
    """Load at one roadside unit, as seen by the infrastructure controller."""

    rsu_id: str
    units: int
    busy: int
    queued: int
    waiting_spaces: int
    max_units: int
    unit_speed_mcycles_s: int


@dataclass(frozen=True)
class PlacementRequest:
    """One offloaded task waiting at its ingress for a placement decision."""

    task: Task
    time_us: int
    ingress: str
    backhaul_us: int
    state: tuple[RsuState, ...]


class VehiclePolicy(Protocol):
    """Choose local (None), an ingress ID or the offered peer."""

    name: str

    def reset(self, scenario: Scenario, seed: int) -> None: ...

    def decide(self, view: VehicleView) -> str | PeerOption | None: ...


class Placement(Protocol):
    """Choose the roadside unit that serves one offloaded task."""

    name: str

    def reset(self, scenario: Scenario, seed: int) -> None: ...

    def place(self, request: PlacementRequest) -> str: ...


class Scaling(Protocol):
    """Choose the number of compute units at each roadside unit."""

    name: str

    def reset(self, scenario: Scenario, seed: int) -> None: ...

    def units(self, time_us: int, state: tuple[RsuState, ...]) -> Mapping[str, int] | None: ...


@dataclass
class TaskOutcome:
    """Everything that happened to one task."""

    task: Task
    decision: str = "local"
    ingress: str | None = None
    target: str | None = None
    uplink_mbps: int | None = None
    uploaded_us: int | None = None
    admitted_us: int | None = None
    started_us: int | None = None
    finished_us: int | None = None
    completion_us: int | None = None
    drop_reason: str | None = None
    placement_request: PlacementRequest | None = None
    observation_age_us: int | None = None
    peer_id: str | None = None
    upload_started_us: int | None = None
    transmit_energy_nj: int | None = None
    compute_energy_nj: int | None = None

    @property
    def energy_nj(self) -> int | None:
        if self.transmit_energy_nj is None or self.compute_energy_nj is None:
            return None
        return self.transmit_energy_nj + self.compute_energy_nj

    @property
    def completed(self) -> bool:
        return self.completion_us is not None

    @property
    def latency_us(self) -> int | None:
        if self.completion_us is None:
            return None
        return self.completion_us - self.task.arrival_us

    @property
    def on_time(self) -> bool:
        latency = self.latency_us
        return latency is not None and latency <= self.task.deadline_us


@dataclass(frozen=True)
class InfraSample:
    """Load at one roadside unit at one control tick."""

    time_us: int
    rsu_id: str
    queued: int
    busy: int
    units: int
    arrivals: int
    drops: int


@dataclass(frozen=True)
class RunResult:
    """The complete, deterministic record of one run."""

    scenario: Scenario
    seed: int
    policies: Mapping[str, str]
    outcomes: tuple[TaskOutcome, ...]
    infra: tuple[InfraSample, ...]
    unit_seconds: float
    summary: Mapping[str, float | None]


def generate_tasks(scenario: Scenario, seed: int) -> tuple[Task, ...]:
    """Create the workload. It depends on the scenario and seed only, never on a policy."""

    horizon = scenario.duration_s * MICROSECONDS
    drafts: list[tuple[int, str, int, str, int, int, int, str | None, str | None]] = []
    if scenario.workload is None:
        for item in scenario.explicit_tasks:
            if item.arrival_us < horizon:
                drafts.append(
                    (
                        item.arrival_us,
                        item.vehicle_id,
                        0,
                        item.task_class,
                        item.deadline_us,
                        item.cycles,
                        item.size_bytes,
                        item.ingress,
                        item.task_id,
                    )
                )
        drafts.sort(key=lambda draft: draft[0])
    else:
        classes = scenario.workload.classes
        weights = [item.weight for item in classes]
        rate = scenario.workload.arrival_rate_per_vehicle_s
        for vehicle in scenario.mobility.vehicles:
            rng = random.Random(  # noqa: S311 - simulation, not security
                f"traffictwin.env|tasks|{seed}|{vehicle}"
            )
            class_rng = cycles_rng = rng
            if scenario.workload.split_streams:
                class_rng = random.Random(f"traffictwin.env|class|{seed}|{vehicle}")  # noqa: S311
                cycles_rng = random.Random(f"traffictwin.env|cycles|{seed}|{vehicle}")  # noqa: S311
            first, end = scenario.mobility.presence_us(vehicle)
            clock = first
            count = 0
            while True:
                clock += max(1, round(rng.expovariate(rate) * MICROSECONDS))
                if clock >= min(end, horizon):
                    break
                chosen = class_rng.choices(classes, weights)[0]
                cycles = chosen.cycles
                if chosen.cycles_distribution == "exponential":
                    cycles = max(1, round(cycles_rng.expovariate(1.0 / chosen.cycles)))
                drafts.append(
                    (
                        clock,
                        vehicle,
                        count,
                        chosen.name,
                        chosen.deadline_ms * 1000,
                        cycles,
                        chosen.size_bytes,
                        None,
                        None,
                    )
                )
                count += 1
        drafts.sort(key=lambda draft: draft[:3])
    return tuple(
        Task(
            index=index,
            task_id=draft[8] or f"task-{index + 1:07d}",
            vehicle_id=draft[1],
            task_class=draft[3],
            arrival_us=draft[0],
            deadline_us=draft[4],
            cycles=draft[5],
            size_bytes=draft[6],
            ingress=draft[7],
        )
        for index, draft in enumerate(drafts)
    )


@dataclass
class _Node:
    rsu: Rsu
    units: int
    busy: int = 0
    waiting: deque[int] = field(default_factory=deque)
    arrivals: int = 0
    drops: int = 0
    history_times: list[int] = field(default_factory=list)
    history: list[tuple[int, int, int]] = field(default_factory=list)

    def record(self, time_us: int) -> None:
        entry = (self.units, self.busy, len(self.waiting))
        if self.history_times and self.history_times[-1] == time_us:
            self.history[-1] = entry
        else:
            self.history_times.append(time_us)
            self.history.append(entry)

    def state(self, time_us: int | None = None) -> RsuState:
        units, busy, queued = self.units, self.busy, len(self.waiting)
        if time_us is not None:
            index = bisect.bisect_right(self.history_times, time_us) - 1
            units, busy, queued = self.history[index] if index >= 0 else (self.rsu.units, 0, 0)
        return RsuState(
            rsu_id=self.rsu.rsu_id,
            units=units,
            busy=busy,
            queued=queued,
            waiting_spaces=self.rsu.waiting_spaces,
            max_units=self.rsu.max_units,
            unit_speed_mcycles_s=self.rsu.unit_speed_mcycles_s,
        )


class Simulation:
    """One run that stops whenever an offloaded task needs a placement decision."""

    def __init__(
        self,
        scenario: Scenario,
        *,
        seed: int,
        vehicle_policy: VehiclePolicy,
        scaling: Scaling | None = None,
        link_model: LinkModel | None = None,
    ) -> None:
        if seed < 0:
            raise ValueError("seed must not be negative")
        if scenario.link.model == "custom":
            if link_model is None or link_model.source != scenario.link.source:
                raise ValueError("custom link_model must match the configured source")
        elif link_model is not None:
            raise ValueError("link_model requires a custom link")
        self._link_model = link_model
        self._channel_free: dict[str, int] = {}
        self._vehicles = scenario.mobility.vehicles if scenario.peer else ()
        self.scenario = scenario
        self.seed = seed
        self._vehicle_policy = vehicle_policy
        self._scaling = scaling
        vehicle_policy.reset(scenario, seed)
        if scaling is not None:
            scaling.reset(scenario, seed)
        self._nodes = {rsu.rsu_id: _Node(rsu, rsu.units) for rsu in scenario.rsus}
        for node in self._nodes.values():
            node.record(0)
        self._order = tuple(self._nodes)
        self.tasks = generate_tasks(scenario, seed)
        self.outcomes = [TaskOutcome(task) for task in self.tasks]
        self._vehicle_free: dict[str, int] = {}
        self._events: list[tuple[int, int, int, int, str]] = []
        self._counter = 0
        self._pending: PlacementRequest | None = None
        self._finished: list[TaskOutcome] = []
        self._infra: list[InfraSample] = []
        self._unit_us = 0
        self._unit_clock = 0
        self._now = 0
        self._horizon = scenario.duration_s * MICROSECONDS
        for task in self.tasks:
            self._push(task.arrival_us, _CREATE, task.index, "")
        interval = scenario.control_interval_s * MICROSECONDS
        for tick in range(0, self._horizon + 1, interval):
            self._push(tick, _TICK, 0, "")

    # -- public API ---------------------------------------------------------

    def advance(self) -> PlacementRequest | None:
        """Run until a task needs a placement decision. Return ``None`` at the end."""

        if self._pending is not None:
            raise RuntimeError("call place() before advance()")
        while self._events:
            time_us, kind, key, _, name = heapq.heappop(self._events)
            self._now = time_us
            if kind == _COMPLETE:
                self._complete(key, name)
            elif kind == _SCALE:
                self._apply_scale(name, key)
            elif kind == _TICK:
                self._tick()
            elif kind == _CREATE:
                self._create(self.tasks[key])
            elif name:
                self._admit(self.tasks[key], name)
            else:
                self._pending = self._request(self.tasks[key])
                return self._pending
        self._account_units(self._horizon)
        return None

    def place(self, rsu_id: str) -> None:
        """Serve the pending task at ``rsu_id``."""

        request = self._pending
        if request is None:
            raise RuntimeError("no task is waiting for a placement decision")
        if rsu_id not in self._nodes:
            raise ValueError(f"unknown roadside unit: {rsu_id}")
        self._pending = None
        outcome = self.outcomes[request.task.index]
        outcome.target = rsu_id
        if rsu_id == request.ingress:
            self._admit(request.task, rsu_id)
        else:
            self._push(self._now + request.backhaul_us, _ARRIVE, request.task.index, rsu_id)

    def take_finished(self) -> tuple[TaskOutcome, ...]:
        """Return the tasks that finished or were dropped since the last call."""

        finished, self._finished = tuple(self._finished), []
        return finished

    def state(self) -> tuple[RsuState, ...]:
        return tuple(self._nodes[rsu_id].state() for rsu_id in self._order)

    def result(self, policies: Mapping[str, str]) -> RunResult:
        if self._events or self._pending is not None:
            raise RuntimeError("the run has not finished")
        outcomes = tuple(self.outcomes)
        return RunResult(
            scenario=self.scenario,
            seed=self.seed,
            policies=dict(policies),
            outcomes=outcomes,
            infra=tuple(self._infra),
            unit_seconds=self._unit_us / MICROSECONDS,
            summary=summarise(outcomes, self._unit_us / MICROSECONDS),
        )

    # -- events -------------------------------------------------------------

    def _push(self, time_us: int, kind: int, key: int, name: str) -> None:
        self._counter += 1
        heapq.heappush(self._events, (time_us, kind, key, self._counter, name))

    def _links(self, task: Task) -> tuple[LinkOption, ...]:
        position = self.scenario.mobility.position(task.vehicle_id, task.arrival_us)
        return self._links_from(task, position, self.scenario.rsus)

    def _links_from(
        self, task: Task, position: tuple[float, float] | None, candidates: Iterable[Rsu]
    ) -> tuple[LinkOption, ...]:
        """Resolve coverage, rates and ordering for a conservative set of candidates."""

        options: list[LinkOption] = []
        for rsu in candidates:
            if task.ingress is not None:
                if rsu.rsu_id != task.ingress:
                    continue
                distance = 0.0
            elif position is None:
                continue
            else:
                distance = math.hypot(position[0] - rsu.x_m, position[1] - rsu.y_m)
                if distance > rsu.coverage_m:
                    continue
            if self._link_model is None:
                rate = uplink_mbps(self.scenario.link, distance, time_us=self._now)
            else:
                rate = self._link_model.rate_mbps(task, rsu, distance, self.seed)
                if type(rate) is not int or rate < 1:
                    raise ValueError("link_model must return positive integer Mbps")
            options.append(
                LinkOption(rsu.rsu_id, distance, rate, ceil_div(task.size_bytes * 8, rate))
            )
        options.sort(key=lambda option: (-option.uplink_mbps, option.distance_m, option.rsu_id))
        return tuple(options)

    def _peer(self, task: Task, service: int) -> PeerOption | None:
        config = self.scenario.peer
        trace = self.scenario.mobility
        if config is None or (origin := trace.position(task.vehicle_id, self._now)) is None:
            return None
        upload = ceil_div(task.size_bytes * 8, config.mbps)
        best = None
        for other in self._vehicles:
            if other == task.vehicle_id or self._vehicle_free.get(other, 0) > self._now:
                continue
            position = trace.position(other, self._now)
            if position is None or trace.presence_us(other)[1] < self._now + upload + service:
                continue
            distance = math.dist(origin, position)
            if distance <= config.range_m and (best is None or distance < best.distance_m):
                best = PeerOption(other, distance, upload)
        return best

    def _finish(self, outcome: TaskOutcome) -> None:
        power = self.scenario.energy
        if power is not None:
            outcome.transmit_energy_nj = outcome.compute_energy_nj = 0
            if outcome.upload_started_us is not None and outcome.uploaded_us is not None:
                outcome.transmit_energy_nj = power.transmit_mw * (
                    outcome.uploaded_us - outcome.upload_started_us
                )
            if outcome.started_us is not None and outcome.finished_us is not None:
                mw = power.rsu_mw if outcome.decision == "v2i" else power.vehicle_mw
                outcome.compute_energy_nj = mw * (outcome.finished_us - outcome.started_us)
        self._finished.append(outcome)

    def _create(self, task: Task) -> None:
        outcome = self.outcomes[task.index]
        free = max(self._now, self._vehicle_free.get(task.vehicle_id, 0))
        service = ceil_div(task.cycles, self.scenario.local_speed_mcycles_s)
        links = self._links(task)
        peer = self._peer(task, service)
        choice = self._vehicle_policy.decide(
            VehicleView(task, free - self._now, service, links, peer)
        )
        if isinstance(choice, PeerOption):
            if peer is None or peer != choice or self.scenario.peer is None:
                raise ValueError("vehicle policy chose an unavailable peer")
            outcome.decision = "v2v"
            outcome.peer_id = peer.vehicle_id
            outcome.uplink_mbps = self.scenario.peer.mbps
            outcome.upload_started_us = self._now
            outcome.uploaded_us = outcome.started_us = self._now + peer.upload_us
            outcome.finished_us = outcome.started_us + service
            self._vehicle_free[peer.vehicle_id] = outcome.finished_us
            outcome.completion_us = outcome.finished_us + self.scenario.link.return_ms * 1000
            self._finish(outcome)
            return
        if choice is None:
            outcome.decision = "local"
            outcome.started_us = free
            outcome.finished_us = outcome.completion_us = free + service
            self._vehicle_free[task.vehicle_id] = free + service
            self._finish(outcome)
            return
        chosen = next((option for option in links if option.rsu_id == choice), None)
        if chosen is None:
            raise ValueError(
                f"vehicle policy chose {choice!r}, which does not cover task {task.task_id}"
            )
        outcome.decision = "v2i"
        outcome.ingress = chosen.rsu_id
        outcome.uplink_mbps = chosen.uplink_mbps
        start = self._now
        limit = self.scenario.link.shared_wait_limit_us
        if limit is not None and chosen.upload_us:
            start = max(start, self._channel_free.get(chosen.rsu_id, 0))
            if start - self._now > limit:
                outcome.drop_reason = "channel_busy"
                self._finish(outcome)
                return
            self._channel_free[chosen.rsu_id] = start + chosen.upload_us
        outcome.upload_started_us = start
        outcome.uploaded_us = start + chosen.upload_us
        self._push(outcome.uploaded_us, _ARRIVE, task.index, "")

    def _request(self, task: Task) -> PlacementRequest:
        ingress = self.outcomes[task.index].ingress
        assert ingress is not None
        age = self.scenario.state_age_ms * 1000
        seen = max(0, self._now - age)
        outcome = self.outcomes[task.index]
        outcome.observation_age_us = self._now - seen
        outcome.placement_request = PlacementRequest(
            task=task,
            time_us=self._now,
            ingress=ingress,
            backhaul_us=self.scenario.link.backhaul_ms * 1000,
            state=tuple(self._nodes[rsu_id].state(seen if age else None) for rsu_id in self._order),
        )
        return outcome.placement_request

    def _admit(self, task: Task, rsu_id: str) -> None:
        """Admit a task that reaches its execution unit, or reject it exactly once.

        A scheduled outage blocks admission only. Queued and running work continues.
        """
        node = self._nodes[rsu_id]
        outcome = self.outcomes[task.index]
        node.arrivals += 1
        if self.scenario.unavailable(rsu_id, self._now):
            node.drops += 1
            outcome.drop_reason = "rsu_unavailable"
            self._finish(outcome)
        elif node.busy < node.units:
            outcome.admitted_us = self._now
            self._start(node, task)
        elif len(node.waiting) < node.rsu.waiting_spaces:
            outcome.admitted_us = self._now
            node.waiting.append(task.index)
        else:
            node.drops += 1
            outcome.drop_reason = "queue_full"
            self._finish(outcome)
        node.record(self._now)

    def _start(self, node: _Node, task: Task) -> None:
        outcome = self.outcomes[task.index]
        node.busy += 1
        outcome.started_us = self._now
        outcome.finished_us = self._now + ceil_div(task.cycles, node.rsu.unit_speed_mcycles_s)
        self._push(outcome.finished_us, _COMPLETE, task.index, node.rsu.rsu_id)

    def _complete(self, index: int, rsu_id: str) -> None:
        node = self._nodes[rsu_id]
        outcome = self.outcomes[index]
        node.busy -= 1
        link = self.scenario.link
        hops = link.return_ms + (link.backhaul_ms if outcome.ingress != rsu_id else 0)
        outcome.completion_us = self._now + hops * 1000
        self._finish(outcome)
        self._fill(node)

    def _fill(self, node: _Node) -> None:
        while node.waiting and node.busy < node.units:
            self._start(node, self.tasks[node.waiting.popleft()])
        node.record(self._now)

    def _account_units(self, time_us: int) -> None:
        time_us = min(time_us, self._horizon)
        if time_us > self._unit_clock:
            active = sum(node.units for node in self._nodes.values())
            self._unit_us += active * (time_us - self._unit_clock)
            self._unit_clock = time_us

    def _apply_scale(self, rsu_id: str, units: int) -> None:
        self._account_units(self._now)
        node = self._nodes[rsu_id]
        node.units = units
        self._fill(node)

    def _tick(self) -> None:
        for rsu_id in self._order:
            node = self._nodes[rsu_id]
            self._infra.append(
                InfraSample(
                    self._now,
                    rsu_id,
                    len(node.waiting),
                    node.busy,
                    node.units,
                    node.arrivals,
                    node.drops,
                )
            )
            node.arrivals = node.drops = 0
        if self._scaling is None or self._now >= self._horizon:
            return
        wanted = self._scaling.units(self._now, self.state())
        if not wanted:
            return
        delay = self.scenario.scaling_delay_s * MICROSECONDS
        for rsu_id in self._order:
            units = wanted.get(rsu_id)
            if units is None:
                continue
            if type(units) is not int or not 1 <= units <= self._nodes[rsu_id].rsu.max_units:
                raise ValueError(f"scaling asked for an invalid unit count at {rsu_id}: {units!r}")
            self._push(self._now + delay, _SCALE, units, rsu_id)


def percentile(values: Sequence[float], fraction: float) -> float:
    """Linear-interpolation percentile of a non-empty sequence."""

    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarise(outcomes: Sequence[TaskOutcome], unit_seconds: float) -> dict[str, float | None]:
    """Return the headline measures of one run.

    Dropped tasks count as late. Latency covers completed tasks only, and
    ``unit_seconds`` counts active compute units over the scenario duration.
    """

    total = len(outcomes)
    if total == 0:
        raise ValueError("the run produced no tasks; use a longer duration or a higher rate")
    latencies = [item.latency_us / 1000 for item in outcomes if item.latency_us is not None]
    v2i = sum(item.decision == "v2i" for item in outcomes)
    offloaded = v2i + sum(item.decision == "v2v" for item in outcomes)
    forwarded = sum(item.target is not None and item.target != item.ingress for item in outcomes)
    return {
        "tasks": float(total),
        "on_time_rate": sum(item.on_time for item in outcomes) / total,
        "drop_rate": sum(item.drop_reason is not None for item in outcomes) / total,
        "offload_share": offloaded / total,
        "forward_share": forwarded / v2i if v2i else 0.0,
        "mean_latency_ms": math.fsum(latencies) / len(latencies) if latencies else None,
        "p95_latency_ms": percentile(latencies, 0.95) if latencies else None,
        "unit_seconds": unit_seconds,
    }


def simulate(
    scenario: Scenario,
    *,
    seed: int,
    vehicle_policy: VehiclePolicy,
    placement: Placement,
    scaling: Scaling | None = None,
    link_model: LinkModel | None = None,
) -> RunResult:
    """Run one scenario with one seed and one set of policies."""

    simulation = Simulation(
        scenario, seed=seed, vehicle_policy=vehicle_policy, scaling=scaling, link_model=link_model
    )
    placement.reset(scenario, seed)
    while (request := simulation.advance()) is not None:
        simulation.place(placement.place(request))
    return simulation.result(
        {
            "vehicle": vehicle_policy.name,
            "placement": placement.name,
            "scaling": scaling.name if scaling is not None else "fixed",
        }
    )
