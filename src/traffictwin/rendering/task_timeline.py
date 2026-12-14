"""Shared text and layout for the installed player and self-contained demo."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from html import escape
from pathlib import Path

from traffictwin.task_timeline import QueueSample, TaskOutcome, TaskTrace, VehicleSample

STYLES = Path(__file__).with_name("task_timeline.css").read_text(encoding="utf-8")


@dataclass(frozen=True)
class TraceEntry:
    time: str
    kind: str
    label: str
    detail: str


@dataclass(frozen=True)
class TraceCard:
    title: str
    outcome: str
    entries: tuple[TraceEntry, ...]
    note: str


def seconds(value: float) -> str:
    return f"{value:.12g} s"


def _position(v: VehicleSample) -> str:
    fields: list[str] = []
    if v.x is not None and v.y is not None:
        fields.append(f"x {v.x:g}, y {v.y:g}")
    if v.speed_mps is not None:
        fields.append(f"{v.speed_mps:g} m/s")
    if v.lane:
        fields.append(v.lane)
    return " · ".join(fields or ["Position and speed unavailable"])


def _queue(q: QueueSample) -> str:
    fields = [f"{q.waiting:g} waiting" if q.waiting is not None else "Queue length unavailable"]
    if q.utilisation is not None:
        fields.append(f"{q.utilisation:.1%} utilisation")
    return " · ".join(fields)


def _sample(
    group: tuple[VehicleSample, ...] | tuple[QueueSample, ...], at: float, label: str
) -> tuple[float, TraceEntry]:
    first = group[0]
    t = first.time_s
    if len(group) > 1:
        text = f"{len(group)} samples at this time · ambiguous"
    else:
        text = _position(first) if isinstance(first, VehicleSample) else _queue(first)
        text += f" · row {first.row}"
    direction = "before" if t < at else "after"
    delta = abs(Decimal(str(t)) - Decimal(str(at)))
    relation = f"{delta.normalize():f} s {direction}" if delta else "at arrival"
    kind = "vehicle" if isinstance(first, VehicleSample) else "queue"
    return t, TraceEntry(seconds(t), kind, label, f"{text} · {relation}")


def trace_card(trace: TaskTrace) -> TraceCard:
    """Interleave source times with a clearly marked derived deadline."""

    at = trace.arrival_s
    arrivals = f"{trace.task_class} · {trace.decision.upper()} · task row {trace.row}"
    entries = [
        (at, TraceEntry(seconds(at), "arrival", "Task arrived", arrivals)),
        (
            trace.due_s,
            TraceEntry(
                seconds(trace.due_s),
                "deadline",
                "Deadline",
                f"Arrival + {trace.deadline_ms:g} ms · calculated",
            ),
        ),
    ]
    notes: list[str] = []
    if trace.outcome is TaskOutcome.INCOMPLETE:
        notes.append(
            "This task did not finish. Only completed tasks with recorded latency count as late."
        )
    elif trace.latency_ms is None:
        notes.append("The source supplied no latency for the deadline test.")
    else:
        notes.append(f"Recorded latency {trace.latency_ms:g} ms against {trace.deadline_ms:g} ms.")
    if trace.drop_reason:
        notes.append(f"The source gives the reason “{trace.drop_reason}”.")
    if trace.completion_s is not None:
        entries.append(
            (
                trace.completion_s,
                TraceEntry(
                    seconds(trace.completion_s),
                    "completion",
                    "Completion time",
                    f"Recorded in task row {trace.row}",
                ),
            )
        )
    for vehicle in (trace.vehicle.before, trace.vehicle.after):
        if vehicle:
            entries.append(_sample(vehicle, at, trace.vehicle_id))
    if not trace.vehicle.before:
        notes.append("No vehicle sample at or before arrival.")
    if trace.rsu_id is not None:
        for queue in (trace.queue.before, trace.queue.after):
            if queue:
                entries.append(_sample(queue, at, trace.rsu_id))
        if not trace.queue.before:
            notes.append("No queue sample at or before arrival.")
        notes.append("Queue samples describe this RSU. The task’s own waiting time is unknown.")
    elif trace.queue_note:
        notes.append(trace.queue_note)
    return TraceCard(
        title=f"{trace.vehicle_id} · {trace.task_id}",
        outcome=trace.outcome.value,
        entries=tuple(item for _, item in sorted(entries, key=lambda pair: pair[0])),
        note=" ".join(notes),
    )


def card_html(card: TraceCard) -> str:
    """Escape all run content, including identifiers, lane labels and reason codes."""

    lines = "".join(
        f'<li class="tt-{escape(item.kind)}"><span>{escape(item.time)}</span>'
        f"<strong>{escape(item.label)}</strong><span>{escape(item.detail)}</span></li>"
        for item in card.entries
    )
    return (
        f'<style>{STYLES}</style><div class="tt-history" data-outcome="{escape(card.outcome)}">'
        f"<div><strong>{escape(card.title)}</strong><span>{escape(card.outcome)}</span></div>"
        f"<ol>{lines}</ol><p>{escape(card.note)}</p></div>"
    )
