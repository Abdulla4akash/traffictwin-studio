"""Deterministic low-speed lane ranking over handwritten (non-simulator) FCD."""

from __future__ import annotations

import csv
import io
import math
from dataclasses import replace

import pytest

from tests.support.recording_pair import NETWORK, POSITIONS
from traffictwin.integration.sumo_hotspots import (
    EVIDENCE_LABEL,
    Evidence,
    HotspotSettings,
    find_hotspots,
    findings_csv,
    matches,
)
from traffictwin.integration.sumo_recording import Frame, Position, Recording, read_recording


@pytest.fixture(scope="module")
def recording() -> Recording:
    return read_recording(NETWORK, POSITIONS)


def test_ranks_by_share_then_slow_count_with_support_and_evidence(recording: Recording) -> None:
    report = find_hotspots(recording, HotspotSettings(0, 5, 12, 1))
    assert [(f.lane, f.slow_samples, f.samples) for f in report.findings] == [
        ("L0", 2, 4),
        ("L1", 1, 2),
    ]
    top = report.findings[0]
    assert top.slow_share == 0.5
    assert math.isclose(top.mean_speed_mps, (13.4 + 8 + 12.7 + 1.5) / 4)
    assert (top.first_slow_s, top.last_slow_s, top.slow_frames) == (2.0, 2.0, 1)
    assert [(e.frame_index, e.vehicle) for e in top.evidence] == [(1, "gold"), (1, "white")]
    assert (report.frames, report.empty_frames, report.samples) == (4, 1, 6)
    assert report.uneven_sampling and (report.min_gap_s, report.max_gap_s) == (1.25, 1.75)
    assert find_hotspots(recording, HotspotSettings(0, 5, 12, 1)) == report


def test_threshold_is_strict_and_support_excludes_thin_lanes(recording: Recording) -> None:
    report = find_hotspots(recording, HotspotSettings(0, 5, 1.5, 1))
    assert report.findings == () and report.lanes_without_slow == 2
    report = find_hotspots(recording, HotspotSettings(0, 5, 12, 3))
    assert [f.lane for f in report.findings] == ["L0"]
    assert report.lanes_below_support == 1


def test_time_window_is_inclusive_and_may_be_empty(recording: Recording) -> None:
    report = find_hotspots(recording, HotspotSettings(2.5, 5, 12, 1))
    assert (report.frames, report.empty_frames, report.samples) == (2, 1, 1)
    assert [f.lane for f in report.findings] == ["L1"]
    assert not report.uneven_sampling
    nothing = find_hotspots(recording, HotspotSettings(0.6, 1.9, 12, 1))
    assert nothing.frames == 0 and nothing.first_frame_s is None and not nothing.findings


def test_missing_speeds_and_unknown_lanes_are_counted_not_ranked(recording: Recording) -> None:
    frame = Frame(
        9.0,
        (
            Position("a", "L0", 0, 0, 1, math.nan),
            Position("b", "ghost", 0, 0, 1, 0.0),
            Position("c", "L0", 0, 0, 1, -1.0),
        ),
    )
    odd = replace(recording, frames=(*recording.frames, frame))
    report = find_hotspots(odd, HotspotSettings(0, 9, 12, 1))
    assert (report.missing_speed, report.unknown_lane) == (2, 1)
    assert [f.samples for f in report.findings] == [4, 2]


@pytest.mark.parametrize(
    "args",
    [(3, 2, 1, 1), (0, 1, 0, 1), (0, 1, math.nan, 1), (0, math.inf, 1, 1), (0, 1, 1, 0)],
)
def test_settings_reject_invalid_inputs(args: tuple[float, float, float, int]) -> None:
    with pytest.raises(ValueError):
        HotspotSettings(*args)


def test_csv_contains_all_ranked_lanes_and_neutralises_formulas(recording: Recording) -> None:
    lanes = tuple(
        replace(lane, name="=cmd") if lane.name == "L1" else lane for lane in recording.lanes
    )
    frames = tuple(
        Frame(f.time_s, tuple(replace(v, lane="=cmd") if v.lane == "L1" else v for v in f.vehicles))
        for f in recording.frames
    )
    report = find_hotspots(
        replace(recording, lanes=lanes, frames=frames), HotspotSettings(0, 5, 12, 1)
    )
    rows = list(csv.DictReader(io.StringIO(findings_csv(report).decode())))
    assert [r["lane"] for r in rows] == ["L0", "'=cmd"]
    assert rows[0]["slow_share"] == "0.500000" and rows[0]["evidence_label"] == EVIDENCE_LABEL
    assert rows[0]["positions_sha256"] == recording.positions_sha256
    exact = HotspotSettings(0, 5.123456789, 12.123456789, 1)
    precise = find_hotspots(recording, exact)
    first = next(csv.DictReader(io.StringIO(findings_csv(precise).decode())))
    assert float(first["window_end_s"]) == exact.end_s
    assert float(first["slow_below_mps"]) == exact.threshold_mps


def test_evidence_matches_only_the_same_recording_lane_and_slow_sample(
    recording: Recording,
) -> None:
    report = find_hotspots(recording, HotspotSettings(0, 5, 12, 1))
    ref = report.findings[0].evidence[0]
    assert matches(recording, report, "L0", ref)
    assert not matches(recording, report, "L1", ref)
    assert not matches(recording, report, "L0", Evidence(1, 2.0, "blue", 12.7))
    assert not matches(recording, report, "L0", Evidence(99, 2.0, "gold", 8))
    other = replace(recording, positions_sha256="0" * 64)
    assert not matches(other, report, "L0", ref)
