"""Multi-frame hypothetical workload simulation on recorded SUMO vehicle positions.

Positions come exclusively from recorded SUMO FCD frames without interpolation.
Hypothetical requests, RSU placements, coverage radii and queue outcomes remain
separate from observed traffic and simulator task results. FIFO service backlog
carries continuously across selected frames via a single call to
``traffictwin.synthetic.queue_lab.run_queue`` per plan with ``pace=1``.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from traffictwin.integration.sumo_recording import Frame, Recording
from traffictwin.synthetic.queue_lab import Execution, Offer, Plan, QueueSettings, run_queue

MODEL = "traffictwin.synthetic.sumo_interval.v1"
EVIDENCE_LABEL = "HYPOTHETICAL_INTERVAL_MODEL"
MAX_TOTAL_REQUESTS = 2_000
MIN_RSUS = 1
MAX_RSUS = 3
LIMITATIONS = (
    "Hypothetical interval model separate from observation. Recorded SUMO FCD supplies "
    "only Cartesian vehicle positions and frame timestamps without interpolation. "
    "Requests, RSU locations, coverage radii and queue outcomes are hypothetical. "
    "Nearest in-range RSU is chosen per request with ties broken by ascending RSU ID; "
    "out-of-coverage requests are counted explicitly. Radio contention, forwarding and "
    "background work are excluded."
)
_RSU_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class HypotheticalRsu(BaseModel):
    """A user-placed hypothetical roadside unit in Cartesian metres."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    rsu_id: str
    x_m: float = Field(ge=-1e9, le=1e9)
    y_m: float = Field(ge=-1e9, le=1e9)
    radius_m: float = Field(gt=0.0, le=1_000_000.0)

    @field_validator("rsu_id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not _RSU_ID.fullmatch(value):
            raise ValueError("RSU ID must be 1-64 plain identifier characters.")
        return value

    @field_validator("x_m", "y_m", "radius_m")
    @classmethod
    def _finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("RSU coordinates and radius must be finite numbers.")
        return float(value)


class IntervalSettings(BaseModel):
    """Bounded settings for a multi-frame hypothetical SUMO interval run."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    start_frame: int = Field(default=0, ge=0, le=19_999)
    end_frame: int = Field(default=0, ge=0, le=19_999)
    sample_interval_s: float = Field(default=0.0, ge=0.0, le=86_400.0)
    size_bytes: int = Field(default=100_000, ge=1, le=1_000_000_000)
    cycles: int = Field(default=1_000_000, ge=1, le=1_000_000_000)
    deadline_ms: int = Field(default=200, ge=1, le=60_000)
    server_mcycles_s: int = Field(default=12, ge=1, le=10_000)
    waiting_spaces: int = Field(default=2, ge=0, le=1_000)
    uplink_mbps: int = Field(default=20, ge=1, le=10_000)
    return_ms: int = Field(default=10, ge=0, le=10_000)
    rsus: tuple[HypotheticalRsu, ...]

    @field_validator("sample_interval_s")
    @classmethod
    def _finite_interval(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Sampling interval must be finite.")
        return float(value)

    @model_validator(mode="after")
    def _check_bounds(self) -> IntervalSettings:
        if self.start_frame > self.end_frame:
            raise ValueError("Start frame must be less than or equal to end frame.")
        if not MIN_RSUS <= len(self.rsus) <= MAX_RSUS:
            raise ValueError(f"Configure between {MIN_RSUS} and {MAX_RSUS} hypothetical RSUs.")
        ids = {rsu.rsu_id for rsu in self.rsus}
        if len(ids) != len(self.rsus):
            raise ValueError("Hypothetical RSU identifiers must be unique.")
        return self

    def queue_settings(self) -> QueueSettings:
        """Build QueueSettings with pace fixed at 1 to preserve recorded frame spacing."""

        return QueueSettings(
            pace=1,
            server_mcycles_s=self.server_mcycles_s,
            uplink_mbps=self.uplink_mbps,
            return_ms=self.return_ms,
            waiting_spaces=self.waiting_spaces,
        )


RequestStatus = Literal["On time", "Late", "Rejected", "Out of coverage"]


@dataclass(frozen=True)
class IntervalRequestOutcome:
    task_id: str
    frame_index: int
    frame_number: int
    time_s: float
    vehicle: str
    x_m: float
    y_m: float
    rsu_id: str | None
    distance_m: float | None
    covered: bool
    status: RequestStatus
    execution: Execution | None


@dataclass(frozen=True)
class FrameSummary:
    frame_index: int
    frame_number: int
    time_s: float
    observed_vehicles: int
    covered_offers: int
    out_of_coverage: int
    admitted: int
    on_time: int
    late: int
    rejected: int
    offered_cycles: int


@dataclass(frozen=True)
class RsuSummary:
    rsu_id: str
    x_m: float
    y_m: float
    radius_m: float
    offered: int
    admitted: int
    on_time: int
    late: int
    rejected: int
    max_waiting_ahead: int
    offered_cycles: int


@dataclass(frozen=True)
class IntervalTotals:
    selected_frames: int
    empty_frames: int
    observed_vehicles: int
    covered_offers: int
    out_of_coverage: int
    admitted: int
    on_time: int
    late: int
    rejected: int
    offered_cycles: int


@dataclass(frozen=True)
class IntervalSimulation:
    network_sha256: str
    positions_sha256: str
    recording_fingerprint: str
    total_recording_frames: int
    settings: IntervalSettings
    plan: Plan
    selected_frame_indices: tuple[int, ...]
    offers: tuple[Offer, ...]
    executions: tuple[Execution, ...]
    outcomes: tuple[IntervalRequestOutcome, ...]
    frames: tuple[FrameSummary, ...]
    rsus: tuple[RsuSummary, ...]
    totals: IntervalTotals

    def export(self) -> str:
        """Deterministic JSON export clearly labelled hypothetical and separate from observation."""

        queue_cfg = self.settings.queue_settings()
        data = {
            "model": MODEL,
            "evidence_label": EVIDENCE_LABEL,
            "source_kind": "hypothetical_sumo_interval",
            "separate_from_observation": True,
            "scope": LIMITATIONS,
            "assumptions": (
                "One hypothetical request per recorded vehicle in each selected frame. "
                "Actual recorded Cartesian positions are used without interpolation. "
                "Nearest in-range hypothetical RSU is selected with ascending RSU ID "
                "tie-breaking. Out-of-coverage requests are excluded from RSU queues and "
                "counted explicitly. FIFO service backlog carries continuously across "
                "selected frames via queue_lab.run_queue with pace=1."
            ),
            "source": {
                "network_sha256": self.network_sha256,
                "positions_sha256": self.positions_sha256,
                "recording_fingerprint": self.recording_fingerprint,
                "total_recording_frames": self.total_recording_frames,
                "selected_frame_numbers": [i + 1 for i in self.selected_frame_indices],
                "selected_times_s": [f.time_s for f in self.frames],
            },
            "settings": self.settings.model_dump(mode="json"),
            "queue_settings": queue_cfg.model_dump(mode="json"),
            "plan": asdict(self.plan),
            "time_basis": (
                "Execution timestamps are integer microseconds from the first covered offer."
            ),
            "totals": asdict(self.totals),
            "rsus": [asdict(rsu) for rsu in self.rsus],
            "frames": [asdict(frame) for frame in self.frames],
            "requests": [
                {
                    "task_id": item.task_id,
                    "frame_number": item.frame_number,
                    "time_s": item.time_s,
                    "vehicle": item.vehicle,
                    "x_m": item.x_m,
                    "y_m": item.y_m,
                    "rsu_id": item.rsu_id,
                    "distance_m": round(item.distance_m, 6)
                    if item.distance_m is not None
                    else None,
                    "covered": item.covered,
                    "status": item.status,
                    "execution": asdict(item.execution) if item.execution is not None else None,
                }
                for item in self.outcomes
            ],
        }
        return json.dumps(data, sort_keys=True, indent=2, allow_nan=False)


def frame_bounds_for_times(
    frames: tuple[Frame, ...], start_time_s: float, end_time_s: float
) -> tuple[int, int]:
    """Resolve inclusive [start_time_s, end_time_s] to actual recorded frame indices."""

    if not frames:
        raise ValueError("The recording contains no frames.")
    if not (math.isfinite(start_time_s) and math.isfinite(end_time_s)):
        raise ValueError("Start and end times must be finite.")
    if start_time_s > end_time_s:
        raise ValueError("Start time must be less than or equal to end time.")
    in_window = [
        i
        for i, frame in enumerate(frames)
        if math.isfinite(frame.time_s) and start_time_s <= frame.time_s <= end_time_s
    ]
    if not in_window:
        raise ValueError("No recorded frames fall within the selected time window.")
    return in_window[0], in_window[-1]


def select_frame_indices(
    frames: tuple[Frame, ...],
    start_frame: int,
    end_frame: int,
    sample_interval_s: float = 0.0,
) -> tuple[int, ...]:
    """Select recorded frame indices respecting irregular timestamps without interpolation."""

    if not frames:
        raise ValueError("The recording contains no frames.")
    if not (0 <= start_frame <= end_frame < len(frames)):
        raise ValueError("Selected frame range is outside the recording.")
    if not math.isfinite(sample_interval_s) or sample_interval_s < 0.0:
        raise ValueError("Sampling interval must be a non-negative finite number.")

    prev_t: float | None = None
    for idx in range(start_frame, end_frame + 1):
        t = frames[idx].time_s
        if not math.isfinite(t) or t < 0.0:
            raise ValueError("Recorded frame timestamps must be finite and non-negative.")
        if prev_t is not None and t <= prev_t:
            raise ValueError("Recorded frame timestamps must be strictly increasing.")
        prev_t = t

    if sample_interval_s == 0.0:
        return tuple(range(start_frame, end_frame + 1))

    step = Decimal(str(sample_interval_s))
    selected = [start_frame]
    last_time = Decimal(str(frames[start_frame].time_s))
    for idx in range(start_frame + 1, end_frame + 1):
        current = Decimal(str(frames[idx].time_s))
        if current - last_time >= step:
            selected.append(idx)
            last_time = current
    return tuple(selected)


def assign_rsu(
    x_m: float, y_m: float, rsus: tuple[HypotheticalRsu, ...]
) -> tuple[str | None, float | None]:
    """Choose the nearest in-range hypothetical RSU, breaking ties by ascending RSU ID."""

    if not (math.isfinite(x_m) and math.isfinite(y_m)):
        raise ValueError("Vehicle coordinates must be finite metres.")
    if not rsus:
        raise ValueError("At least one hypothetical RSU is required.")

    best_id: str | None = None
    best_dist: float | None = None
    for rsu in rsus:
        dist = math.hypot(x_m - rsu.x_m, y_m - rsu.y_m)
        if dist <= rsu.radius_m and (
            best_dist is None
            or dist < best_dist
            or (dist == best_dist and best_id is not None and rsu.rsu_id < best_id)
        ):
            best_id = rsu.rsu_id
            best_dist = dist
    return best_id, best_dist


def default_rsus(recording: Recording, count: int = 1) -> tuple[HypotheticalRsu, ...]:
    """Derive deterministic initial RSU coordinates from the recording's Cartesian extent."""

    if not MIN_RSUS <= count <= MAX_RSUS:
        raise ValueError(f"RSU count must be between {MIN_RSUS} and {MAX_RSUS}.")

    xs: list[float] = []
    ys: list[float] = []
    for lane in recording.lanes:
        for px, py in lane.points:
            if math.isfinite(px) and math.isfinite(py):
                xs.append(px)
                ys.append(py)
    if not xs:
        for frame in recording.frames:
            for vehicle in frame.vehicles:
                if math.isfinite(vehicle.x) and math.isfinite(vehicle.y):
                    xs.append(vehicle.x)
                    ys.append(vehicle.y)
    if not xs:
        xs, ys = [0.0], [0.0]

    x_lo, x_hi = min(xs), max(xs)
    y_lo, y_hi = min(ys), max(ys)
    width = x_hi - x_lo
    height = y_hi - y_lo
    span = max(width, height, 1.0)
    cx = (x_lo + x_hi) / 2.0
    cy = (y_lo + y_hi) / 2.0
    radius = round(min(1_000_000.0, max(25.0, span * (0.45 if count == 1 else 0.30))), 1)

    fractions = {1: (0.5,), 2: (0.25, 0.75), 3: (0.2, 0.5, 0.8)}[count]
    placed: list[HypotheticalRsu] = []
    for idx, frac in enumerate(fractions, start=1):
        if width >= height:
            rx = round(x_lo + width * frac, 1)
            ry = round(cy, 1)
        else:
            rx = round(cx, 1)
            ry = round(y_lo + height * frac, 1)
        placed.append(HypotheticalRsu(rsu_id=f"rsu-{idx}", x_m=rx, y_m=ry, radius_m=radius))
    return tuple(placed)


def simulate_interval(
    recording: Recording,
    settings: IntervalSettings,
    *,
    plan: Plan | None = None,
) -> IntervalSimulation:
    """Simulate continuous FIFO RSU queues across selected recorded SUMO frames."""

    if not recording.frames:
        raise ValueError("The recording contains no frames.")
    selected_indices = select_frame_indices(
        recording.frames,
        settings.start_frame,
        settings.end_frame,
        settings.sample_interval_s,
    )

    total_observations = sum(len(recording.frames[i].vehicles) for i in selected_indices)
    if total_observations > MAX_TOTAL_REQUESTS:
        raise ValueError(
            f"Selected interval contains {total_observations:,} vehicle observations, "
            f"exceeding the {MAX_TOTAL_REQUESTS:,}-request cap. Narrow the interval or "
            "increase the sampling interval."
        )

    active_plan = plan if plan is not None else Plan()
    offers_list: list[Offer] = []
    pending_rows: list[tuple[str, int, float, str, float, float, str | None, float | None]] = []
    seen_task_ids: set[str] = set()

    for frame_idx in selected_indices:
        frame = recording.frames[frame_idx]
        seen_vehicles: set[str] = set()
        ordered_vehicles = sorted(frame.vehicles, key=lambda v: v.name)
        for vehicle in ordered_vehicles:
            if not vehicle.name or vehicle.name in seen_vehicles:
                raise ValueError(
                    f"Frame {frame_idx + 1} has a missing or duplicate vehicle identifier."
                )
            seen_vehicles.add(vehicle.name)
            task_id = f"interval-f{frame_idx + 1}-{vehicle.name}"
            if task_id in seen_task_ids:
                raise ValueError(f"Duplicate hypothetical task identifier: {task_id}.")
            seen_task_ids.add(task_id)

            rsu_id, distance_m = assign_rsu(vehicle.x, vehicle.y, settings.rsus)
            pending_rows.append(
                (
                    task_id,
                    frame_idx,
                    frame.time_s,
                    vehicle.name,
                    vehicle.x,
                    vehicle.y,
                    rsu_id,
                    distance_m,
                )
            )
            if rsu_id is not None:
                offers_list.append(
                    Offer(
                        task_id,
                        vehicle.name,
                        rsu_id,
                        frame.time_s,
                        settings.deadline_ms,
                        settings.cycles,
                        settings.size_bytes,
                    )
                )

    offers = tuple(offers_list)
    queue_cfg = settings.queue_settings()
    # Single continuous FIFO execution across all selected frames with pace=1.
    executions = run_queue(offers, 0, queue_cfg, active_plan, 0)
    exec_by_task = {event.task: event for event in executions}

    outcomes: list[IntervalRequestOutcome] = []
    frame_buckets: dict[int, list[IntervalRequestOutcome]] = {i: [] for i in selected_indices}
    rsu_buckets: dict[str, list[IntervalRequestOutcome]] = {r.rsu_id: [] for r in settings.rsus}

    for task_id, frame_idx, time_s, vehicle_name, x_m, y_m, rsu_id, distance_m in pending_rows:
        if rsu_id is None:
            outcome = IntervalRequestOutcome(
                task_id=task_id,
                frame_index=frame_idx,
                frame_number=frame_idx + 1,
                time_s=time_s,
                vehicle=vehicle_name,
                x_m=x_m,
                y_m=y_m,
                rsu_id=None,
                distance_m=None,
                covered=False,
                status="Out of coverage",
                execution=None,
            )
        else:
            event = exec_by_task[task_id]
            status: RequestStatus
            if event.admitted is False:
                status = "Rejected"
            elif event.on_time:
                status = "On time"
            else:
                status = "Late"
            outcome = IntervalRequestOutcome(
                task_id=task_id,
                frame_index=frame_idx,
                frame_number=frame_idx + 1,
                time_s=time_s,
                vehicle=vehicle_name,
                x_m=x_m,
                y_m=y_m,
                rsu_id=rsu_id,
                distance_m=distance_m,
                covered=True,
                status=status,
                execution=event,
            )
            rsu_buckets[rsu_id].append(outcome)
        outcomes.append(outcome)
        frame_buckets[frame_idx].append(outcome)

    frame_summaries: list[FrameSummary] = []
    empty_frames = 0
    for frame_idx in selected_indices:
        frame = recording.frames[frame_idx]
        rows = frame_buckets[frame_idx]
        if not rows:
            empty_frames += 1
        covered = sum(1 for r in rows if r.covered)
        out_cov = len(rows) - covered
        on_time = sum(1 for r in rows if r.status == "On time")
        late = sum(1 for r in rows if r.status == "Late")
        rejected = sum(1 for r in rows if r.status == "Rejected")
        frame_summaries.append(
            FrameSummary(
                frame_index=frame_idx,
                frame_number=frame_idx + 1,
                time_s=frame.time_s,
                observed_vehicles=len(rows),
                covered_offers=covered,
                out_of_coverage=out_cov,
                admitted=on_time + late,
                on_time=on_time,
                late=late,
                rejected=rejected,
                offered_cycles=covered * settings.cycles,
            )
        )

    rsu_summaries: list[RsuSummary] = []
    for rsu in settings.rsus:
        rows = rsu_buckets[rsu.rsu_id]
        on_time = sum(1 for r in rows if r.status == "On time")
        late = sum(1 for r in rows if r.status == "Late")
        rejected = sum(1 for r in rows if r.status == "Rejected")
        max_wait = max(
            (
                r.execution.waiting_ahead
                for r in rows
                if r.execution is not None and r.execution.waiting_ahead is not None
            ),
            default=0,
        )
        rsu_summaries.append(
            RsuSummary(
                rsu_id=rsu.rsu_id,
                x_m=rsu.x_m,
                y_m=rsu.y_m,
                radius_m=rsu.radius_m,
                offered=len(rows),
                admitted=on_time + late,
                on_time=on_time,
                late=late,
                rejected=rejected,
                max_waiting_ahead=max_wait,
                offered_cycles=len(rows) * settings.cycles,
            )
        )

    total_covered = len(offers)
    total_out = len(outcomes) - total_covered
    total_on_time = sum(f.on_time for f in frame_summaries)
    total_late = sum(f.late for f in frame_summaries)
    total_rejected = sum(f.rejected for f in frame_summaries)
    totals = IntervalTotals(
        selected_frames=len(selected_indices),
        empty_frames=empty_frames,
        observed_vehicles=len(outcomes),
        covered_offers=total_covered,
        out_of_coverage=total_out,
        admitted=total_on_time + total_late,
        on_time=total_on_time,
        late=total_late,
        rejected=total_rejected,
        offered_cycles=total_covered * settings.cycles,
    )

    return IntervalSimulation(
        network_sha256=recording.network_sha256,
        positions_sha256=recording.positions_sha256,
        recording_fingerprint=recording.fingerprint,
        total_recording_frames=len(recording.frames),
        settings=settings,
        plan=active_plan,
        selected_frame_indices=selected_indices,
        offers=offers,
        executions=executions,
        outcomes=tuple(outcomes),
        frames=tuple(frame_summaries),
        rsus=tuple(rsu_summaries),
        totals=totals,
    )
