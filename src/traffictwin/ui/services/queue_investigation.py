"""Deterministic queue-peak investigation for one accepted run.

The peak is the same quantity as ``infra.queue_length.max`` for one roadside unit:
the largest recorded ``queue_length`` over that unit's rows. Every timestamp that
records the peak is kept, so ties stay visible. Missing values are never zero,
duplicate rows at one timestamp are reported rather than merged, and nothing is
interpolated between recorded samples.

Task context is inferred only through the declared task-to-RSU contract: an
infrastructure task's recorded ``target_id`` names its executing roadside unit.
Arriving near a peak sample does not mean a task was waiting in that sampled
queue, and nothing here assigns a cause to the peak.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from traffictwin.evidence.availability import EvidenceStatus
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.task_drilldown import (
    DrilldownTask,
    TaskDrilldown,
    build_task_drilldown,
)

MAX_WINDOW_S = 3600.0
DEFAULT_BEFORE_S = 30.0
DEFAULT_AFTER_S = 0.0
NEARBY_LIMIT = 10
TASK_LIMIT = 200


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


@dataclass(frozen=True)
class RecordedSample:
    """Every source row recorded for one roadside unit at one timestamp."""

    time_s: float
    rows: tuple[int, ...]
    values: tuple[float | None, ...]

    @property
    def duplicate(self) -> bool:
        return len(self.rows) > 1

    @property
    def recorded(self) -> tuple[float, ...]:
        return tuple(v for v in self.values if v is not None)

    @property
    def conflicting(self) -> bool:
        return len(set(self.recorded)) > 1

    @property
    def queue_length(self) -> float | None:
        """A single recorded value, or ``None`` when missing or conflicting."""

        values = set(self.recorded)
        return next(iter(values)) if len(values) == 1 else None


@dataclass(frozen=True)
class RsuPeak:
    """Recorded queue samples of one roadside unit and their maximum."""

    rsu_id: str
    samples: tuple[RecordedSample, ...]
    maximum: float | None
    peak_times: tuple[float, ...]
    recorded_rows: int
    missing_rows: int

    @property
    def duplicate_times(self) -> int:
        return sum(1 for s in self.samples if s.duplicate)

    def sample_at(self, time_s: float) -> RecordedSample | None:
        i = bisect_left([s.time_s for s in self.samples], time_s)
        if i < len(self.samples) and self.samples[i].time_s == time_s:
            return self.samples[i]
        return None


@dataclass(frozen=True)
class QueueInvestigation:
    """Queue peaks of one run and the task rows that may be placed near them."""

    run_id: str | None
    source_path: Path
    fingerprint: str | None
    rsus: tuple[RsuPeak, ...]
    rsu_ids: frozenset[str]
    unavailable: str | None = None
    drilldown: TaskDrilldown | None = None
    task_note: str | None = None

    def rsu(self, rsu_id: str) -> RsuPeak | None:
        return next((r for r in self.rsus if r.rsu_id == rsu_id), None)

    @property
    def default_rsu(self) -> RsuPeak | None:
        """The unit with the largest recorded peak, first by id on a tie."""

        ranked = [r for r in self.rsus if r.maximum is not None]
        if not ranked:
            return None
        top = max(r.maximum for r in ranked if r.maximum is not None)
        return next(r for r in ranked if r.maximum == top)


@dataclass(frozen=True)
class WindowTask:
    """A task whose arrival falls inside the window. Offset is arrival − sample."""

    task: DrilldownTask
    offset_s: float


@dataclass(frozen=True)
class TaskWindow:
    """Infrastructure tasks recorded as executing at one RSU, near one sample."""

    rsu_id: str
    sample_s: float
    start_s: float
    end_s: float
    tasks: tuple[WindowTask, ...]
    unresolved: int
    other_rsu: int
    note: str | None = None


def _rsu_peak(rsu_id: str, rows: list[tuple[float, int, float | None]]) -> RsuPeak:
    groups: dict[float, list[tuple[int, float | None]]] = defaultdict(list)
    for time_s, row, value in rows:
        groups[time_s].append((row, value))
    samples = tuple(
        RecordedSample(
            time_s=t,
            rows=tuple(r for r, _ in sorted(groups[t], key=lambda x: x[0])),
            values=tuple(v for _, v in sorted(groups[t], key=lambda x: x[0])),
        )
        for t in sorted(groups)
    )
    values = [v for _, _, v in rows if v is not None]
    maximum = max(values) if values else None
    peak_times = (
        tuple(s.time_s for s in samples if maximum in s.recorded) if maximum is not None else ()
    )
    return RsuPeak(
        rsu_id=rsu_id,
        samples=samples,
        maximum=maximum,
        peak_times=peak_times,
        recorded_rows=len(values),
        missing_rows=len(rows) - len(values),
    )


def _task_note(analysis: BundleAnalysis, drilldown: TaskDrilldown) -> str | None:
    manifest = analysis.validation.manifest
    if manifest is None or manifest.task_rsu_target_contract is None:
        return (
            "This source does not declare which roadside unit executes a task, so no "
            "task can be linked to this queue."
        )
    if drilldown.unavailable:
        return drilldown.unavailable
    return None


def build_queue_investigation(analysis: BundleAnalysis) -> QueueInvestigation:
    """Index recorded queue samples per roadside unit without changing any value."""

    validation = analysis.validation
    manifest = validation.manifest
    run_id = manifest.run.run_id if manifest else None

    def unavailable(reason: str) -> QueueInvestigation:
        return QueueInvestigation(
            run_id, analysis.source_path, validation.fingerprint, (), frozenset(), reason
        )

    if not analysis.analysis_ready:
        return unavailable("This run was not accepted, so its queues cannot be inspected.")
    status = validation.evidence.infrastructure
    if status is not EvidenceStatus.AVAILABLE:
        return unavailable(
            f"Roadside queue evidence is {status.value}, so the maximum-queue "
            "measurement is unavailable for this run."
        )
    grouped: dict[str, list[tuple[float, int, float | None]]] = defaultdict(list)
    for record in validation.canonical.infrastructure:
        grouped[record.rsu_id].append(
            (record.timestamp_s, record.source_row, _finite(record.queue_length))
        )
    if not grouped:
        return unavailable("This run has no roadside queue records.")
    rsus = tuple(_rsu_peak(rsu_id, grouped[rsu_id]) for rsu_id in sorted(grouped))
    if all(r.maximum is None for r in rsus):
        return unavailable("No roadside unit has a recorded queue length in this run.")
    drilldown = build_task_drilldown(analysis)
    return QueueInvestigation(
        run_id,
        analysis.source_path,
        validation.fingerprint,
        rsus,
        frozenset(grouped),
        drilldown=drilldown,
        task_note=_task_note(analysis, drilldown),
    )


def validate_window(before_s: float, after_s: float) -> tuple[float, float]:
    """Accept finite, non-negative offsets up to :data:`MAX_WINDOW_S` each."""

    for name, value in (("before", before_s), ("after", after_s)):
        if not isinstance(value, int | float) or isinstance(value, bool):
            raise ValueError(f"Window {name} must be a number of seconds.")
        if not math.isfinite(value) or not 0.0 <= value <= MAX_WINDOW_S:
            raise ValueError(f"Window {name} must be between 0 and {MAX_WINDOW_S:g} s.")
    return float(before_s), float(after_s)


def nearby_samples(peak: RsuPeak, time_s: float, count: int = 2) -> tuple[RecordedSample, ...]:
    """Up to ``count`` recorded timestamps either side of ``time_s``, and ``time_s``."""

    if count < 0:
        raise ValueError("count must be non-negative")
    count = min(count, NEARBY_LIMIT)
    times = [s.time_s for s in peak.samples]
    low = bisect_left(times, time_s)
    high = bisect_right(times, time_s)
    return peak.samples[max(0, low - count) : high + count]


def tasks_near_sample(
    investigation: QueueInvestigation,
    rsu_id: str,
    sample_s: float,
    before_s: float,
    after_s: float,
) -> TaskWindow:
    """Tasks whose recorded execution target is ``rsu_id`` and whose arrival is in
    ``[sample_s - before_s, sample_s + after_s]``. Bounds are inclusive."""

    before_s, after_s = validate_window(before_s, after_s)
    peak = investigation.rsu(rsu_id)
    if peak is None or peak.sample_at(sample_s) is None:
        raise ValueError("The sample is not a recorded timestamp of this roadside unit.")
    start, end = sample_s - before_s, sample_s + after_s
    drilldown = investigation.drilldown
    if investigation.task_note or drilldown is None:
        return TaskWindow(rsu_id, sample_s, start, end, (), 0, 0, note=investigation.task_note)
    matched: list[WindowTask] = []
    unresolved = other = 0
    for task in drilldown.tasks:
        if task.decision != "v2i" or not start <= task.arrival_s <= end:
            continue
        if task.rsu_target is None or task.rsu_target not in investigation.rsu_ids:
            unresolved += 1
        elif task.rsu_target == rsu_id:
            matched.append(WindowTask(task, task.arrival_s - sample_s))
        else:
            other += 1
    return TaskWindow(
        rsu_id, sample_s, start, end, tuple(matched), unresolved, other, note=drilldown.caveat
    )


def fmt(value: float | None) -> str:
    return "not recorded" if value is None else f"{value:.12g}"


def sample_status(sample: RecordedSample) -> str:
    if sample.conflicting:
        return f"{len(sample.rows)} rows disagree"
    if not sample.recorded:
        return "queue not recorded"
    if sample.duplicate:
        missing = len(sample.values) - len(sample.recorded)
        extra = f", {missing} without a value" if missing else ""
        return f"{len(sample.rows)} rows at this time{extra}"
    return "recorded"


def sample_rows(samples: tuple[RecordedSample, ...], selected_s: float) -> list[dict[str, object]]:
    """Readable rows. A conflicting timestamp lists every recorded value, unmerged."""

    return [
        {
            "Time (s)": s.time_s,
            "Queue length (tasks)": (
                " / ".join(fmt(v) for v in s.values) if s.conflicting else fmt(s.queue_length)
            ),
            "Status": sample_status(s),
            "Source rows": ", ".join(str(r) for r in s.rows),
            "Selected": "◀ selected" if s.time_s == selected_s else "",
        }
        for s in samples
    ]


def task_compact(item: WindowTask) -> str:
    """One-line exact record: arrival, offset, vehicle, outcome, latency and deadline."""

    t = item.task
    latency = "latency not recorded" if t.latency_ms is None else f"{t.latency_ms:.12g} ms"
    sign = "+" if item.offset_s >= 0 else "−"
    text = (
        f"{t.arrival_s:.12g} s ({sign}{abs(item.offset_s):.12g} s) · {t.vehicle_id} · "
        f"{t.task_id} · {t.outcome.value} · {latency} / deadline {t.deadline_ms:.12g} ms"
    )
    return text + (f" · dropped: {t.drop_reason}" if t.drop_reason else "")


def window_rows(window: TaskWindow) -> list[dict[str, object]]:
    return [
        {
            "Arrival (s)": w.task.arrival_s,
            "From sample (s)": w.offset_s,
            "Task": w.task.task_id,
            "Vehicle": w.task.vehicle_id,
            "Outcome": w.task.outcome.value,
            "Latency (ms)": w.task.latency_ms,
            "Deadline (ms)": w.task.deadline_ms,
            "Drop reason": w.task.drop_reason,
        }
        for w in window.tasks[:TASK_LIMIT]
    ]
