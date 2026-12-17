"""A small queue model for synthetic requests from a run or a user-defined burst.

Requests are explicit inputs. The model never reads observed
outcomes, queue samples or coordinates to invent service times. All plans use
the same arrivals and per-task work draws. No workspace or network I/O.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from traffictwin.domain.enums import Decision
from traffictwin.integration.sumo_recording import Recording
from traffictwin.task_timeline import TaskTimeline

MODEL = "traffictwin.synthetic.queue.v1"
CASES = (0, 1, 2, 3, 4)
LIMITATIONS = (
    "Replay the same requests with different processors and offloading rules. "
    "Costs use illustrative credits. The model holds traffic fixed and excludes radio "
    "contention, forwarding and background work. The five cases test sensitivity only."
)


class QueueSettings(BaseModel):
    """Rates and planning constraints. A block adds one server's worth of speed."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    pace: int = Field(default=100, ge=1, le=1000)
    server_mcycles_s: int = Field(default=12, ge=1, le=10000)
    vehicle_mcycles_s: int = Field(default=10, ge=1, le=10000)
    uplink_mbps: int = Field(default=20, ge=1, le=10000)
    return_ms: int = Field(default=10, ge=0, le=10000)
    waiting_spaces: int = Field(default=2, ge=0, le=1000)
    block_cost: int = Field(default=5, ge=1, le=10000)
    local_cost: int = Field(default=2, ge=0, le=10000)
    budget: int = Field(default=10, ge=0, le=1000000)
    target_percent: int = Field(default=90, ge=1, le=100)


class BurstSettings(BaseModel):
    """One explicitly hypothetical request per vehicle in a single frame."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    cycles: int = Field(default=1_000_000, ge=1, le=1_000_000_000)
    size_bytes: int = Field(default=100_000, ge=1, le=1_000_000_000)
    deadline_ms: int = Field(default=200, ge=1, le=60_000)


@dataclass(frozen=True)
class BurstSource:
    network_sha256: str
    positions_sha256: str
    frame_number: int
    time_s: float


@dataclass(frozen=True)
class Offer:
    task: str
    vehicle: str
    target: str
    arrival_s: float
    deadline_ms: float
    cycles: int
    size_bytes: int


@dataclass(frozen=True)
class Plan:
    """Change one unit or all units by the same amount, optionally enabling local work."""

    blocks: int = 0
    target: str | None = None
    allow_local: bool = False

    @property
    def title(self) -> str:
        parts: list[str] = []
        if self.blocks:
            where = f"at {self.target}" if self.target is not None else "at every RSU"
            parts.append(f"{'Double' if self.blocks == 1 else 'Triple'} speed {where}")
        if self.allow_local:
            parts.append("Local when feasible")
        return " + ".join(parts) or "Reference"


@dataclass(frozen=True)
class Execution:
    """Integer microseconds from model start. Missing stages remain explicit."""

    task: str
    path: Literal["vehicle", "rsu"]
    offered_us: int
    due_us: int
    uploaded_us: int | None
    waiting_ahead: int | None
    admitted: bool | None
    started_us: int | None
    computed_us: int | None
    available_us: int | None
    on_time: bool

    @property
    def status(self) -> str:
        if self.admitted is False:
            return "Rejected"
        return "On time" if self.on_time else "Late"

    @property
    def elapsed_us(self) -> int:
        end = self.available_us if self.available_us is not None else self.uploaded_us
        assert end is not None
        return end - self.offered_us

    def stages(self) -> tuple[int | None, ...]:
        """Elapsed microseconds per stage. Vehicle computation uses no radio."""

        uploaded = self.uploaded_us if self.uploaded_us is not None else self.offered_us
        up = uploaded - self.offered_us
        if self.started_us is None or self.computed_us is None or self.available_us is None:
            return up, None, None, None
        return (
            up,
            self.started_us - uploaded,
            self.computed_us - self.started_us,
            self.available_us - self.computed_us,
        )


def explain_change(reference: Execution, trial: Execution) -> str:
    """Describe the largest contribution in the direction of the net modeled change."""

    if reference.task != trial.task or reference.offered_us != trial.offered_us:
        raise ValueError("Compare the same offer in both schedules.")
    if reference.available_us is None or trial.available_us is None:
        return (
            "A full queue rejected this upload in at least one schedule. No total can be compared."
        )
    difference = reference.elapsed_us - trial.elapsed_us
    if not difference:
        return "The modeled end-to-end time is the same in both schedules."
    values = [(a or 0) - (b or 0) for a, b in zip(reference.stages(), trial.stages(), strict=True)]
    index = (max if difference > 0 else min)(range(4), key=values.__getitem__)
    phase = ("Upload time", "Queue wait", "Compute time", "Return time")[index]
    direction, action = ("faster", "falls") if difference > 0 else ("slower", "rises")
    return (
        f"The alternative is {abs(difference) / 1000:,.3f} ms {direction}. "
        f"{phase} {action} by {abs(values[index]) / 1000:,.3f} ms."
    )


@dataclass(frozen=True)
class PlanResult:
    plan: Plan
    cost: int
    successes: tuple[int, ...]
    offers: int
    on_budget: bool
    reaches_target: bool
    gained: int
    lost: int
    rejected: int

    @property
    def feasible(self) -> bool:
        return self.on_budget and self.reaches_target


@dataclass(frozen=True)
class MatchedCase:
    reference: tuple[Execution, ...]
    alternative: tuple[Execution, ...]
    gained: tuple[int, ...]
    lost: tuple[int, ...]
    rejected: int

    def change(self, index: int) -> str:
        a, b = self.reference[index], self.alternative[index]
        if a.on_time != b.on_time:
            return "Gained" if b.on_time else "Lost"
        return "Still on time" if a.on_time else "Still unsuccessful"


def _match(a: tuple[Execution, ...], b: tuple[Execution, ...], start: int) -> MatchedCase:
    scored = range(start, len(a))
    return MatchedCase(
        a,
        b,
        tuple(i for i in scored if not a[i].on_time and b[i].on_time),
        tuple(i for i in scored if a[i].on_time and not b[i].on_time),
        sum(b[i].admitted is False for i in scored),
    )


@dataclass(frozen=True)
class Comparison:
    run_id: str
    fingerprint: str
    settings: QueueSettings
    workload: tuple[Offer, ...]
    start: int
    excluded: int
    plans: tuple[PlanResult, ...]
    burst: BurstSource | None = None

    @property
    def lowest_cost(self) -> int | None:
        return min((p.cost for p in self.plans if p.feasible), default=None)

    def work_cycles(self, index: int, case: int) -> int:
        if not 0 <= index < len(self.workload) or case not in CASES:
            raise ValueError("Unknown task or sensitivity case")
        return _load(self.workload[index], case)

    def replay(self, which: int, case: int = 0) -> tuple[Execution, ...]:
        if not 0 <= which < len(self.plans) or case not in CASES:
            raise ValueError("Unknown plan or sensitivity case")
        return run_queue(self.workload, self.start, self.settings, self.plans[which].plan, case)

    def match(self, which: int, case: int = 0) -> MatchedCase:
        return _match(self.replay(0, case), self.replay(which, case), self.start)

    def export(self, which: int, case: int = 0, *, focus: int | None = None) -> str:
        """Portable comparison receipt including the workload, plans and selected schedules."""

        if focus is not None and not self.start <= focus < len(self.workload):
            raise ValueError("The selected task must belong to the scored interval.")
        matched = self.match(which, case)
        data = {
            "model": MODEL,
            "scope": LIMITATIONS,
            "source_kind": "hypothetical_frame_burst" if self.burst else "synthetic_v2i",
            "source_run": self.run_id if self.burst is None else None,
            "frame": asdict(self.burst) if self.burst else None,
            "assumptions": (
                "One hypothetical request per observed vehicle to one hypothetical RSU. "
                "Ties use ascending vehicle ID. No measured tasks or coverage model."
                if self.burst
                else "Synthetic tasks with declared RSU targets. Only arrival gaps are scaled."
            ),
            "source_fingerprint": self.fingerprint,
            "settings": self.settings.model_dump(),
            "workload": [asdict(offer) for offer in self.workload],
            "excluded_non_v2i": self.excluded,
            "score_from_task": self.workload[self.start].task,
            "cases": CASES,
            "selected_work_cycles": [_load(o, case) for o in self.workload],
            "time_basis": "Integer microseconds from the first modeled offer.",
            "lowest_qualifying_credits": self.lowest_cost,
            "scored_offers": len(self.workload) - self.start,
            "plans": [asdict(plan) for plan in self.plans],
            "selected_index": which,
            "selected_case": case,
            "focus_task": self.workload[focus].task if focus is not None else None,
            "focus_explanation": (
                explain_change(matched.reference[focus], matched.alternative[focus])
                if focus is not None
                else None
            ),
            "reference_schedule": [asdict(event) for event in matched.reference],
            "selected_schedule": [asdict(event) for event in matched.alternative],
            "gained": [self.workload[i].task for i in matched.gained],
            "lost": [self.workload[i].task for i in matched.lost],
            "rejected": matched.rejected,
        }
        return json.dumps(data, sort_keys=True, indent=2, allow_nan=False)


def _amount(quantity: float | None, unit: str) -> int:
    if (
        quantity is None
        or not math.isfinite(quantity)
        or quantity <= 0
        or quantity > 2**53 - 1
        or int(quantity) != quantity
    ):
        raise ValueError(f"Every V2I task needs a positive whole number of {unit}.")
    return int(quantity)


def offers_for(timeline: TaskTimeline) -> tuple[Offer, ...]:
    """Use only declared synthetic infrastructure offers with exact destination IDs."""

    if not timeline.synthetic or not timeline.fingerprint:
        raise ValueError("Use a validated synthetic run with a bundle fingerprint.")
    offers: list[Offer] = []
    seen: set[str] = set()
    for index, task in enumerate(timeline.tasks):
        if task.decision is not Decision.V2I:
            continue
        target = timeline.trace(index).rsu_id
        if not target:
            raise ValueError("All infrastructure tasks need an exact execution target.")
        if not task.task_id or not task.vehicle_id or task.task_id in seen:
            raise ValueError("Unique task IDs and vehicle identifiers are required.")
        if not (0 <= task.arrival_time_s <= 1e9 and 0.001 <= task.deadline_ms <= 1e9):
            raise ValueError("Check the arrival times and deadline units for this workload.")
        seen.add(task.task_id)
        offers.append(
            Offer(
                task.task_id,
                task.vehicle_id,
                target,
                task.arrival_time_s,
                task.deadline_ms,
                _amount(task.workload_cycles, "work cycles"),
                _amount(task.data_size_bytes, "upload bytes"),
            )
        )
        if len(offers) > 2000:
            raise ValueError("Choose a smaller run for interactive replay (up to 2,000 V2I tasks).")
    if not offers:
        raise ValueError("This run has no vehicle-to-infrastructure tasks.")
    if len({o.target for o in offers}) > 12:
        raise ValueError("Choose a smaller network for this comparison (up to 12 active RSUs).")
    return tuple(offers)


def _ceil(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _load(o: Offer, case: int) -> int:
    """A stable integer perturbation per task, independent of plan and event order."""

    if case == 0:
        return o.cycles
    digest = hashlib.sha256(f"{case}:{o.task}".encode()).digest()
    percent = 80 + int.from_bytes(digest[:4], "big") % 41
    return _ceil(o.cycles * percent, 100)


def run_queue(
    offers: tuple[Offer, ...],
    start: int,
    cfg: QueueSettings,
    plan: Plan,
    case: int,
    *,
    boosts: Mapping[str, int] | None = None,
) -> tuple[Execution, ...]:
    """Evaluate one FIFO plan in input order with integer microsecond clocks.

    Offers before start warm the queues. Case zero uses nominal service demands.
    The returned sequence includes the warm-up offers so individual outcomes
    can be compared with the scheduling simulator.
    """
    outcomes: dict[str, Execution] = {}
    vehicle_free: dict[str, int] = defaultdict(int)
    expected_free: dict[str, int] = defaultdict(int)
    uploads: list[tuple[int, int, int, int, int]] = []
    for i, o in enumerate(offers):
        # The source clock is compressed only for arrival spacing. Work and
        # deadline budgets keep their original units.
        offset = Decimal(str(o.arrival_s)) - Decimal(str(offers[0].arrival_s))
        at = round(offset * 1_000_000 / cfg.pace)
        due = at + round(Decimal(str(o.deadline_ms)) * 1000)
        work = _load(o, case)
        # Reserve against nominal durations only. A pending job's eventual
        # completion time is unavailable to the actor when deciding on a path.
        estimate = max(at, expected_free[o.vehicle]) + _ceil(o.cycles, cfg.vehicle_mcycles_s)
        if i >= start and plan.allow_local and estimate <= due:
            expected_free[o.vehicle] = estimate
            begin = max(at, vehicle_free[o.vehicle])
            finish = begin + _ceil(work, cfg.vehicle_mcycles_s)
            vehicle_free[o.vehicle] = finish
            outcomes[o.task] = Execution(
                o.task, "vehicle", at, due, None, None, None, begin, finish, finish, finish <= due
            )
        else:
            uploaded = at + _ceil(o.size_bytes * 8, cfg.uplink_mbps)
            uploads.append((uploaded, i, at, due, work))

    # Non-preemptive FIFO, ordered by end of upload (then original offer order).
    # Each deque contains service end times, including the job now in service.
    servers: dict[str, deque[int]] = defaultdict(deque)
    for uploaded, i, at, due, work in sorted(uploads):
        o = offers[i]
        queue = servers[o.target]
        while queue and queue[0] <= uploaded:
            queue.popleft()
        waiting = max(0, len(queue) - 1)
        if len(queue) >= cfg.waiting_spaces + 1:
            outcomes[o.task] = Execution(
                o.task, "rsu", at, due, uploaded, waiting, False, None, None, None, False
            )
            continue
        if boosts is not None:
            extra = boosts.get(o.target, 0) if i >= start else 0
            if type(extra) is not int or not 0 <= extra <= 2:
                raise ValueError("Per-RSU upgrades must be whole numbers from 0 to 2.")
            speed = cfg.server_mcycles_s * (1 + extra)
        else:
            boosted = i >= start and (plan.target is None or plan.target == o.target)
            speed = cfg.server_mcycles_s * (1 + plan.blocks if boosted else 1)
        begin = queue[-1] if queue else uploaded
        finish = begin + _ceil(work, speed)
        queue.append(finish)
        returned = finish + cfg.return_ms * 1000
        outcomes[o.task] = Execution(
            o.task,
            "rsu",
            at,
            due,
            uploaded,
            waiting,
            True,
            begin,
            finish,
            returned,
            returned <= due,
        )
    return tuple(outcomes[o.task] for o in offers)


def _plans(targets: list[str]) -> list[Plan]:
    choices: list[str | None] = [None]
    if len(targets) > 1:
        choices.extend(targets)
    return [
        Plan(blocks, target, local)
        for blocks in (0, 1, 2)
        for target in (choices if blocks else [None])
        for local in (False, True)
    ]


def compare_plans(
    history: TaskTimeline,
    cfg: QueueSettings,
    *,
    from_task: str | None = None,
) -> Comparison:
    """Run a finite menu of plans against identical offers, retaining every rejection."""

    workload = offers_for(history)
    start = 0
    if from_task is not None:
        anchor = next((o for o in workload if o.task == from_task), None)
        if anchor is None:
            raise ValueError("Choose an infrastructure task from this run.")
        start = next(i for i, o in enumerate(workload) if o.arrival_s == anchor.arrival_s)
    return _compare(
        workload,
        cfg,
        start,
        history.run_id,
        history.fingerprint or "",
        len(history.tasks) - len(workload),
    )


def compare_burst(
    recording: Recording, frame_index: int, request: BurstSettings, cfg: QueueSettings
) -> Comparison:
    """Hold all motion fixed. The FCD supplies only vehicle IDs and the frame time."""

    if cfg.pace != 1:
        raise ValueError("A simultaneous burst has no arrival gaps to compress.")
    if not 0 <= frame_index < len(recording.frames):
        raise ValueError("Choose a recorded frame.")
    frame = recording.frames[frame_index]
    if not frame.vehicles:
        raise ValueError("Choose a frame containing vehicles.")
    workload = tuple(
        Offer(
            f"burst-{v.name}",
            v.name,
            "hypothetical-rsu",
            frame.time_s,
            request.deadline_ms,
            request.cycles,
            request.size_bytes,
        )
        for v in frame.vehicles
    )
    burst = BurstSource(
        recording.network_sha256, recording.positions_sha256, frame_index + 1, frame.time_s
    )
    return _compare(workload, cfg, 0, "", recording.fingerprint, 0, burst)


def _compare(
    workload: tuple[Offer, ...],
    cfg: QueueSettings,
    start: int,
    run_id: str,
    fingerprint: str,
    excluded: int,
    burst: BurstSource | None = None,
) -> Comparison:
    targets = sorted({o.target for o in workload})
    reference = run_queue(workload, start, cfg, Plan(), 0)[start:]
    n = len(reference)
    results = []
    for plan in _plans(targets):
        nominal = run_queue(workload, start, cfg, plan, 0)[start:]
        successes = (
            sum(e.on_time for e in nominal),
            *(
                sum(e.on_time for e in run_queue(workload, start, cfg, plan, case)[start:])
                for case in CASES[1:]
            ),
        )
        cost = plan.blocks * cfg.block_cost * (len(targets) if plan.target is None else 1)
        cost += cfg.local_cost if plan.allow_local else 0
        paired = _match(reference, nominal, 0)
        results.append(
            PlanResult(
                plan,
                cost,
                successes,
                n,
                cost <= cfg.budget,
                min(successes) * 100 >= cfg.target_percent * n,
                len(paired.gained),
                len(paired.lost),
                paired.rejected,
            )
        )
    return Comparison(
        run_id,
        fingerprint,
        cfg,
        workload,
        start,
        excluded,
        tuple(results),
        burst,
    )


# Kept for existing notebooks importing the earlier private name.
_run = run_queue
