"""Deterministic task drill-down behind completion measurements.

Outcomes come only from :func:`traffictwin.task_timeline.task_outcome`, the same
population as the completed-task deadline metric. A dropped or otherwise
incomplete task is never reported as late, and missing latency stays explicit.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from traffictwin.domain.enums import Decision
from traffictwin.evidence.availability import EvidenceStatus
from traffictwin.task_timeline import TaskOutcome, TaskTimeline, task_outcome
from traffictwin.ui.replay_timeline import ReplayTimeline
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.state import ReplayClockState

OUTCOME_ORDER: tuple[TaskOutcome, ...] = (
    TaskOutcome.INCOMPLETE,
    TaskOutcome.LATE,
    TaskOutcome.ON_TIME,
    TaskOutcome.UNTIMED,
)
LIST_LIMIT = 500


@dataclass(frozen=True)
class DrilldownTask:
    """One source task row. ``index`` is its position in :class:`TaskTimeline`."""

    index: int
    task_id: str
    vehicle_id: str
    task_class: str
    decision: str
    rsu_target: str | None
    arrival_s: float
    completion_s: float | None
    latency_ms: float | None
    deadline_ms: float
    outcome: TaskOutcome
    drop_reason: str | None
    source_row: int


@dataclass(frozen=True)
class TaskDrilldown:
    """Task rows of one accepted run, or the reason they cannot be inspected."""

    run_id: str | None
    source_path: Path
    fingerprint: str | None
    tasks: tuple[DrilldownTask, ...]
    unavailable: str | None = None
    trustworthy: bool = False
    caveat: str | None = None

    @property
    def counts(self) -> dict[TaskOutcome, int]:
        found = Counter(task.outcome for task in self.tasks)
        return {outcome: found.get(outcome, 0) for outcome in OUTCOME_ORDER}

    @property
    def completed(self) -> int:
        return sum(1 for task in self.tasks if task.outcome is not TaskOutcome.INCOMPLETE)

    @property
    def incomplete(self) -> int:
        return len(self.tasks) - self.completed

    @property
    def rsu_targets(self) -> tuple[str, ...]:
        return tuple(sorted({t.rsu_target for t in self.tasks if t.rsu_target is not None}))

    @property
    def task_classes(self) -> tuple[str, ...]:
        return tuple(sorted({task.task_class for task in self.tasks}))

    @property
    def arrival_bounds(self) -> tuple[float, float] | None:
        if not self.tasks:
            return None
        return self.tasks[0].arrival_s, self.tasks[-1].arrival_s


@dataclass(frozen=True)
class TaskQuery:
    """Filters applied together. ``None`` or empty means no restriction."""

    outcomes: frozenset[TaskOutcome] = frozenset()
    text: str = ""
    rsu_target: str | None = None
    task_class: str | None = None
    arrival_range: tuple[float, float] | None = None


@dataclass(frozen=True)
class ReplayHandoff:
    """Exact replay state for one task. Applied by Replay's own fingerprint guard."""

    bundle_path: str
    fingerprint: str
    index: int
    arrival_s: float
    follow_vehicle: bool
    clock: ReplayClockState
    needs_all_events: bool


def build_task_drilldown(analysis: BundleAnalysis) -> TaskDrilldown:
    """Index task rows once, in Replay's task order, without changing any value."""

    validation = analysis.validation
    manifest = validation.manifest
    run_id = manifest.run.run_id if manifest else None
    if not analysis.analysis_ready:
        return TaskDrilldown(
            run_id,
            analysis.source_path,
            None,
            (),
            unavailable="This run was not accepted, so its tasks cannot be inspected.",
        )
    status = validation.evidence.tasks
    rows = sorted(
        validation.canonical.tasks, key=lambda t: (t.arrival_time_s, t.task_id, t.source_row)
    )
    if not rows:
        return TaskDrilldown(
            run_id,
            analysis.source_path,
            validation.fingerprint,
            (),
            unavailable="This run has no task records.",
        )
    tasks = tuple(
        DrilldownTask(
            index=i,
            task_id=t.task_id,
            vehicle_id=t.vehicle_id,
            task_class=t.task_class.value,
            decision=t.decision.value,
            rsu_target=t.target_id if t.decision is Decision.V2I else None,
            arrival_s=t.arrival_time_s,
            completion_s=t.completion_time_s,
            latency_ms=t.latency_ms,
            deadline_ms=t.deadline_ms,
            outcome=task_outcome(t),
            drop_reason=t.drop_reason,
            source_row=t.source_row,
        )
        for i, t in enumerate(rows)
    )
    trustworthy = status is EvidenceStatus.AVAILABLE
    caveat = (
        None
        if trustworthy
        else f"Task evidence is {status.value}. Counts describe the records present only."
    )
    return TaskDrilldown(
        run_id,
        analysis.source_path,
        validation.fingerprint,
        tasks,
        trustworthy=trustworthy,
        caveat=caveat,
    )


def filter_tasks(drilldown: TaskDrilldown, query: TaskQuery) -> tuple[DrilldownTask, ...]:
    """Return tasks matching every filter, in arrival order."""

    text = query.text.strip().casefold()
    low, high = query.arrival_range or (float("-inf"), float("inf"))
    return tuple(
        task
        for task in drilldown.tasks
        if (not query.outcomes or task.outcome in query.outcomes)
        and (not text or text in task.task_id.casefold() or text in task.vehicle_id.casefold())
        and (query.rsu_target is None or task.rsu_target == query.rsu_target)
        and (query.task_class is None or task.task_class == query.task_class)
        and low <= task.arrival_s <= high
    )


def analysis_summary(analysis: BundleAnalysis) -> str:
    """Label the closed panel without sorting or allocating a second copy of the run."""
    if not analysis.analysis_ready:
        return "Inspect tasks"
    rows = analysis.validation.canonical.tasks
    trustworthy = analysis.validation.evidence.tasks is EvidenceStatus.AVAILABLE
    return _counts_label(len(rows), sum(task.completed for task in rows), trustworthy)


def summary_label(drilldown: TaskDrilldown) -> str:
    """Format the same summary for an already indexed run."""
    return _counts_label(len(drilldown.tasks), drilldown.completed, drilldown.trustworthy)


def _counts_label(total: int, completed: int, trustworthy: bool) -> str:
    if not total:
        return "Inspect tasks"
    if not trustworthy:
        return f"Inspect {total:,} recorded tasks"
    incomplete = total - completed
    if incomplete:
        noun = "task" if incomplete == 1 else "tasks"
        return f"Inspect {incomplete:,} incomplete {noun} · {completed:,} of {total:,} completed"
    return f"Inspect {total:,} tasks · all completed"


def task_label(task: DrilldownTask) -> str:
    return (
        f"{task.arrival_s:.12g} s · {task.vehicle_id} · {task.task_id} · {task.outcome.value}"
        + (f" · dropped: {task.drop_reason}" if task.drop_reason else "")
    )


def task_rows(tasks: tuple[DrilldownTask, ...]) -> list[dict[str, object]]:
    """Readable table rows with units in column names and no invented values."""

    return [
        {
            "Arrival (s)": t.arrival_s,
            "Task": t.task_id,
            "Vehicle": t.vehicle_id,
            "Class": t.task_class,
            "Decision": t.decision.upper(),
            "RSU target": t.rsu_target,
            "Outcome": t.outcome.value,
            "Latency (ms)": t.latency_ms,
            "Deadline (ms)": t.deadline_ms,
            "Drop reason": t.drop_reason,
        }
        for t in tasks[:LIST_LIMIT]
    ]


def locate(timeline: TaskTimeline, task: DrilldownTask) -> int | None:
    """Confirm the identity of a selection in Replay's own index."""

    if 0 <= task.index < len(timeline.tasks):
        record = timeline.tasks[task.index]
        if record.source_row == task.source_row and record.task_id == task.task_id:
            return task.index
    return None


def plan_replay_handoff(
    analysis: BundleAnalysis,
    timeline: TaskTimeline,
    task: DrilldownTask,
    *,
    playback_speed: float = 1.0,
) -> ReplayHandoff | None:
    """Pause at the exact arrival on a recorded axis that contains it, or refuse."""

    fingerprint = analysis.validation.fingerprint
    index = locate(timeline, task)
    if index is None or fingerprint is None or timeline.fingerprint != fingerprint:
        return None
    tables = analysis.validation.canonical
    events = ReplayTimeline.from_tables(tables, positions_only=False).timestamps
    if not events or not events[0] <= task.arrival_s <= events[-1]:
        return None
    positions = ReplayTimeline.from_tables(tables, positions_only=True).timestamps
    # Replay shows the vehicle-sample axis by default only when it differs from all events.
    vehicle_axis = len(positions) > 1 and positions != events
    needs_all = vehicle_axis and not positions[0] <= task.arrival_s <= positions[-1]
    clock = ReplayClockState(
        min_timestamp_s=events[0],
        max_timestamp_s=events[-1],
        current_timestamp_s=task.arrival_s,
        playback_speed=playback_speed,
        playing=False,
    )
    return ReplayHandoff(
        bundle_path=str(analysis.source_path),
        fingerprint=fingerprint,
        index=index,
        arrival_s=task.arrival_s,
        follow_vehicle=timeline.has_vehicle(task.vehicle_id),
        clock=clock,
        needs_all_events=needs_all,
    )
