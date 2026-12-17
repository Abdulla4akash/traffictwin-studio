"""Sample-based RSU pressure and backlog from one aligned observation window."""

from __future__ import annotations

import math
from dataclasses import dataclass

from traffictwin.ui.campaigns_csv import count_value, identifier, measure, rows

HEADER = "run,rsu,time_s,active,capacity,backlog_ms"
EXAMPLE = (
    HEADER
    + """
trial,north,0,1,4,50
trial,south,0,3,4,100
trial,north,1,2,4,75
trial,south,1,4,4,230
trial,north,2,0,4,0
trial,south,2,1,4,45
"""
)


@dataclass(frozen=True)
class RsuWindowIdentity:
    run_key: str
    first_timestamp_s: float
    last_timestamp_s: float
    point_count: int
    rsu_count: int

    @property
    def window_duration_s(self) -> float:
        """Return the span the series covers, in simulation seconds."""

        return self.last_timestamp_s - self.first_timestamp_s


@dataclass(frozen=True)
class RsuLoadPoint:
    """One timestamped load observation for a single RSU."""

    timestamp_s: float
    active_task_count: int
    remaining_compute_backlog_ms: float
    concurrency_pressure_fraction: float


@dataclass(frozen=True)
class RsuLoadProfile:
    """Derived load measures for one RSU over one window."""

    rsu_reference: str
    max_concurrent_tasks: int
    observation_count: int
    points: tuple[RsuLoadPoint, ...]
    mean_pressure: float
    peak_pressure: float
    peak_pressure_timestamp_s: float
    mean_active_task_count: float
    peak_active_task_count: int
    mean_backlog_ms: float
    peak_backlog_ms: float
    peak_backlog_timestamp_s: float
    saturated_observation_count: int

    @property
    def saturated_share(self) -> float:
        """Return the share of observations at full recorded concurrency."""

        if self.observation_count == 0:
            return 0.0
        return self.saturated_observation_count / self.observation_count


@dataclass(frozen=True)
class RsuLoadAsymmetry:
    """How unevenly in-flight load is spread across the RSUs of one window."""

    rsu_count: int
    busiest_rsu_reference: str
    quietest_rsu_reference: str
    highest_mean_pressure: float
    lowest_mean_pressure: float
    mean_pressure_spread: float
    busiest_observation_share: float | None
    even_share: float
    saturated_rsu_count: int


@dataclass(frozen=True)
class RsuMonitorView:
    """Everything the RSU Monitor page renders for one imported run."""

    identity: RsuWindowIdentity
    profiles: tuple[RsuLoadProfile, ...]
    asymmetry: RsuLoadAsymmetry

    def profile_for(self, rsu_reference: str) -> RsuLoadProfile | None:
        """Return one RSU's profile, or ``None`` when it is not in this window."""

        for profile in self.profiles:
            if profile.rsu_reference == rsu_reference:
                return profile
        return None

    @property
    def rsu_references(self) -> tuple[str, ...]:
        """Return every RSU reference in this window, busiest first."""

        return tuple(profile.rsu_reference for profile in self.profiles)


def build_rsu_monitor_view(text: str) -> RsuMonitorView:
    """Reject partial grids so shares compare the same observations across RSUs."""
    run_key = ""
    grouped: dict[str, dict[float, RsuLoadPoint]] = {}
    capacities: dict[str, int] = {}
    for line, fields in rows(text, HEADER):
        run, reference, time, tasks, limit, backlog = fields
        if run_key and run != run_key:
            raise ValueError(f"Line {line} belongs to another run.")
        run_key = identifier(run, line)
        reference = identifier(reference, line)
        timestamp = measure(time, line)
        active = count_value(tasks, line)
        capacity = count_value(limit, line)
        if not capacity or active > capacity:
            raise ValueError(f"Line {line} needs positive capacity at least equal to active tasks.")
        if capacities.setdefault(reference, capacity) != capacity:
            raise ValueError(f"Line {line} changes capacity for the same RSU.")
        samples = grouped.setdefault(reference, {})
        if timestamp in samples:
            raise ValueError(f"Line {line} repeats an RSU timestamp.")
        samples[timestamp] = RsuLoadPoint(
            timestamp, active, measure(backlog, line), active / capacity
        )

    times = next(iter(grouped.values())).keys()
    if any(samples.keys() != times for samples in grouped.values()):
        raise ValueError("Provide the same timestamps for every RSU.")
    profiles = [
        _profile(ref, capacities[ref], [samples[t] for t in sorted(samples)])
        for ref, samples in grouped.items()
    ]
    profiles.sort(key=lambda profile: (-profile.mean_pressure, profile.rsu_reference))
    identity = RsuWindowIdentity(
        run_key, min(times), max(times), len(times) * len(profiles), len(profiles)
    )
    return RsuMonitorView(identity, tuple(profiles), _asymmetry(profiles))


def _profile(rsu_reference: str, capacity: int, ordered: list[RsuLoadPoint]) -> RsuLoadProfile:
    pressures = [point.concurrency_pressure_fraction for point in ordered]
    actives = [point.active_task_count for point in ordered]
    backlogs = [point.remaining_compute_backlog_ms for point in ordered]
    peak_pressure_at = max(ordered, key=lambda point: (point.concurrency_pressure_fraction,))
    peak_backlog_at = max(ordered, key=lambda point: (point.remaining_compute_backlog_ms,))
    saturated = actives.count(capacity)
    return RsuLoadProfile(
        rsu_reference=rsu_reference,
        max_concurrent_tasks=capacity,
        observation_count=len(ordered),
        points=tuple(ordered),
        mean_pressure=_mean(pressures),
        peak_pressure=max(pressures),
        peak_pressure_timestamp_s=peak_pressure_at.timestamp_s,
        mean_active_task_count=_mean([float(value) for value in actives]),
        peak_active_task_count=max(actives),
        mean_backlog_ms=_mean(backlogs),
        peak_backlog_ms=max(backlogs),
        peak_backlog_timestamp_s=peak_backlog_at.timestamp_s,
        saturated_observation_count=saturated,
    )


def _asymmetry(profiles: list[RsuLoadProfile]) -> RsuLoadAsymmetry:
    means = [profile.mean_pressure for profile in profiles]
    busiest = profiles[0]
    quietest = profiles[-1]
    counts = [sum(point.active_task_count for point in profile.points) for profile in profiles]
    total = sum(counts)
    return RsuLoadAsymmetry(
        rsu_count=len(profiles),
        busiest_rsu_reference=busiest.rsu_reference,
        quietest_rsu_reference=quietest.rsu_reference,
        highest_mean_pressure=max(means),
        lowest_mean_pressure=min(means),
        mean_pressure_spread=max(means) - min(means),
        busiest_observation_share=counts[0] / total if total else None,
        even_share=1.0 / len(profiles),
        saturated_rsu_count=sum(
            1 for profile in profiles if profile.saturated_observation_count > 0
        ),
    )


def _mean(values: list[float]) -> float:
    total = math.fsum(values)
    return total / len(values)
