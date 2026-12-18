"""Train versus held-out evaluation checks and content-only trace identity."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from traffictwin.env.holdout import (
    HOLDOUT_LIMITATIONS,
    TrainingManifest,
    artifact_file_sha256,
    build_training_manifest,
    check_holdout,
    mobility_content_sha256,
    trace_identity,
)
from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import MobilityTrace

ARTIFACT = "a" * 64
OTHER_ARTIFACT = "b" * 64
SCENARIO = "c" * 64
SECOND = 1_000_000


def grid(seed: int, duration_s: int = 300) -> MobilityTrace:
    return grid_mobility(
        vehicles=12, blocks=4, spacing_m=200, speed_m_s=10, duration_s=duration_s, seed=seed
    )


def renamed(trace: MobilityTrace, source: str, prefix: str) -> MobilityTrace:
    names = {vehicle: f"{prefix}{number}" for number, vehicle in enumerate(trace.vehicles)}
    return MobilityTrace(
        source,
        trace.step_us,
        {names[v]: trace.times_us[v] for v in trace.vehicles},
        {names[v]: trace.xs_m[v] for v in trace.vehicles},
        {names[v]: trace.ys_m[v] for v in trace.vehicles},
    )


def window(trace: MobilityTrace, start_s: int, end_s: int) -> MobilityTrace:
    """Cut a time window and shift it to zero, as loading a shorter FCD file would."""

    times: dict[str, tuple[int, ...]] = {}
    xs: dict[str, tuple[float, ...]] = {}
    ys: dict[str, tuple[float, ...]] = {}
    for vehicle in trace.vehicles:
        keep = [
            index
            for index, time_us in enumerate(trace.times_us[vehicle])
            if start_s * SECOND <= time_us < end_s * SECOND
        ]
        if keep:
            name = f"cut-{vehicle}"
            times[name] = tuple(trace.times_us[vehicle][i] - start_s * SECOND for i in keep)
            xs[name] = tuple(trace.xs_m[vehicle][i] for i in keep)
            ys[name] = tuple(trace.ys_m[vehicle][i] for i in keep)
    return MobilityTrace("sumo_fcd(window.xml)", trace.step_us, times, xs, ys)


def manifest(**overrides: object) -> TrainingManifest:
    arguments: dict[str, Any] = {
        "policy_name": "learned",
        "artifact_sha256": ARTIFACT,
        "scenario_fingerprints": [SCENARIO],
        "training_traces": [grid(1), grid(2), grid(3)],
        "training_workload_seeds": [0, 1, 2],
        "tuning_traces": [],
        "tuning_workload_seeds": [],
        "training_on_time_rates": [0.9, 0.8, 0.85],
    }
    arguments.update(overrides)
    return build_training_manifest(**arguments)


def check(
    built: TrainingManifest, traces: list[MobilityTrace], **overrides: object
) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "policy_name": "learned",
        "artifact_sha256": ARTIFACT,
        "traces": traces,
        "workload_seeds": [100, 101],
    }
    arguments.update(overrides)
    return check_holdout(built, **arguments)


def codes(report: dict[str, Any]) -> list[str]:
    return [reason["code"] for reason in report["reasons"]]


TINY = MobilityTrace(
    "fixture",
    SECOND,
    {"a": (0, SECOND), "b": (SECOND,)},
    {"a": (1.0, 2.5), "b": (-0.0,)},
    {"a": (3.0, 4.0), "b": (7.0,)},
)


# --- content identity -------------------------------------------------------------


def test_content_sha256_is_pinned_and_ignores_labels_and_vehicle_names() -> None:
    assert mobility_content_sha256(TINY) == (
        "43f247a1015e27802a74551930defa1edf6c8670e33c1521aa0d6c5e5e83b767"
    )
    copy = renamed(TINY, "sumo_fcd(other_name.xml)", "zz")
    assert mobility_content_sha256(copy) == mobility_content_sha256(TINY)
    assert copy.fingerprint() != TINY.fingerprint()
    assert trace_identity(TINY).content_sha256 == mobility_content_sha256(TINY)


@pytest.mark.parametrize(
    "changed",
    [
        MobilityTrace(
            "fixture",
            SECOND,
            {"a": (0, SECOND), "b": (SECOND,)},
            {"a": (1.0, 2.5000001), "b": (0.0,)},
            {"a": (3.0, 4.0), "b": (7.0,)},
        ),
        MobilityTrace(
            "fixture",
            SECOND,
            {"a": (0, SECOND), "b": (SECOND,)},
            {"a": (1.0, 2.5), "b": (0.0,)},
            {"a": (3.0, 4.0), "b": (7.5,)},
        ),
        MobilityTrace(
            "fixture",
            SECOND,
            {"a": (0, 2 * SECOND), "b": (SECOND,)},
            {"a": (1.0, 2.5), "b": (0.0,)},
            {"a": (3.0, 4.0), "b": (7.0,)},
        ),
        MobilityTrace(
            "fixture",
            2 * SECOND,
            {"a": (0, SECOND), "b": (SECOND,)},
            {"a": (1.0, 2.5), "b": (0.0,)},
            {"a": (3.0, 4.0), "b": (7.0,)},
        ),
        MobilityTrace("fixture", SECOND, {"a": (0, SECOND)}, {"a": (1.0, 2.5)}, {"a": (3.0, 4.0)}),
    ],
    ids=["x", "y", "time", "step", "vehicle-removed"],
)
def test_content_sha256_changes_with_any_sampled_content(changed: MobilityTrace) -> None:
    assert mobility_content_sha256(changed) != mobility_content_sha256(TINY)


def test_negative_zero_and_integer_positions_have_the_same_identity() -> None:
    same = MobilityTrace(
        "x",
        SECOND,
        {"b": (SECOND,), "a": (0, SECOND)},
        {"b": (0,), "a": (1, 2.5)},
        {"b": (7,), "a": (3, 4)},
    )
    assert mobility_content_sha256(same) == mobility_content_sha256(TINY)


def test_identical_vehicles_are_counted_as_a_multiset() -> None:
    one = MobilityTrace("x", SECOND, {"a": (0,)}, {"a": (1.0,)}, {"a": (1.0,)})
    two = MobilityTrace(
        "x", SECOND, {"a": (0,), "b": (0,)}, {"a": (1.0,), "b": (1.0,)}, {"a": (1.0,), "b": (1.0,)}
    )
    assert mobility_content_sha256(one) != mobility_content_sha256(two)


# --- manifest ---------------------------------------------------------------------


def test_manifest_round_trips_through_json_and_is_frozen() -> None:
    built = manifest()
    again = TrainingManifest.model_validate_json(built.model_dump_json())
    assert again == built
    assert built.training_traces[0].label == "synthetic_grid(seed=1)"
    with pytest.raises(ValidationError):
        built.policy_name = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("artifact_sha256", "A" * 64),
        ("artifact_sha256", "a" * 63),
        ("training_workload_seeds", [1, 1]),
        ("training_workload_seeds", [-1]),
        ("training_workload_seeds", ["1"]),
        ("training_workload_seeds", [True]),
        ("tuning_workload_seeds", [4, 4]),
        ("training_on_time_rates", [0.5, 0.5]),
        ("training_on_time_rates", [0.5, 0.5, 1.5]),
        ("training_on_time_rates", [0.5, 0.5, float("nan")]),
        ("scenario_fingerprints", []),
        ("policy_name", ""),
        ("unexpected", 1),
        ("segment_min_shared_samples", 4),
        ("segment_min_shared_fraction", 0),
        ("schema_version", "traffictwin.env.training_manifest/v0"),
    ],
)
def test_manifest_rejects_malformed_declarations(field: str, value: object) -> None:
    payload = manifest().model_dump(mode="json")
    TrainingManifest.model_validate_json(json.dumps(payload))  # the unmodified payload is valid
    payload[field] = value
    with pytest.raises(ValidationError):
        TrainingManifest.model_validate_json(json.dumps(payload))


def test_manifest_rejects_tampered_content_identity_and_duplicate_training_traces() -> None:
    payload = manifest().model_dump(mode="json")
    payload["training_traces"][0]["content_sha256"] = "0" * 64
    with pytest.raises(ValidationError, match="content_sha256 does not match"):
        TrainingManifest.model_validate_json(json.dumps(payload))
    with pytest.raises(ValidationError, match="same content twice"):
        manifest(
            training_traces=[grid(1), renamed(grid(1), "copy", "v")], training_on_time_rates=None
        )


def test_artifact_is_hashed_as_bytes_without_loading(tmp_path: Path) -> None:
    artifact = tmp_path / "policy.pkl"
    artifact.write_bytes(b"\x80\x04not-a-real-pickle")
    assert artifact_file_sha256(artifact) == hashlib.sha256(artifact.read_bytes()).hexdigest()


# --- holdout check ----------------------------------------------------------------


def test_disjoint_evaluation_passes_and_reports_a_bootstrap_gap() -> None:
    report = check(manifest(), [grid(11), grid(12), grid(13)], on_time_rates=[0.7, 0.6, 0.65])
    assert report["status"] == "NO_OVERLAP_DETECTED"
    assert report["reasons"] == [] and report["unchecked"] == []
    assert report["declared"]["tuning"] == "declared_none"
    assert report["declared"]["scenario_fingerprints_verified"] is False
    gap = report["generalisation_gap"]
    assert gap["status"] == "available"
    assert gap["unit"] == "trace"
    assert gap["training_mean_on_time_rate"] == pytest.approx(0.85)
    assert gap["evaluation_mean_on_time_rate"] == pytest.approx(0.65)
    assert gap["gap_evaluation_minus_training"] == pytest.approx(-0.2)
    lower, upper = gap["ci95"]
    assert -0.3 <= lower <= -0.2 <= upper <= -0.1
    assert report["limitations"] == list(HOLDOUT_LIMITATIONS)
    assert (
        check(manifest(), [grid(11), grid(12), grid(13)], on_time_rates=[0.7, 0.6, 0.65]) == report
    )


def test_gap_has_no_interval_for_a_single_trace_and_needs_recorded_training_rates() -> None:
    single = check(manifest(), [grid(11)], on_time_rates=[0.5])["generalisation_gap"]
    assert single["status"] == "available"
    assert single["ci95"] is None and "at least two" in single["uncertainty_note"]
    missing = check(manifest(training_on_time_rates=None), [grid(11)], on_time_rates=[0.5])
    assert missing["generalisation_gap"]["status"] == "unavailable"
    assert check(manifest(), [grid(11)])["generalisation_gap"]["status"] == "unavailable"


def test_artifact_and_policy_mismatches_are_rejected_and_gap_withheld() -> None:
    report = check(
        manifest(),
        [grid(11)],
        artifact_sha256=OTHER_ARTIFACT,
        policy_name="other",
        on_time_rates=[0.5],
    )
    assert report["status"] == "REJECTED"
    assert codes(report) == ["policy_mismatch", "artifact_mismatch"]
    assert report["generalisation_gap"]["status"] == "withheld"


def test_renamed_copy_of_a_training_trace_is_rejected() -> None:
    copy = renamed(grid(2), "sumo_fcd(fresh_name.xml)", "car-")
    report = check(manifest(), [grid(11), copy])
    assert report["status"] == "REJECTED"
    assert report["reasons"] == [
        {
            "code": "duplicate_trace_content",
            "against": "training",
            "evaluation_trace": 1,
            "reference_trace": 1,
        }
    ]


def test_tuning_traces_and_seeds_are_held_out_too() -> None:
    built = manifest(tuning_traces=[grid(20)], tuning_workload_seeds=[50])
    report = check(built, [grid(20)], workload_seeds=[50, 51])
    assert report["declared"]["tuning"] == "declared"
    assert {(r["code"], r["against"]) for r in report["reasons"]} == {
        ("shared_workload_seed", "tuning"),
        ("duplicate_trace_content", "tuning"),
    }


def test_shared_workload_seed_is_rejected() -> None:
    report = check(manifest(), [grid(11)], workload_seeds=[100, 2])
    assert report["reasons"] == [{"code": "shared_workload_seed", "against": "training", "seed": 2}]


def test_duplicate_evaluation_traces_and_seeds_are_rejected() -> None:
    report = check(
        manifest(), [grid(11), renamed(grid(11), "again", "x")], workload_seeds=[100, 100]
    )
    assert codes(report) == ["duplicate_evaluation_trace", "duplicate_evaluation_seed"]


@pytest.mark.parametrize(("start_s", "end_s"), [(100, 200), (150, 300), (200, 500)])
def test_time_shifted_windows_of_a_training_recording_are_rejected(
    start_s: int, end_s: int
) -> None:
    recording = grid(7, duration_s=600)
    built = manifest(training_traces=[window(recording, 0, 300)], training_on_time_rates=None)
    report = check(built, [window(recording, start_s, end_s)])
    assert codes(report) == ["shared_recording_segment"]
    finding = report["reasons"][0]
    assert finding["time_shift_us"] == start_s * SECOND
    assert finding["matched_fraction"] == 1.0


def test_independent_grids_do_not_count_as_shared_recordings() -> None:
    built = manifest(
        training_traces=[grid(s, 600) for s in range(1, 4)], training_on_time_rates=None
    )
    report = check(built, [grid(s, 600) for s in range(11, 14)])
    assert report["status"] == "NO_OVERLAP_DETECTED"


def test_a_few_copied_vehicles_are_noted_without_rejecting() -> None:
    training = grid(1)
    fresh = grid(11)
    copied = training.vehicles[0]
    names = list(fresh.vehicles) + ["copied"]
    mixed = MobilityTrace(
        "mixed",
        fresh.step_us,
        {**fresh.times_us, "copied": training.times_us[copied]},
        {**fresh.xs_m, "copied": training.xs_m[copied]},
        {**fresh.ys_m, "copied": training.ys_m[copied]},
    )
    assert len(names) == 13
    report = check(manifest(), [mixed])
    assert report["status"] == "NO_OVERLAP_DETECTED"
    copied_note = [note for note in report["notes"] if note["identical_vehicle_tracks"]]
    assert copied_note == [
        {
            "code": "minor_shared_vehicle_content",
            "against": "training",
            "evaluation_trace": 0,
            "reference_trace": 0,
            "time_shift_us": 0,
            "matched_vehicles": 1,
            "evaluation_vehicles": 13,
            "matched_fraction": 1 / 13,
            "identical_vehicle_tracks": 1,
        }
    ]
    assert all(note["matched_fraction"] < 0.5 for note in report["notes"])


def test_undeclared_tuning_and_short_tracks_are_reported_as_unchecked() -> None:
    built = manifest(tuning_traces=None, tuning_workload_seeds=None)
    report = check(built, [grid(11, duration_s=10)])
    assert report["status"] == "NO_OVERLAP_DETECTED"
    assert report["declared"]["tuning"] == "not_declared"
    assert len(report["unchecked"]) == 2
    assert "cannot be excluded" in report["unchecked"][0]
    assert "12 evaluation vehicle track(s)" in report["unchecked"][1]


@pytest.mark.parametrize(
    "overrides",
    [
        {"traces": []},
        {"workload_seeds": []},
        {"workload_seeds": [-1]},
        {"workload_seeds": [True]},
        {"on_time_rates": [0.5, 0.5]},
        {"on_time_rates": [1.5]},
        {"on_time_rates": [float("nan")]},
        {"on_time_rates": [True]},
        {"on_time_rates": ["0.5"]},
    ],
)
def test_malformed_evaluation_input_raises(overrides: dict[str, Any]) -> None:
    arguments: dict[str, Any] = {"traces": [grid(11)], **overrides}
    traces = arguments.pop("traces")
    with pytest.raises(ValueError):
        check(manifest(), traces, **arguments)


def test_same_positions_at_a_different_sampling_rate_are_not_a_shared_recording() -> None:
    recording = grid(7)
    slowed = MobilityTrace(
        "slowed",
        2 * SECOND,
        {v: tuple(2 * t for t in recording.times_us[v]) for v in recording.vehicles},
        dict(recording.xs_m),
        dict(recording.ys_m),
    )
    built = manifest(training_traces=[recording], training_on_time_rates=None)
    report = check(built, [slowed])
    assert report["status"] == "NO_OVERLAP_DETECTED"
    assert report["notes"] == []


# --- short tracks: whole-window matching and disclosure ---------------------------


@pytest.mark.parametrize(("start_s", "length_s"), [(0, 31), (100, 31), (150, 45), (241, 59)])
def test_short_time_shifted_windows_of_a_training_recording_are_rejected(
    start_s: int, length_s: int
) -> None:
    recording = grid(7, duration_s=600)
    built = manifest(training_traces=[window(recording, 0, 300)], training_on_time_rates=None)
    report = check(built, [window(recording, start_s, start_s + length_s)])
    assert codes(report) == ["shared_recording_segment"]
    finding = report["reasons"][0]
    assert finding["time_shift_us"] == start_s * SECOND
    assert finding["matched_fraction"] == 1.0
    assert report["generalisation_gap"]["status"] == "withheld"
    assert len(report["unchecked"]) == 1
    assert report["unchecked"][0].startswith(
        "12 evaluation vehicle track(s) have 31 to 59 samples."
    )


def test_truncated_copy_of_a_training_trace_is_rejected_at_zero_shift() -> None:
    report = check(manifest(), [window(grid(2), 0, 40)])
    assert codes(report) == ["shared_recording_segment"]
    assert report["reasons"][0]["reference_trace"] == 1
    assert report["reasons"][0]["time_shift_us"] == 0


def test_short_training_window_inside_an_evaluation_recording_is_rejected() -> None:
    recording = grid(7, duration_s=600)
    built = manifest(training_traces=[window(recording, 200, 240)], training_on_time_rates=None)
    report = check(built, [recording])
    assert codes(report) == ["shared_recording_segment"]
    assert report["reasons"][0]["time_shift_us"] == -200 * SECOND
    assert report["unchecked"] == [
        "12 reference vehicle track(s) have 31 to 59 samples. They are matched as identical "
        "whole tracks or when the whole track appears time-shifted in another track; "
        "shorter shared stretches were not checked."
    ]


def test_whole_track_matches_on_part_of_a_window_are_only_noted() -> None:
    recording = grid(7, duration_s=600)
    built = manifest(training_traces=[window(recording, 0, 300)], training_on_time_rates=None)
    copied = window(recording, 100, 140)
    fresh = window(grid(99, duration_s=600), 100, 140)
    keep = copied.vehicles[:6]
    mixed = MobilityTrace(
        "mixed",
        SECOND,
        {**{v: copied.times_us[v] for v in keep}, **{f"n{v}": fresh.times_us[v] for v in keep}},
        {**{v: copied.xs_m[v] for v in keep}, **{f"n{v}": fresh.xs_m[v] for v in keep}},
        {**{v: copied.ys_m[v] for v in keep}, **{f"n{v}": fresh.ys_m[v] for v in keep}},
    )
    report = check(built, [mixed])
    assert report["status"] == "NO_OVERLAP_DETECTED"
    [note] = report["notes"]
    assert note["code"] == "minor_shared_vehicle_content"
    assert note["time_shift_us"] == 100 * SECOND
    assert note["matched_fraction"] == 0.5


def test_windows_too_short_for_winnowing_are_disclosed_on_both_sides() -> None:
    recording = grid(7, duration_s=600)
    built = manifest(
        training_traces=[window(recording, 0, 300), window(recording, 400, 430)],
        training_on_time_rates=None,
    )
    report = check(built, [window(recording, 100, 130)])
    assert report["status"] == "NO_OVERLAP_DETECTED"
    assert report["unchecked"] == [
        "12 evaluation vehicle track(s) are shorter than 31 samples. They are matched only "
        "as identical whole tracks (same samples at the same times); time-shifted shared "
        "segments were not reliably checked.",
        "12 reference vehicle track(s) are shorter than 31 samples. They are matched only "
        "as identical whole tracks (same samples at the same times); time-shifted shared "
        "segments were not reliably checked.",
    ]


def test_independent_short_windows_are_not_rejected() -> None:
    built = manifest(
        training_traces=[grid(s, 600) for s in range(1, 4)], training_on_time_rates=None
    )
    for seed in range(11, 21):
        for start_s in (0, 37, 333):
            report = check(built, [window(grid(seed, 600), start_s, start_s + 31)])
            assert report["status"] == "NO_OVERLAP_DETECTED", (seed, start_s)
