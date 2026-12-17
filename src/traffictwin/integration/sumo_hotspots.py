"""Rank lanes by the share of observed FCD vehicle samples below a speed threshold.

Every vehicle position at every recorded timestep is one sample. Counts are not
durations, queues, delays or causes, and unevenly spaced timesteps are never
reweighted or interpolated. Nothing here opens files, runs SUMO or uses live data.
"""

from __future__ import annotations

import csv
import io
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from fractions import Fraction

from traffictwin.integration.sumo_recording import MAX_OBSERVATIONS, Recording

EVIDENCE_LABEL = "OBSERVED_FCD_SPEED_SAMPLES"
LIMITATIONS = (
    "Each vehicle at each recorded timestep counts as one sample. Shares describe "
    "samples, not time spent, queues, delay or causes. Timesteps are never "
    "interpolated or reweighted, so uneven sampling changes the counts."
)
MAX_THRESHOLD_MPS = 100.0
MAX_EVIDENCE = 20
_UNEVEN_TOLERANCE_S = 1e-6


@dataclass(frozen=True)
class HotspotSettings:
    """Inclusive time window in seconds, a strict speed bound in m/s and minimum support."""

    start_s: float
    end_s: float
    threshold_mps: float
    min_samples: int

    def __post_init__(self) -> None:
        for value in (self.start_s, self.end_s, self.threshold_mps):
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError("Enter numeric times and speeds.")
        if not (math.isfinite(self.start_s) and math.isfinite(self.end_s)):
            raise ValueError("Enter finite start and end times in seconds.")
        if self.start_s > self.end_s:
            raise ValueError("The start time must not be later than the end time.")
        if not (math.isfinite(self.threshold_mps) and 0 < self.threshold_mps <= MAX_THRESHOLD_MPS):
            raise ValueError(
                f"Choose a speed threshold above 0 and up to {MAX_THRESHOLD_MPS:g} m/s."
            )
        if type(self.min_samples) is not int or not 1 <= self.min_samples <= MAX_OBSERVATIONS:
            raise ValueError(f"Choose a minimum of 1 to {MAX_OBSERVATIONS:,} samples per lane.")


@dataclass(frozen=True)
class Evidence:
    """One recorded slow sample that can be shown on the map."""

    frame_index: int
    time_s: float
    vehicle: str
    speed_mps: float


@dataclass(frozen=True)
class LaneHotspot:
    lane: str
    samples: int
    slow_samples: int
    mean_speed_mps: float
    slow_frames: int
    first_slow_s: float
    last_slow_s: float
    evidence: tuple[Evidence, ...]

    @property
    def slow_share(self) -> float:
        return self.slow_samples / self.samples


@dataclass(frozen=True)
class HotspotReport:
    fingerprint: str
    network_sha256: str
    positions_sha256: str
    settings: HotspotSettings
    frames: int
    empty_frames: int
    first_frame_s: float | None
    last_frame_s: float | None
    min_gap_s: float | None
    max_gap_s: float | None
    samples: int
    missing_speed: int
    unknown_lane: int
    lanes_observed: int
    lanes_below_support: int
    lanes_without_slow: int
    findings: tuple[LaneHotspot, ...]

    @property
    def uneven_sampling(self) -> bool:
        if self.min_gap_s is None or self.max_gap_s is None:
            return False
        return self.max_gap_s - self.min_gap_s > _UNEVEN_TOLERANCE_S


class _Tally:
    __slots__ = ("evidence", "first", "frames", "last", "samples", "slow", "speeds")

    def __init__(self) -> None:
        self.samples = 0
        self.slow = 0
        self.speeds: list[float] = []
        self.frames = 0
        self.first = math.inf
        self.last = -math.inf
        self.evidence: list[Evidence] = []


def find_hotspots(recording: Recording, settings: HotspotSettings) -> HotspotReport:
    """Single deterministic pass over the frames whose time lies in the window."""

    times = [frame.time_s for frame in recording.frames]
    lo = bisect_left(times, settings.start_s)
    hi = bisect_right(times, settings.end_s)
    known = {lane.name for lane in recording.lanes}
    tallies: dict[str, _Tally] = {}
    samples = missing = unknown = empty = 0
    for index in range(lo, hi):
        frame = recording.frames[index]
        if not frame.vehicles:
            empty += 1
        touched: set[str] = set()
        for v in frame.vehicles:
            speed = v.speed_mps
            if not isinstance(speed, int | float) or not math.isfinite(speed) or speed < 0:
                missing += 1
                continue
            if v.lane not in known:
                unknown += 1
                continue
            samples += 1
            tally = tallies.get(v.lane)
            if tally is None:
                tally = tallies[v.lane] = _Tally()
            tally.samples += 1
            tally.speeds.append(float(speed))
            if speed < settings.threshold_mps:
                tally.slow += 1
                if v.lane not in touched:
                    touched.add(v.lane)
                    tally.frames += 1
                tally.first = min(tally.first, frame.time_s)
                tally.last = max(tally.last, frame.time_s)
                if len(tally.evidence) < MAX_EVIDENCE:
                    tally.evidence.append(Evidence(index, frame.time_s, v.name, float(speed)))
    findings: list[LaneHotspot] = []
    below = without = 0
    for lane, tally in tallies.items():
        if tally.samples < settings.min_samples:
            below += 1
        elif not tally.slow:
            without += 1
        else:
            findings.append(
                LaneHotspot(
                    lane,
                    tally.samples,
                    tally.slow,
                    math.fsum(tally.speeds) / tally.samples,
                    tally.frames,
                    tally.first,
                    tally.last,
                    tuple(tally.evidence),
                )
            )
    findings.sort(
        key=lambda f: (-Fraction(f.slow_samples, f.samples), -f.slow_samples, -f.samples, f.lane)
    )
    gaps = [times[i + 1] - times[i] for i in range(lo, hi - 1)]
    return HotspotReport(
        recording.fingerprint,
        recording.network_sha256,
        recording.positions_sha256,
        settings,
        hi - lo,
        empty,
        times[lo] if hi > lo else None,
        times[hi - 1] if hi > lo else None,
        min(gaps) if gaps else None,
        max(gaps) if gaps else None,
        samples,
        missing,
        unknown,
        len(tallies),
        below,
        without,
        tuple(findings),
    )


def _cell(value: str) -> str:
    """Stop spreadsheet formula evaluation for identifiers such as ``=lane``."""

    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


def findings_csv(report: HotspotReport) -> bytes:
    """All ranked lanes with the window, threshold, support rule and source hashes."""

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        [
            "rank",
            "lane",
            "samples",
            "slow_samples",
            "slow_share",
            "mean_speed_mps",
            "frames_with_slow_samples",
            "first_slow_time_s",
            "last_slow_time_s",
            "slow_below_mps",
            "min_samples",
            "window_start_s",
            "window_end_s",
            "evidence_label",
            "network_sha256",
            "positions_sha256",
        ]
    )
    s = report.settings
    for rank, f in enumerate(report.findings, 1):
        writer.writerow(
            [
                rank,
                _cell(f.lane),
                f.samples,
                f.slow_samples,
                f"{f.slow_share:.6f}",
                f"{f.mean_speed_mps:.3f}",
                f.slow_frames,
                f"{f.first_slow_s:g}",
                f"{f.last_slow_s:g}",
                f"{s.threshold_mps:g}",
                s.min_samples,
                f"{s.start_s:g}",
                f"{s.end_s:g}",
                EVIDENCE_LABEL,
                report.network_sha256,
                report.positions_sha256,
            ]
        )
    return out.getvalue().encode()


def matches(recording: Recording, report: HotspotReport, lane: str, ref: Evidence) -> bool:
    """Confirm that a reference still names a slow sample on this lane in this recording."""

    if recording.fingerprint != report.fingerprint:
        return False
    if type(ref.frame_index) is not int or not 0 <= ref.frame_index < len(recording.frames):
        return False
    frame = recording.frames[ref.frame_index]
    return frame.time_s == ref.time_s and any(
        v.name == ref.vehicle
        and v.lane == lane
        and math.isfinite(v.speed_mps)
        and 0 <= v.speed_mps < report.settings.threshold_mps
        for v in frame.vehicles
    )
