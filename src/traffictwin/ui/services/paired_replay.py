"""Deterministic linked replay of a baseline and a variation run on one source clock.

The pair shares one cursor in source seconds (canonical ``timestamp_s``). Each side
only shows its own records at or before that cursor: nothing is interpolated,
offset, resampled or matched between the two sources. Vehicle identities are
never paired, and coordinate planes share a scale only when both manifests
declare the same x/y units within the same environment.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from dataclasses import dataclass, field
from statistics import median
from typing import Literal

from traffictwin.canonical.tables import CanonicalTables
from traffictwin.ingestion.manifest import BundleManifest
from traffictwin.ui.replay_timeline import ReplayTimeline
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.state import (
    ReplayFilters,
    active_incident_labels,
    replay_window_counts,
)

Side = Literal["baseline", "variation"]
ShortcutKind = Literal["incident", "peak_queue", "large_gap"]

WINDOW_S = 60.0
# A cap keeps the shared cursor, step buttons and per-frame work bounded.
MAX_REPLAY_TIMESTAMPS = 100_000
# A gap is "large" when adjacent position samples are further apart than this
# multiple of that side's own median sampling interval. The rule is shown in the UI.
LARGE_GAP_FACTOR = 3.0
MIN_GAP_SAMPLES = 3

UNAVAILABLE_NOT_VALID = "PAIRED_REPLAY_SOURCE_NOT_VALID"
UNAVAILABLE_NO_FRAMES = "PAIRED_REPLAY_NO_RECORDED_TIMESTAMPS"
UNAVAILABLE_TIME_CONTRACT = "PAIRED_REPLAY_TIME_ORIGIN_NOT_ESTABLISHED"
UNAVAILABLE_TOO_LARGE = "PAIRED_REPLAY_TIMESTAMP_LIMIT_EXCEEDED"
UNAVAILABLE_SAME_SOURCE = "PAIRED_REPLAY_SAME_SOURCE"


@dataclass(frozen=True)
class ReplayShortcut:
    """A recorded time worth jumping to on one side of the pair."""

    side: Side
    kind: ShortcutKind
    timestamp_s: float
    label: str
    detail: str


@dataclass(frozen=True)
class PairedSide:
    """One run's tables and recorded times. Never shared with the other side."""

    side: Side
    title: str
    run_label: str
    tables: CanonicalTables
    events: ReplayTimeline
    positions: ReplayTimeline
    vehicle_ids: tuple[str, ...]
    coordinate_units: tuple[str, str] | None

    @property
    def has_positions(self) -> bool:
        return bool(self.positions.timestamps)


@dataclass(frozen=True)
class PairedReplay:
    """Bounded, linked replay of two compatible runs."""

    baseline: PairedSide
    variation: PairedSide
    timeline: ReplayTimeline
    fingerprint: str
    coordinates_comparable: bool
    coordinate_note: str
    x_range: tuple[float, float] | None
    y_range: tuple[float, float] | None
    shortcuts: tuple[ReplayShortcut, ...] = field(default_factory=tuple)

    @property
    def sides(self) -> tuple[PairedSide, PairedSide]:
        return (self.baseline, self.variation)


@dataclass(frozen=True)
class PairedReplayUnavailable:
    """Explicit reason why linked replay cannot be shown."""

    title: str
    missing_evidence: tuple[str, ...]
    reason_codes: tuple[str, ...]
    fingerprint: str


@dataclass(frozen=True)
class SideFrame:
    """What one side recorded at or before the shared cursor."""

    side: Side
    timestamp_s: float
    window_start_s: float
    incidents: int | None
    task_arrivals: int | None
    task_completions: int | None
    active_incidents: tuple[str, ...]
    latest_position_s: float | None
    first_position_s: float | None
    after_last_position: bool


def pair_fingerprint(baseline: BundleAnalysis, variation: BundleAnalysis) -> str:
    """Stable identity of the selected pair, used to discard stale widget state."""

    parts = []
    for analysis in (baseline, variation):
        manifest = analysis.validation.manifest
        parts.append(str(analysis.source_path))
        parts.append(analysis.validation.fingerprint or "")
        parts.append(manifest.run.run_id if manifest else "")
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


def build_paired_replay(
    baseline: BundleAnalysis, variation: BundleAnalysis
) -> PairedReplay | PairedReplayUnavailable:
    """Return a linked replay, or an explicit unavailable state. Pure and deterministic."""

    fingerprint = pair_fingerprint(baseline, variation)

    def unavailable(title: str, missing: list[str], code: str) -> PairedReplayUnavailable:
        return PairedReplayUnavailable(title, tuple(missing), (code,), fingerprint)

    invalid = [
        f"{name}: a validated, importable run bundle"
        for name, analysis in (("Baseline", baseline), ("Variation", variation))
        if not analysis.analysis_ready
    ]
    if invalid:
        return unavailable("Linked replay unavailable", invalid, UNAVAILABLE_NOT_VALID)
    if baseline.source_path.resolve() == variation.source_path.resolve():
        return unavailable(
            "Linked replay needs two different runs",
            ["A variation bundle distinct from the baseline"],
            UNAVAILABLE_SAME_SOURCE,
        )
    base_manifest = baseline.validation.manifest
    var_manifest = variation.validation.manifest
    assert base_manifest is not None and var_manifest is not None  # analysis_ready
    if base_manifest.environment.name != var_manifest.environment.name:
        return unavailable(
            "Linked replay unavailable: no shared time contract",
            [
                "Both runs from the same environment, so source seconds share an origin "
                f"(baseline {base_manifest.environment.name!r}, "
                f"variation {var_manifest.environment.name!r})"
            ],
            UNAVAILABLE_TIME_CONTRACT,
        )
    sides = (
        _side("baseline", "Baseline", baseline, base_manifest),
        _side("variation", "Variation", variation, var_manifest),
    )
    empty = [
        f"{side.title}: recorded timestamps in any canonical table"
        for side in sides
        if not side.events.timestamps
    ]
    if empty:
        return unavailable("Linked replay unavailable: no frames", empty, UNAVAILABLE_NO_FRAMES)
    merged = tuple(sorted(set(sides[0].events.timestamps) | set(sides[1].events.timestamps)))
    if len(merged) > MAX_REPLAY_TIMESTAMPS:
        return unavailable(
            "Linked replay unavailable: too many recorded times",
            [f"At most {MAX_REPLAY_TIMESTAMPS:,} distinct timestamps across both runs"],
            UNAVAILABLE_TOO_LARGE,
        )
    comparable, note = _coordinate_contract(*sides, base_manifest, var_manifest)
    x_range = y_range = None
    if comparable:
        rows = [
            row
            for side in sides
            for row in side.tables.vehicles
            if row.x is not None and row.y is not None
        ]
        x_range = _limits([float(row.x) for row in rows if row.x is not None])
        y_range = _limits([float(row.y) for row in rows if row.y is not None])
    shortcuts = tuple(shortcut for side in sides for shortcut in side_shortcuts(side))
    return PairedReplay(
        baseline=sides[0],
        variation=sides[1],
        timeline=ReplayTimeline(merged),
        fingerprint=fingerprint,
        coordinates_comparable=comparable,
        coordinate_note=note,
        x_range=x_range,
        y_range=y_range,
        shortcuts=shortcuts,
    )


def side_frame(side: PairedSide, timestamp_s: float, *, vehicle_id: str | None) -> SideFrame:
    """Counts in the closed 60-second window ending at the cursor, for one side only."""

    tables = side.tables
    counts = replay_window_counts(
        tables, timestamp_s, window_s=WINDOW_S, filters=ReplayFilters(vehicle_id=vehicle_id)
    )
    positions = sorted(
        row.timestamp_s
        for row in tables.vehicles
        if row.x is not None
        and row.y is not None
        and (vehicle_id is None or row.vehicle_id == vehicle_id)
    )
    index = bisect_right(positions, timestamp_s)
    return SideFrame(
        side=side.side,
        timestamp_s=timestamp_s,
        window_start_s=max(0.0, timestamp_s - WINDOW_S),
        incidents=counts["incidents"] if tables.incidents else None,
        task_arrivals=counts["task_arrivals"] if tables.tasks else None,
        task_completions=counts["task_completions"] if tables.tasks else None,
        active_incidents=tuple(active_incident_labels(tables, timestamp_s)),
        latest_position_s=positions[index - 1] if index else None,
        first_position_s=positions[0] if positions else None,
        after_last_position=bool(positions) and timestamp_s > positions[-1],
    )


def side_shortcuts(side: PairedSide) -> list[ReplayShortcut]:
    """First incident, peak recorded queue and first large position gap, when present."""

    shortcuts: list[ReplayShortcut] = []
    tables = side.tables
    if tables.incidents:
        first = min(tables.incidents, key=lambda row: (row.timestamp_s, row.incident_id))
        shortcuts.append(
            ReplayShortcut(
                side.side,
                "incident",
                first.timestamp_s,
                f"{side.title} incident",
                f"{first.incident_type} at {first.timestamp_s:g} s "
                f"({first.location or 'location unavailable'})",
            )
        )
    queued = [row for row in tables.infrastructure if row.queue_length is not None]
    if queued:
        peak = min(queued, key=lambda row: (-(row.queue_length or 0.0), row.timestamp_s))
        shortcuts.append(
            ReplayShortcut(
                side.side,
                "peak_queue",
                peak.timestamp_s,
                f"{side.title} peak queue",
                f"Queue length {peak.queue_length:g} at {peak.rsu_id}, "
                f"first recorded at {peak.timestamp_s:g} s",
            )
        )
    gap = first_large_gap(side.positions.timestamps)
    if gap is not None:
        start, end = gap
        shortcuts.append(
            ReplayShortcut(
                side.side,
                "large_gap",
                start,
                f"{side.title} first large gap",
                f"No position samples between {start:g} s and {end:g} s ({end - start:g} s)",
            )
        )
    return shortcuts


def first_large_gap(timestamps: tuple[float, ...]) -> tuple[float, float] | None:
    """First adjacent pair further apart than ``LARGE_GAP_FACTOR`` × median interval."""

    if len(timestamps) < MIN_GAP_SAMPLES:
        return None
    intervals = [b - a for a, b in zip(timestamps, timestamps[1:], strict=False)]
    typical = median(intervals)
    if typical <= 0:
        return None
    for (start, end), interval in zip(
        zip(timestamps, timestamps[1:], strict=False), intervals, strict=True
    ):
        if interval > LARGE_GAP_FACTOR * typical:
            return start, end
    return None


def _side(side: Side, title: str, analysis: BundleAnalysis, manifest: BundleManifest) -> PairedSide:
    tables = analysis.validation.canonical
    declaration = manifest.files.get("vehicle_state")
    units = None
    if declaration is not None:
        x_unit, y_unit = declaration.units.get("x"), declaration.units.get("y")
        if x_unit and y_unit:
            units = (x_unit, y_unit)
    return PairedSide(
        side=side,
        title=title,
        run_label=manifest.run.run_id,
        tables=tables,
        events=ReplayTimeline.from_tables(tables, positions_only=False),
        positions=ReplayTimeline.from_tables(tables, positions_only=True),
        vehicle_ids=tuple(sorted({row.vehicle_id for row in tables.vehicles})),
        coordinate_units=units,
    )


def _coordinate_contract(
    baseline: PairedSide,
    variation: PairedSide,
    base_manifest: BundleManifest,
    var_manifest: BundleManifest,
) -> tuple[bool, str]:
    if not (baseline.has_positions and variation.has_positions):
        return False, "Vehicle coordinates are not recorded on both sides."
    if baseline.coordinate_units is None or variation.coordinate_units is None:
        return False, "Coordinate units are not declared on both sides, so axes scale separately."
    if baseline.coordinate_units != variation.coordinate_units:
        return False, "Coordinate units differ between the runs, so axes scale separately."
    if (base_manifest.environment.name, base_manifest.environment.version) != (
        var_manifest.environment.name,
        var_manifest.environment.version,
    ):
        return False, "The runs come from different environment versions, so axes scale separately."
    x_unit, y_unit = baseline.coordinate_units
    return True, f"Both plots use the same source x ({x_unit}) and y ({y_unit}) scale."


def _limits(values: list[float]) -> tuple[float, float]:
    low, high = min(values), max(values)
    margin = (high - low) * 0.08 or 1.0
    return low - margin, high + margin
