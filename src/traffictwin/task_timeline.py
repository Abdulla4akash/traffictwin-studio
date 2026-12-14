"""Align task arrivals with same-run observations without estimating a missing stage."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, TypeVar

from traffictwin.canonical.records import InfrastructureRecord, TaskRecord, VehicleStateRecord
from traffictwin.domain.enums import Decision
from traffictwin.evidence.availability import EvidenceStatus
from traffictwin.ingestion.bundle import BundleValidationResult
from traffictwin.metrics.spatial import eligible_v2i_target


class TaskOutcome(StrEnum):
    ON_TIME = "On time"
    LATE = "Late"
    INCOMPLETE = "Incomplete"
    UNTIMED = "Completed · latency unavailable"


def task_outcome(task: TaskRecord) -> TaskOutcome:
    """Use the completed-task deadline metric's population, including exact equality."""

    if not task.completed:
        return TaskOutcome.INCOMPLETE
    if task.latency_ms is None:
        return TaskOutcome.UNTIMED
    return TaskOutcome.LATE if task.latency_ms > task.deadline_ms else TaskOutcome.ON_TIME


@dataclass(frozen=True)
class VehicleSample:
    time_s: float
    row: int
    x: float | None
    y: float | None
    speed_mps: float | None
    lane: str | None


@dataclass(frozen=True)
class QueueSample:
    time_s: float
    row: int
    waiting: float | None
    utilisation: float | None


Sample = TypeVar("Sample", VehicleSample, QueueSample)


@dataclass(frozen=True)
class Neighbours(Generic[Sample]):
    """Times are explicit, including a timestamp withheld due to duplicate rows."""

    before: tuple[Sample, ...]
    after: tuple[Sample, ...]


@dataclass(frozen=True)
class _Series(Generic[Sample]):
    times: tuple[float, ...]
    rows: tuple[tuple[Sample, ...], ...]

    @classmethod
    def of(cls, samples: Iterable[Sample]) -> _Series[Sample]:
        groups: dict[float, list[Sample]] = defaultdict(list)
        for sample in samples:
            groups[sample.time_s].append(sample)
        times = tuple(sorted(groups))
        return cls(times, tuple(tuple(groups[t]) for t in times))

    def around(self, at: float) -> Neighbours[Sample]:
        i = bisect_right(self.times, at)
        return Neighbours(self.rows[i - 1] if i else (), self.rows[i] if i < len(self.rows) else ())


@dataclass(frozen=True)
class TaskTrace:
    """A full-record inspection. The deadline is calculated, never a measured return."""

    task_id: str
    row: int
    vehicle_id: str
    task_class: str
    decision: str
    arrival_s: float
    deadline_ms: float
    due_s: float
    completion_s: float | None
    latency_ms: float | None
    outcome: TaskOutcome
    drop_reason: str | None
    rsu_id: str | None
    queue_note: str | None
    vehicle: Neighbours[VehicleSample]
    queue: Neighbours[QueueSample]


def _queue_note(bundle: BundleValidationResult) -> str | None:
    """An undeclared or partial target mapping cannot support an execution-RSU join."""

    if not bundle.manifest or bundle.manifest.task_rsu_target_contract is None:
        return "The source does not declare which roadside unit executes a task."
    if (
        bundle.evidence.tasks is not EvidenceStatus.AVAILABLE
        or bundle.evidence.infrastructure is not EvidenceStatus.AVAILABLE
    ):
        return "Complete task and roadside records are required to match queues."
    tables = bundle.canonical
    ids = {row.rsu_id for row in tables.infrastructure}
    if any(
        not eligible_v2i_target(task, ids) for task in tables.tasks if task.decision is Decision.V2I
    ):
        return "At least one infrastructure task has a missing or unmatched target."
    return None


def _position(row: VehicleStateRecord) -> VehicleSample:
    return VehicleSample(row.timestamp_s, row.source_row, row.x, row.y, row.speed_mps, row.lane)


def _queue(row: InfrastructureRecord) -> QueueSample:
    return QueueSample(row.timestamp_s, row.source_row, row.queue_length, row.utilisation_fraction)


class TaskTimeline:
    """Index once per selected bundle. Lookups never search another vehicle or queue."""

    def __init__(self, bundle: BundleValidationResult) -> None:
        if not bundle.report.may_import or not bundle.manifest:
            raise ValueError("Task replay requires an accepted run.")
        self.run_id = bundle.manifest.run.run_id
        self.fingerprint = bundle.fingerprint
        self.synthetic = bundle.manifest.environment.name == "synthetic"
        self.tasks = tuple(
            sorted(
                bundle.canonical.tasks, key=lambda t: (t.arrival_time_s, t.task_id, t.source_row)
            )
        )
        self.arrivals = tuple(t.arrival_time_s for t in self.tasks)
        self._queue_note = _queue_note(bundle)
        vehicles: dict[str, list[VehicleSample]] = defaultdict(list)
        queues: dict[str, list[QueueSample]] = defaultdict(list)
        for row in bundle.canonical.vehicles:
            vehicles[row.vehicle_id].append(_position(row))
        if self._queue_note is None:
            for sample in bundle.canonical.infrastructure:
                queues[sample.rsu_id].append(_queue(sample))
        self._vehicles = {k: _Series[VehicleSample].of(v) for k, v in vehicles.items()}
        self._queues = {k: _Series[QueueSample].of(v) for k, v in queues.items()}

    def has_vehicle(self, vehicle_id: str) -> bool:
        return vehicle_id in self._vehicles

    def matching(
        self,
        *,
        vehicle_id: str | None = None,
        task_class: str | None = None,
        outcome: TaskOutcome | None = None,
    ) -> tuple[int, ...]:
        return tuple(
            i
            for i, t in enumerate(self.tasks)
            if (vehicle_id is None or t.vehicle_id == vehicle_id)
            and (task_class is None or t.task_class.value == task_class)
            and (outcome is None or task_outcome(t) == outcome)
        )

    def last_arrival(self, matching: tuple[int, ...], cursor_s: float) -> int | None:
        """Find the most recent matching arrival, never looking beyond the clock."""

        end = bisect_right(matching, cursor_s, key=self.arrivals.__getitem__)
        return matching[end - 1] if end else None

    def trace(self, index: int) -> TaskTrace:
        if not 0 <= index < len(self.tasks):
            raise IndexError("Unknown task in this run")
        t = self.tasks[index]
        at = t.arrival_time_s
        vehicle = self._vehicles.get(t.vehicle_id)
        reason = self._queue_note
        if t.decision is not Decision.V2I:
            reason = (
                "Local processing uses no roadside queue."
                if t.decision is Decision.LOCAL
                else "Only infrastructure tasks with an exact target can be linked to a queue."
            )
        target = t.target_id if reason is None else None
        queue = self._queues.get(target) if target else None
        return TaskTrace(
            task_id=t.task_id,
            row=t.source_row,
            vehicle_id=t.vehicle_id,
            task_class=t.task_class.value,
            decision=t.decision.value,
            arrival_s=at,
            deadline_ms=t.deadline_ms,
            due_s=at + t.deadline_ms / 1000,
            completion_s=t.completion_time_s,
            latency_ms=t.latency_ms,
            outcome=task_outcome(t),
            drop_reason=t.drop_reason,
            rsu_id=target,
            queue_note=reason,
            vehicle=vehicle.around(at) if vehicle else Neighbours[VehicleSample]((), ()),
            queue=queue.around(at) if queue else Neighbours[QueueSample]((), ()),
        )
