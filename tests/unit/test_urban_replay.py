"""Saved-protocol replay: digest matching in any order and the order crosswalk.

Tiny synthetic toy traces only (software QA, no research data). No mocks of the
urban services, no network.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from typing import Any

import pytest

from traffictwin.env.study_plan import digest
from traffictwin.urban import api, replay

TOY_VEHICLE = "toy-west"


@dataclass(frozen=True)
class Study:
    day_1: bytes
    day_2: bytes
    protocol: dict[str, Any]
    raw: bytes


def _day_2() -> bytes:
    files = api.example_files()
    rows = ["vehicle_id,t_utc,x_m,y_m"] + [
        f"{TOY_VEHICLE}-{v},2026-01-06T08:00:{5 * i:02d}Z,{500_200 - 50 * i},{5_900_050 + 2 * v}"
        for i in range(5)
        for v in (0, 1)
    ]
    manifest = json.loads(files["manifest.json"])
    manifest["wall_clock_start_utc"] = "2026-01-06T08:00:00Z"
    trace, _ = api.import_local(("\n".join(rows) + "\n").encode(), json.dumps(manifest).encode())
    return trace


def _settings() -> bytes:
    settings = json.loads(api.example_files()["settings.json"])
    settings["contexts"].append(
        {"recorded_date": "2026-01-06", "day_type": "weekday", "period": "AM", "block_id": "day-2"}
    )
    return json.dumps(settings).encode()


@pytest.fixture(scope="module")
def study() -> Study:
    files = api.example_files()
    day_1, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    day_2 = _day_2()
    protocol = api.freeze_urban(
        _settings(), [day_1, day_2], files["sites.csv"], classes=files["classes.csv"]
    )
    return Study(day_1, day_2, protocol, json.dumps(protocol).encode())


def _resealed(protocol: dict[str, Any]) -> bytes:
    """An edited protocol whose self-digest is recomputed, as a careful editor would."""

    body = {name: value for name, value in protocol.items() if name != "protocol_sha256"}
    return json.dumps({**body, "protocol_sha256": digest(body)}).encode()


def _refused(protocol: bytes, traces: list[bytes]) -> str:
    with pytest.raises(ValueError) as caught:
        replay.match_protocol(protocol, traces)
    message = str(caught.value)
    assert TOY_VEHICLE not in message and "500" not in message and ".json" not in message
    return message


# -- matching ----------------------------------------------------------------------------


def test_any_upload_order_yields_the_lock_and_the_protocol_order(study: Study) -> None:
    for uploads in itertools.permutations([study.day_1, study.day_2]):
        lock, ordered = replay.match_protocol(study.raw, list(uploads))
        assert lock == study.protocol
        assert ordered == (study.day_1, study.day_2)


def test_replayed_order_runs_and_matches_a_direct_run(study: Study) -> None:
    lock, ordered = replay.match_protocol(study.raw, [study.day_2, study.day_1])
    replayed = api.run_urban(json.dumps(lock).encode(), ordered)
    direct = api.run_urban(study.raw, [study.day_1, study.day_2])
    assert replayed["report_sha256"] == direct["report_sha256"]


def test_missing_trace_names_the_unmatched_protocol_trace(study: Study) -> None:
    assert "protocol trace(s) 1" in _refused(study.raw, [study.day_2])
    assert "protocol trace(s) 2" in _refused(study.raw, [study.day_1])


def test_foreign_and_duplicate_uploads_are_refused(study: Study) -> None:
    files = api.example_files()
    manifest = json.loads(files["manifest.json"])
    moved = files["mobility.csv"].replace(b",5900050", b",5900060")
    foreign, _ = api.import_local(moved, json.dumps(manifest).encode())
    assert "Upload 3 matches no trace" in _refused(study.raw, [study.day_1, study.day_2, foreign])
    assert "Upload 2 duplicates upload 1" in _refused(study.raw, [study.day_1, study.day_1])
    assert "Upload 2 matches no trace" in _refused(study.raw, [study.day_1, foreign])


def test_modified_trace_bytes_are_refused(study: Study) -> None:
    edited = study.day_2.replace(b'"step_s":1', b'"step_s":2', 1)
    assert edited != study.day_2
    message = _refused(study.raw, [study.day_1, edited])
    assert "Upload 2 is not an unmodified processed trace" in message
    assert "is not an unmodified" in _refused(study.raw, [study.day_1, b"{not json"])


def test_stale_reimport_with_same_positions_fails_the_full_recheck(study: Study) -> None:
    files = api.example_files()
    manifest = json.loads(files["manifest.json"])
    manifest["terms_reference"] = "Different synthetic terms"
    stale, _ = api.import_local(files["mobility.csv"], json.dumps(manifest).encode())
    assert stale != study.day_1
    # Same positions, so the digests match, but the bound manifest changed.
    assert "does not reproduce" in _refused(study.raw, [stale, study.day_2])


def test_edited_protocols_are_refused(study: Study) -> None:
    edited = {**study.protocol, "run_count": study.protocol["run_count"] + 1}
    assert "digest mismatch" in _refused(json.dumps(edited).encode(), [study.day_1])
    assert "does not reproduce" in _refused(_resealed(edited), [study.day_1, study.day_2])
    stale = {**study.protocol, "software_version": "0.0.1"}
    assert "different TrafficTwin" in _refused(_resealed(stale), [study.day_1, study.day_2])
    swapped = json.loads(study.raw)
    swapped["traces"].reverse()
    assert "out of order" in _refused(_resealed(swapped), [study.day_1, study.day_2])


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"[]",
        b'{"format": "traffictwin.urban.protocol.v1", "format": "x"}',
        b'{"format": "traffictwin.urban.protocol.v1", "x": NaN}',
        b'{"format": "traffictwin.urban.report.v1", "design": {}}',
        b"\xff\xfe",
        b" " * (replay.MAX_PROTOCOL_BYTES + 1),
    ],
)
def test_malformed_or_oversized_protocols_are_refused_cleanly(raw: bytes, study: Study) -> None:
    _refused(raw, [study.day_1])


def test_trace_count_and_size_are_bounded(study: Study) -> None:
    assert "1 to 40" in _refused(study.raw, [])
    assert "1 to 40" in _refused(study.raw, [study.day_1] * 41)


# -- crosswalk, overlap and command ------------------------------------------------------


def test_crosswalk_lists_order_timing_and_short_hashes(study: Study) -> None:
    rows = replay.crosswalk(study.protocol, [2, 1])
    assert [(row["Study trace"], row["Upload"], row["Block"]) for row in rows] == [
        (1, 2, "day-1"),
        (2, 1, "day-2"),
    ]
    assert rows[1]["Recorded date"] == "2026-01-06" and rows[1]["Period"] == "AM"
    assert rows[1]["Start (UTC)"] == "2026-01-06T08:00:00Z"
    assert rows[1]["Start (local)"] == "2026-01-06T08:00:00+00:00"
    assert rows[1]["End (local)"] == "2026-01-06T08:00:20+00:00"
    assert rows[0]["Trace hash"] == study.protocol["traces"][0]["content_sha256"][:12]
    assert "Upload" not in replay.crosswalk(study.protocol)[0]
    assert replay.overlaps(study.protocol) == []


def test_crosswalk_shows_the_local_offset_and_detects_overlap(study: Study) -> None:
    protocol = json.loads(study.raw)
    protocol["design"]["settings"]["time_zone"] = "America/New_York"
    protocol["traces"][1]["start_utc"] = "2026-01-05T08:00:15Z"
    rows = replay.crosswalk(protocol)
    assert rows[0]["Start (local)"] == "2026-01-05T03:00:00-05:00"
    assert replay.overlaps(protocol) == [(1, 2)]
    protocol["traces"][1]["start_utc"] = "2026-01-05T08:00:20Z"  # Touching, not overlapping.
    assert replay.overlaps(protocol) == []


def test_crosswalk_refuses_incomplete_protocols(study: Study) -> None:
    with pytest.raises(ValueError, match="no complete trace timing"):
        replay.crosswalk({"traces": [{"trace": 1}]})
    with pytest.raises(ValueError, match="no complete trace timing"):
        replay.crosswalk(study.protocol, [1])
    with pytest.raises(ValueError, match="no complete trace timing"):
        replay.overlaps({"design": {"settings": {"duration_s": 20}}, "traces": [{}]})


def test_cli_command_lists_placeholders_in_study_order() -> None:
    command = replay.cli_command(3)
    assert command.startswith("traffictwin study run --protocol urban_protocol.json")
    positions = [command.index(f"--trace trace-{k:02d}.json") for k in (1, 2, 3)]
    assert positions == sorted(positions)
    assert command.rstrip().endswith("--output urban_report.json")
    for count in (0, 41):
        with pytest.raises(ValueError):
            replay.cli_command(count)
