"""Descriptive detector fit: gate crossings, bins, coverage, lag and input refusal."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from traffictwin.env.model import MICROSECONDS, MobilityTrace
from traffictwin.urban import detectors
from traffictwin.urban.detectors import COLUMNS, detector_fit

START = "2026-01-05T08:00:00Z"
HEADER = ",".join(COLUMNS)
Track = Sequence[tuple[int, float, float]]


def trace(tracks: Mapping[str, Track], source: str = "synthetic_grid(seed=0)") -> MobilityTrace:
    return MobilityTrace(
        source=source,
        step_us=MICROSECONDS,
        times_us={key: tuple(t * MICROSECONDS for t, _, _ in rows) for key, rows in tracks.items()},
        xs_m={key: tuple(x for _, x, _ in rows) for key, rows in tracks.items()},
        ys_m={key: tuple(y for _, _, y in rows) for key, rows in tracks.items()},
    )


def east(at_s: int, *, speed: float = 10.0, y: float = 0.0, line_x: float = 100.0) -> Track:
    """Eastbound track that is exactly on x=line_x at time at_s."""
    return [(t, line_x + speed * (t - at_s), y) for t in range(max(0, at_s - 3), at_s + 4)]


def window_tail(duration_s: int) -> Track:
    """A parked vehicle far away so the trace covers the whole window."""
    return [(t, 5000.0, 5000.0) for t in range(duration_s + 1)]


def csv_bytes(rows: Sequence[str]) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode()


def row(
    minute: int,
    count: str = "",
    speed: str = "",
    *,
    quality: str = "good",
    detector: str = "D1",
    x: str = "100",
    y: str = "0",
    heading: str = "90",
    split: str = "check",
    bin_s: int = 60,
) -> str:
    stamp = f"2026-01-05T08:{minute:02d}:00Z" if minute >= 0 else "2026-01-05T07:59:00Z"
    return f"{detector},{x},{y},{heading},{stamp},{bin_s},{count},{speed},{quality},{split}"


def fit(tracks: Mapping[str, Track], rows: Sequence[str], **overrides: object) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "wall_clock_start_utc": START,
        "duration_s": 120,
        "epsg": 27700,
        "penetration": 1.0,
        "gate_width_m": 10.0,
        "source_class": "simulated",
    }
    arguments.update(overrides)
    return detector_fit(trace(tracks), csv_bytes(rows), **arguments)


def cells(result: Mapping[str, Any], detector: str = "D1") -> list[dict[str, Any]]:
    return [item for item in result["rows"] if item["detector_id"] == detector]


def test_exact_crossings_count_once_per_direction_span_and_lateral_extent() -> None:
    tracks: dict[str, Track] = {
        "a": east(10),  # sample lands exactly on the line: counted once
        "b": [(t, 95.0 + 10 * (t - 20) + 0.5, 0.0) for t in range(18, 23)],  # mid-segment
        "c": [(t, 100.0 - 10 * (t - 30), 0.0) for t in range(27, 34)],  # westbound
        "d": [(t, 100.0 + 10 * (t - 40), 6.0 - 10 * (t - 40)) for t in range(37, 44)],  # y=6
        "e": [(t, 100.0, 0.0) for t in range(0, 20)],  # parked on the line
        "f": [(50, 95.0, 0.0), (52, 105.0, 0.0)],  # gap: not one step apart
        "g": [(t, 100.0 + 10 * ((t % 2) - 1), 0.0) for t in range(60, 66)],  # back and forth
        "tail": window_tail(120),
    }
    result = fit(tracks, [row(0, "3", "10"), row(1, "3", "10")])
    first, second = cells(result)
    assert first["sim_crossings"] == 2  # a and b only
    assert second["sim_crossings"] == 3  # g crosses eastbound three times in 60..65
    assert first["sim_mean_speed_mps"] == 10.0
    assert first["count_error_veh"] == -1.0
    assert second["count_error_veh"] == 0.0


def test_crossing_exactly_on_bin_boundary_belongs_to_later_bin() -> None:
    result = fit(
        {"a": east(60), "b": east(59), "tail": window_tail(120)}, [row(0, "1"), row(1, "1")]
    )
    assert [item["sim_crossings"] for item in cells(result)] == [1, 1]


def test_crossings_beyond_the_window_are_ignored() -> None:
    result = fit({"a": east(130), "tail": window_tail(140)}, [row(0, "0"), row(1, "0")])
    assert [item["sim_crossings"] for item in cells(result)] == [0, 0]


def test_heading_selects_direction_and_supports_diagonals() -> None:
    westbound = {"c": [(t, 100.0 - 10 * (t - 30), 0.0) for t in range(27, 34)]}
    tracks = {**westbound, "a": east(10), "tail": window_tail(120)}
    rows = [row(0, "1", heading="270"), row(1, "0", heading="270")]
    assert cells(fit(tracks, rows))[0]["sim_crossings"] == 1
    northeast = {"n": [(t, float(t), float(t)) for t in range(0, 20)], "tail": window_tail(120)}
    rows = [row(0, "1", x="10", y="10", heading="45"), row(1, "0", x="10", y="10", heading="45")]
    assert cells(fit(northeast, rows))[0]["sim_crossings"] == 1
    rows = [row(0, "1", x="10", y="10", heading="225"), row(1, "0", x="10", y="10", heading="225")]
    assert cells(fit(northeast, rows))[0]["sim_crossings"] == 0


def test_undirected_disc_counts_entries_both_ways_but_not_starts_inside() -> None:
    tracks: dict[str, Track] = {
        "a": east(10),
        "c": [(t, 100.0 - 10 * (t - 30), 0.0) for t in range(27, 34)],
        "inside": [(t, 101.0 + t, 0.0) for t in range(0, 10)],  # starts inside, leaves
        "rim": [(60, 85.0, 0.0), (61, 95.0, 0.0), (62, 100.0, 0.0)],  # stops on the rim
        "far": east(45, y=20.0),
        "tail": window_tail(120),
    }
    rows = [row(0, "2", heading=""), row(1, "1", heading="")]
    result = fit(tracks, rows)
    assert [item["sim_crossings"] for item in cells(result)] == [2, 1]
    assert result["detectors"][0]["gate"] == "undirected_disc"


def test_speed_and_penetration_scale_estimates_and_signed_errors() -> None:
    tracks = {"a": east(10, speed=12.0), "b": east(20, speed=8.0), "tail": window_tail(120)}
    result = fit(tracks, [row(0, "5", "9.5"), row(1, "0")], penetration=0.5)
    first, second = cells(result)
    assert first["sim_count_est_veh"] == 4.0
    assert first["count_error_veh"] == -1.0
    assert first["sim_mean_speed_mps"] == 10.0
    assert first["speed_error_mps"] == 0.5
    assert first["geh"] == pytest.approx((2 * 60**2 / 540) ** 0.5, abs=1e-6)
    assert second["sim_mean_speed_mps"] is None and second["speed_error_mps"] is None


def test_zero_policy_gives_zero_geh_and_rejects_speed_with_zero_count() -> None:
    result = fit({"tail": window_tail(120)}, [row(0, "0"), row(1, "0")])
    assert [item["geh"] for item in cells(result)] == [0.0, 0.0]
    with pytest.raises(ValueError, match="blank when count_veh is 0"):
        fit({"tail": window_tail(120)}, [row(0, "0", "5.0"), row(1, "0")])


def test_missing_bins_and_bad_quality_stay_explicit_and_are_not_zero_filled() -> None:
    rows = [row(0, "1"), row(1, quality="suspect"), row(3, "0")]
    result = fit({"a": east(10), "tail": window_tail(240)}, rows, duration_s=240)
    states = [(item["quality"], item["obs_count_veh"], item["compared"]) for item in cells(result)]
    assert states == [
        ("good", 1, True),
        ("suspect", None, False),
        ("absent", None, False),
        ("good", 0, True),
    ]
    detector = result["detectors"][0]
    assert detector["expected_bins"] == 4
    assert detector["quality_bins"] == {
        "good": 2,
        "missing": 0,
        "suspect": 1,
        "imputed": 0,
        "absent": 1,
    }
    assert detector["coverage_good_fraction"] == 0.5
    assert any(text.startswith("MISSING_BINS: 1 of 4") for text in result["warnings"])
    assert any(text.startswith("UNUSABLE_QUALITY: 1 of 4") for text in result["warnings"])
    with pytest.raises(ValueError, match="blank unless good"):
        fit({"tail": window_tail(120)}, [row(0, "1"), row(1, "4", quality="imputed")])


def test_trace_not_covering_bins_leaves_simulated_values_unavailable() -> None:
    result = fit({"a": east(10), "tail": window_tail(60)}, [row(0, "1"), row(1, "0")])
    first, second = cells(result)
    assert first["trace_covers_bin"] is True and first["compared"] is True
    assert second["trace_covers_bin"] is False and second["sim_count_est_veh"] is None
    assert second["compared"] is False and second["count_error_veh"] is None
    assert any(text.startswith("TRACE_COVERAGE") for text in result["warnings"])
    with pytest.raises(ValueError, match="held-out"):
        fit({"a": [(t, 0.0, 0.0) for t in range(5)]}, [row(0, "1"), row(1, "0")])


def test_one_bin_shift_is_flagged_but_never_applied() -> None:
    simulated = [1, 3, 0, 2, 4]
    tracks: dict[str, Track] = {"tail": window_tail(300)}
    for minute, count in enumerate(simulated):
        for number in range(count):
            tracks[f"v{minute}{number}"] = east(minute * 60 + 10 + 5 * number)
    shifted = [row(minute + 1, str(count)) for minute, count in enumerate(simulated)]
    result = fit(tracks, shifted, duration_s=300)
    assert result["coverage"]["rows_outside_window"] == 1
    lag = result["lag_diagnostic"]
    assert lag["better_lag_bins"] == -1 and lag["sse_by_lag_bins"]["-1"] == 0.0
    assert lag["sse_by_lag_bins"]["0"] > 0
    flagged = [text for text in result["warnings"] if text.startswith("TEMPORAL_MISALIGNMENT")]
    assert len(flagged) == 2
    assert [item["obs_count_veh"] for item in cells(result)] == [None, 1, 3, 0, 2]
    aligned = fit(tracks, [row(m, str(c)) for m, c in enumerate(simulated)], duration_s=300)
    assert aligned["lag_diagnostic"]["better_lag_bins"] is None
    assert not any("TEMPORAL" in text for text in aligned["warnings"])
    flat: dict[str, Track] = {"tail": window_tail(300)}
    for minute in range(5):
        flat[f"f{minute}"] = east(minute * 60 + 30)
    tied = fit(flat, [row(m, "3") for m in range(5)], duration_s=300)
    assert tied["lag_diagnostic"]["sse_by_lag_bins"] == {"-1": 12.0, "0": 12.0, "1": 12.0}
    assert tied["lag_diagnostic"]["better_lag_bins"] is None


def test_split_is_stable_reported_apart_and_needs_held_out_rows() -> None:
    rows = [
        row(0, "1"),
        row(1, "0"),
        row(0, "4", detector="D2", x="500", split="fit"),
        row(1, "4", detector="D2", x="500", split="fit"),
    ]
    result = fit({"a": east(10), "tail": window_tail(120)}, rows)
    assert result["split"]["check"]["compared_bins"] == 2
    assert result["split"]["check"]["mean_count_error_veh"] == 0.0
    assert result["split"]["fit"]["mean_count_error_veh"] == -4.0
    with pytest.raises(ValueError, match="constant for each detector"):
        fit({"tail": window_tail(120)}, [row(0, "1"), row(1, "0", split="fit")])
    with pytest.raises(ValueError, match="held-out"):
        fit({"tail": window_tail(120)}, [row(0, "1", split="fit"), row(1, "0", split="fit")])
    with pytest.raises(ValueError, match="held-out"):
        fit(
            {"tail": window_tail(120)},
            [row(0, quality="missing"), row(1, "0", detector="D2", split="fit")],
        )


def test_result_is_json_safe_deterministic_and_private() -> None:
    tracks = {"secret-vehicle-77": east(10), "tail": window_tail(120)}
    rows = [row(0, "1", "10"), row(1, "0")]
    source = "sumo_fcd(/home/someone/private-trail.xml)"
    arguments: dict[str, Any] = {
        "wall_clock_start_utc": START,
        "duration_s": 120,
        "epsg": 27700,
        "penetration": 1.0,
        "gate_width_m": 10.0,
        "source_class": "simulated",
    }
    first = detector_fit(trace(tracks, source), csv_bytes(rows), **arguments)
    second = detector_fit(trace(tracks, source), csv_bytes(rows), **arguments)
    text = json.dumps(first, allow_nan=False, sort_keys=True)
    assert first == second and len(first["digest"]) == 64
    assert "secret-vehicle" not in text and "private-trail" not in text and "/home" not in text
    assert first["evidence"] == "DESCRIPTIVE_FIT"
    assert first["assumptions"]["thresholds"].startswith("none")
    for key in ("rows", "detectors", "warnings", "method", "split", "assumptions"):
        assert key in first


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"penetration": "unknown"}, "penetration is unknown"),
        ({"penetration": 0.0}, "penetration"),
        ({"penetration": float("nan")}, "finite"),
        ({"penetration": True}, "number"),
        ({"source_class": "observed"}, "simulated mobility only"),
        ({"source_class": "measured"}, "simulated mobility only"),
        ({"gate_width_m": -1.0}, "gate_width_m"),
        ({"epsg": 4326}, "projected"),
        ({"epsg": 3857}, "web-map"),
        ({"epsg": 2054}, "easting"),
        ({"epsg": 32630}, "area of use"),
        ({"penetration": 1.01}, "penetration"),
        ({"epsg": 99}, "EPSG"),
        ({"duration_s": 90}, "whole number of observation bins"),
        ({"duration_s": 0}, "duration_s"),
        ({"wall_clock_start_utc": "2026-01-05T08:00:00+00:00"}, "UTC"),
        ({"wall_clock_start_utc": "2026-02-30T08:00:00Z"}, "valid"),
    ],
)
def test_invalid_arguments_raise_value_error(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        fit({"tail": window_tail(120)}, [row(0, "1"), row(1, "0")], **overrides)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([row(0, "1"), row(1, "0", bin_s=120)], "one bin_s"),
        ([row(0, "1"), row(0, "2")], "repeats"),
        ([row(0, "1"), row(1, "0", x="101")], "constant"),
        ([row(0, "1.5")], "whole count_veh"),
        ([row(0, "-1")], "whole count_veh"),
        ([row(0, "1", "inf")], "mean_speed_mps"),
        ([row(0, "1", quality="ok")], "quality"),
        ([row(0, "1", split="test")], "split"),
        ([row(0, "1", heading="360")], "below 360"),
        ([row(0, "1", detector="bad id")], "detector_id"),
        ([row(0, "1").replace("08:00:00Z", "08:00:30Z")], "not aligned"),
        ([row(0, "1").replace("Z,", ",")], "UTC"),
        ([row(0, "1") + ",extra"], "fields"),
    ],
)
def test_invalid_observations_raise_without_echoing_rows(rows: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message) as caught:
        fit({"tail": window_tail(120)}, rows)
    assert "08:00:" not in str(caught.value)


def test_invalid_observation_bytes_raise_value_error() -> None:
    arguments: dict[str, Any] = {
        "wall_clock_start_utc": START,
        "duration_s": 120,
        "epsg": 27700,
        "penetration": 1.0,
        "gate_width_m": 10.0,
        "source_class": "synthetic",
    }
    mobility = trace({"tail": window_tail(120)})
    for payload, message in [
        (b"", "empty"),
        (b"\xff\xfe", "UTF-8"),
        (b"a,b\n", "header"),
        ((HEADER + "\n").encode(), "no data rows"),
        ((HEADER + '\n"D1,1\n').encode(), "well-formed"),
    ]:
        with pytest.raises(ValueError, match=message):
            detector_fit(mobility, payload, **arguments)


def test_segment_by_detector_work_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detectors, "MAX_SEGMENT_GATE_CHECKS", 100)
    with pytest.raises(ValueError, match="exceeds the bound"):
        fit({"tail": window_tail(120)}, [row(0, "1"), row(1, "0")])


def test_coverage_excludes_terminal_holds_whole_fleet_gaps_and_singletons() -> None:
    # Two genuine sampling spans, a one-minute gap, and one final hold.
    first = window_tail(60)
    last = [(t + 120, x, y) for t, x, y in window_tail(60)]
    result = fit({"a": [*first, *last]}, [row(m, "0") for m in range(4)], duration_s=240)
    assert [r["sim_crossings"] for r in cells(result)] == [0, None, 0, None]
    assert result["split"]["check"]["compared_bins"] == 2
    with pytest.raises(ValueError, match="held-out"):
        fit({"a": [(0, 1.0, 1.0)]}, [row(0, "0", bin_s=1)], duration_s=1)
    # Different vehicles can provide successive contiguous segments.
    joined = fit({"a": window_tail(30), "b": window_tail(60)[30:]}, [row(0, "0")], duration_s=60)
    assert cells(joined)[0]["compared"]


def test_lag_ties_are_explicit_and_check_does_not_pool_fit_detectors() -> None:
    tracks = {"a": east(10), "b": east(140), "background": window_tail(180)}
    rows = [row(m, str(n)) for m, n in enumerate((0, 1, 0))]
    # Fit has an unambiguous preference for the preceding simulated bin.
    tracks["c"] = east(10, line_x=200.0)
    rows += [row(m, str(n), detector="D2", x="200", split="fit") for m, n in enumerate((0, 1, 0))]
    result = fit(tracks, rows, duration_s=180)
    check = result["lag_diagnostic"]
    assert check["ambiguous"] and check["better_lag_bins"] is None
    assert check["pairs"] == 1
    assert result["fit_lag_diagnostic"]["better_lag_bins"] == -1
    assert any("both adjacent" in warning for warning in result["warnings"])
