"""Contract tests for cutting one recording into study windows.

Every fixture is a tiny synthetic table made here. Vehicles are named ``PLATE-…``
and the helpers assert that no such name and no coordinate reaches an error
message, the audit or the contexts. The expected UTC window starts are written
by hand, so the local-time arithmetic under test is never its own oracle.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("pyproj")

from traffictwin.env.study_plan import canonical, digest
from traffictwin.urban import api, windows
from traffictwin.urban.mobility import MobilityManifest, decode_trace, import_mobility
from traffictwin.urban.windows import WINDOW_COLUMNS, cut_windows

ZONE = "Europe/London"
ORIGIN = "2026-05-31T23:00:00Z"  # Local midnight at the start of Monday 1 June 2026 (UTC+1).
DURATION = 20
MANIFEST: dict[str, Any] = {
    **json.loads(api.example_files()["manifest.json"]),  # 1 s grid, 6 s ceiling, EPSG:32630.
    "wall_clock_start_utc": ORIGIN,
}
XY = "vehicle_id,t_utc,x_m,y_m"
# window_id, start_local, the same instant in UTC, day_type, period, block_id.
# The first two rows are deliberately not in time order.
PLAN = (
    ("mon-pm", "2026-06-01T17:00", "2026-06-01T16:00:00Z", "weekday", "PM", "day-1"),
    ("mon-am", "2026-06-01T08:00:00", "2026-06-01T07:00:00Z", "weekday", "AM", "day-1"),
    ("tue-am", "2026-06-02T08:00", "2026-06-02T07:00:00Z", "weekday", "AM", "day-2"),
    ("tue-pm", "2026-06-02T17:00", "2026-06-02T16:00:00Z", "weekday", "PM", "day-2"),
    ("wed-am", "2026-06-03T08:00", "2026-06-03T07:00:00Z", "weekday", "AM", "day-3"),
    ("wed-pm", "2026-06-03T17:00", "2026-06-03T16:00:00Z", "weekday", "PM", "day-3"),
)
Row = tuple[str, datetime, float, float]
START = PLAN[1][2]


def _at(start_utc: str, offset_s: float) -> datetime:
    return datetime.fromisoformat(start_utc) + timedelta(seconds=offset_s)


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _recording(rows: Sequence[Row], header: str = XY) -> bytes:
    lines = [
        f"{vehicle},{_stamp(moment)},{first},{second}" for vehicle, moment, first, second in rows
    ]
    return "\n".join([header, *lines, ""]).encode()


def _table(rows: Sequence[Sequence[object]], header: Sequence[str] = WINDOW_COLUMNS) -> bytes:
    return "\n".join([",".join(header), *(",".join(map(str, row)) for row in rows), ""]).encode()


def _plan(plan: Sequence[Sequence[str]] = PLAN, duration: int = DURATION) -> bytes:
    return _table([(name, local, duration, *context) for name, local, _, *context in plan])


def _manifest(**changes: object) -> bytes:
    return canonical({**MANIFEST, **changes})


def _fleet() -> list[Row]:
    """Per window: PLATE-A crosses both edges, PLATE-B stays inside. Sorted by vehicle."""

    rows: list[Row] = []
    for lane, (_, _, start, *_context) in enumerate(PLAN):
        y = 5900012.0 + 9 * lane
        rows += [("PLATE-A", _at(start, t), 500060.0 + 4 * t, y) for t in range(-10, 31, 5)]
        rows += [("PLATE-B", _at(start, t), 500150.0 - 5 * t, y + 3) for t in (2, 7, 12)]
    return sorted(rows, key=lambda row: (row[0], row[1]))


def _when(field: bytes) -> datetime:
    text = field.decode()
    if text.endswith("Z"):
        return datetime.fromisoformat(text)
    return datetime.fromtimestamp(float(text), UTC)


def _hand_cut(recording: bytes, start_utc: str, duration: int = DURATION) -> bytes:
    """What a person keeps by hand: the header and the lines in ``[start, start + duration)``."""

    header, *lines = recording.splitlines(keepends=True)
    start = datetime.fromisoformat(start_utc)
    end = start + timedelta(seconds=duration)
    return header + b"".join(
        line for line in lines if start <= _when(line.rsplit(b",", 3)[1]) < end
    )


def _by_hand(
    recording: bytes, start_utc: str, duration: int = DURATION, **changes: object
) -> tuple[bytes, dict[str, Any]]:
    """The v1 import of a hand-cut CSV under the same manifest with the window start."""

    return api.import_local(
        _hand_cut(recording, start_utc, duration),
        _manifest(wall_clock_start_utc=start_utc, **changes),
    )


def _cut(recording: bytes, plan: bytes, **changes: object) -> dict[str, bytes]:
    return cut_windows(recording, _manifest(**changes), plan, time_zone=ZONE)


def _refused(match: str, recording: bytes, plan: bytes, **changes: object) -> None:
    with pytest.raises(ValueError, match=match) as caught:
        _cut(recording, plan, **changes)
    message = str(caught.value)
    assert "PLATE" not in message and "5900" not in message and "mon-" not in message
    assert caught.value.__cause__ is None


def _leaves(value: object) -> Iterator[object]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _audit(files: dict[str, bytes]) -> dict[str, Any]:
    audit: dict[str, Any] = json.loads(files["window-audit.json"])
    counts = audit["counts"]
    assert counts["input_rows"] == counts["window_rows"] + counts["outside_rows"]
    assert counts["window_rows"] == sum(w["window_rows"] for w in audit["windows"])
    assert counts["edge_truncated_spans"] == sum(
        w["edge_truncated_spans"] for w in audit["windows"]
    )
    for entry in audit["windows"]:
        assert entry["qa"]["input_samples"] == entry["window_rows"]
    # Counts, hashes, times and labels only: no coordinate and no vehicle identifier.
    assert not any(isinstance(leaf, float) for leaf in _leaves(audit))
    assert not any(isinstance(leaf, str) and "PLATE" in leaf for leaf in _leaves(audit))
    return audit


def test_three_days_cut_like_hand_cut_csv_and_every_row_is_accounted_for() -> None:
    recording = _recording(_fleet())
    files = _cut(recording, _plan())

    numbers = [f"{index:02d}" for index in range(1, len(PLAN) + 1)]
    assert list(files) == [
        *(f"{kind}-{number}.json" for number in numbers for kind in ("trace", "qa")),
        "contexts.json",
        "window-audit.json",
    ]
    for number, (_, _, start_utc, *_context) in zip(numbers, PLAN, strict=True):
        trace, qa = _by_hand(recording, start_utc)
        assert files[f"trace-{number}.json"] == trace
        made = json.loads(files[f"trace-{number}.json"])
        assert made["artifact_sha256"] == json.loads(trace)["artifact_sha256"]
        assert made["manifest"] == {**MANIFEST, "wall_clock_start_utc": start_utc}
        assert made["source_sha256"] == hashlib.sha256(_hand_cut(recording, start_utc)).hexdigest()
        assert json.loads(files[f"qa-{number}.json"]) == qa
        assert (
            files[f"qa-{number}.json"] == (json.dumps(qa, indent=2, sort_keys=True) + "\n").encode()
        )
        assert qa["input_samples"] == 7 and qa["kept_samples"] + qa["dropped_samples"] == 7

    contexts = json.loads(files["contexts.json"])
    assert contexts == {
        "contexts": [
            {"recorded_date": local[:10], "day_type": day, "period": period, "block_id": block}
            for _, local, _, day, period, block in PLAN
        ],
        "time_zone": ZONE,
        "duration_s": DURATION,
    }

    audit = _audit(files)
    assert audit["format"] == "traffictwin.urban.window_audit.v2" and audit["private"] is True
    assert audit["counts"] == {
        "windows": 6,
        "input_rows": 72,
        "window_rows": 42,
        "outside_rows": 30,
        "edge_truncated_spans": 6,
    }
    assert audit["recording"] == {
        "format": "csv",
        "sha256": hashlib.sha256(recording).hexdigest(),
        "manifest_sha256": digest(
            MobilityManifest.model_validate(MANIFEST).model_dump(mode="json")
        ),
        "windows_sha256": hashlib.sha256(_plan()).hexdigest(),
        "origin_utc": ORIGIN,
    }
    assert audit["slices"] == {"format": "csv", "conversion": windows.CSV_CONVERSION}
    assert set(audit["definitions"]) == {
        "input_rows",
        "window_rows",
        "outside_rows",
        "edge_truncated_spans",
        "qa",
    }
    for index, (entry, (name, local, start_utc, *_context)) in enumerate(
        zip(audit["windows"], PLAN, strict=True), 1
    ):
        trace = files[f"trace-{index:02d}.json"]
        assert entry["index"] == index and entry["window_id"] == name
        assert entry["windows_row"] == index + 1
        assert (entry["trace_file"], entry["qa_file"]) == (
            f"trace-{index:02d}.json",
            f"qa-{index:02d}.json",
        )
        assert entry["start_local"] == f"{local[:16]}:00"
        assert entry["start_utc"] == start_utc
        assert entry["end_utc"] == _stamp(_at(start_utc, DURATION)).replace(".000", "")
        assert entry["context"] == contexts["contexts"][index - 1]
        assert entry["window_rows"] == 7 and entry["edge_truncated_spans"] == 1
        assert entry["trace_file_sha256"] == hashlib.sha256(trace).hexdigest()
        assert entry["source_sha256"] == json.loads(trace)["source_sha256"]
        assert entry["qa"]["vehicles"] == 2 and entry["qa"]["spans"] == 2
    # Window identifiers are private to the audit.
    for name, data in files.items():
        assert name == "window-audit.json" or not any(row[0].encode() in data for row in PLAN)

    # The cut feeds the unchanged v1 freeze. The weights stay the researcher's declaration.
    example = api.example_files()
    settings = {
        **json.loads(example["settings.json"]),
        **contexts,
        "weights": {"weekday/AM": 0.6, "weekday/PM": 0.4},
    }
    protocol = api.freeze_urban(
        canonical(settings),
        [files[f"trace-{number}.json"] for number in numbers],
        example["sites.csv"],
        classes=example["classes.csv"],
    )
    assert [trace["start_utc"] for trace in protocol["traces"]] == [row[2] for row in PLAN]
    assert protocol["evidence"] == "SIMULATED_EXPLORATORY"


def test_the_cut_does_not_depend_on_recording_row_order() -> None:
    rows = _fleet()
    forward = _cut(_recording(rows), _plan())
    backward = _cut(_recording(rows[::-1]), _plan())
    assert _audit(forward)["counts"] == _audit(backward)["counts"]
    assert forward["contexts.json"] == backward["contexts.json"]
    for index in range(1, len(PLAN) + 1):
        one = json.loads(forward[f"qa-{index:02d}.json"])
        other = json.loads(backward[f"qa-{index:02d}.json"])
        assert one["source_sha256"] != other["source_sha256"]
        assert {**one, "source_sha256": ""} == {**other, "source_sha256": ""}
        assert (
            backward[f"trace-{index:02d}.json"]
            == _by_hand(_recording(rows[::-1]), PLAN[index - 1][2])[0]
        )


def test_edges_are_truncated_and_counted_and_a_silence_stays_a_gap() -> None:
    def track(vehicle: str, lane: int, offsets: Sequence[float]) -> list[Row]:
        return [(vehicle, _at(START, t), 500060.0 + 4 * t, 5900012.0 + lane) for t in offsets]

    rows = [
        # Sampled on the half second across both edges: one run, cut twice, counted once.
        *track("PLATE-A", 0, [t + 0.5 for t in range(-1, 21)]),
        # Its earlier sample is 7 s away, beyond the 6 s ceiling, so nothing is cut.
        *track("PLATE-B", 3, [-7, 0, 1]),
        # Exactly the ceiling away is still one run, as in the v1 import: cut at the start.
        *track("PLATE-E", 12, [-6, 0, 1]),
        # Cut at the end only; the sample exactly at the end is outside.
        *track("PLATE-C", 6, [18, 19, 20]),
        # Two runs split by a 10 s silence: one cut at the start, one at the end.
        *track("PLATE-D", 9, [-2, 1, 2, 12, 16, 21]),
    ]
    recording = _recording(rows)
    files = _cut(recording, _plan(PLAN[1:2]))
    assert files["trace-01.json"] == _by_hand(recording, START)[0]

    audit = _audit(files)
    assert audit["counts"] == {
        "windows": 1,
        "input_rows": 37,
        "window_rows": 30,
        "outside_rows": 7,
        "edge_truncated_spans": 5,
    }
    assert audit["windows"][0]["qa"]["gaps"] == 1
    # No sample beyond an edge is borrowed: PLATE-A has no position at step 0 or 20,
    # and PLATE-D has none in its silence.
    trace = decode_trace(files["trace-01.json"]).trace
    spans = sorted(
        (trace.times_us[name][0] // 1_000_000, len(trace.xs_m[name])) for name in trace.vehicles
    )
    assert spans == [(0, 2), (0, 2), (1, 2), (1, 19), (12, 5), (18, 2)]


def test_adjacent_windows_share_no_row_and_overlapping_ones_are_refused() -> None:
    rows: list[Row] = [
        ("PLATE-A", _at(START, t), 500060.0 + 4 * t, 5900012.0) for t in range(0, 41, 5)
    ]
    recording = _recording(rows)
    pair = [
        ("first", "2026-06-01T08:00:00", "", "weekday", "AM", "day-1"),
        ("second", "2026-06-01T08:00:20", "", "weekday", "AM", "day-1"),
    ]
    files = _cut(recording, _plan(pair))
    assert files["trace-01.json"] == _by_hand(recording, START)[0]
    assert files["trace-02.json"] == _by_hand(recording, "2026-06-01T07:00:20Z")[0]
    audit = _audit(files)
    # The row at the shared edge is in the later window only; the one at +40 s is in neither.
    assert [w["window_rows"] for w in audit["windows"]] == [4, 4]
    assert [w["edge_truncated_spans"] for w in audit["windows"]] == [1, 1]
    assert audit["counts"]["outside_rows"] == 1

    pair[1] = ("second", "2026-06-01T08:00:19", "", "weekday", "AM", "day-1")
    _refused("rows 2 and 3 overlap in real UTC time", recording, _plan(pair))
    _refused("rows 2 and 3 overlap", recording, _plan([pair[0], ("again", *pair[0][1:])]))


def test_a_window_without_samples_or_before_the_origin_is_refused_not_filled() -> None:
    rows = _fleet()
    tuesday_am = datetime.fromisoformat(PLAN[2][2])
    silent = [row for row in rows if not 0 <= (row[1] - tuesday_am).total_seconds() < DURATION]
    _refused("windows.csv rows 4 select no recorded sample", _recording(silent), _plan())
    # A lone off-grid sample cannot make a trace, and no position is invented for it.
    lone = [*silent, ("PLATE-A", _at(PLAN[2][2], 0.5), 500060.0, 5900012.0)]
    _refused(r"windows.csv row 4 \(trace 03\): no sample falls on", _recording(lone), _plan())

    before = [("early", "2026-05-31T23:59", "", "weekday", "AM", "day-0"), *PLAN]
    _refused("row 2 starts before wall_clock_start_utc", _recording(rows), _plan(before))
    late = [*PLAN, ("late", "2026-07-02T08:00", "", "weekday", "AM", "day-9")]
    _refused("row 8 ends more than 31 days after", _recording(rows), _plan(late))
    stray: list[Row] = [*rows, ("PLATE-A", _at(ORIGIN, -1), 500060.0, 5900012.0)]
    _refused("1 samples are earlier than wall_clock_start_utc", _recording(stray), _plan())
    stray[-1] = ("PLATE-A", _at(ORIGIN, 32 * 86_400), 500060.0, 5900012.0)
    _refused("1 samples are more than 31 days after", _recording(stray), _plan())


@pytest.mark.parametrize(
    ("start_local", "reason"),
    [
        ("2026-03-29T01:00:00", "does not exist in Europe/London"),
        ("2026-03-29T01:30", "does not exist in Europe/London"),
        ("2026-03-29T01:59:59", "does not exist in Europe/London"),
        ("2026-10-25T01:00:00", "happens twice in Europe/London"),
        ("2026-10-25T01:30", "happens twice in Europe/London"),
        ("2026-10-25T01:59:59", "happens twice in Europe/London"),
    ],
)
def test_skipped_and_repeated_london_wall_times_are_refused(start_local: str, reason: str) -> None:
    plan = _plan([("window", start_local, "", "weekend", "night", "day-1")])
    _refused(
        f"row 2: start_local {reason}",
        _recording(_fleet()),
        plan,
        wall_clock_start_utc="2026-03-01T00:00:00Z",
    )


def test_wall_times_beside_a_clock_change_map_to_their_one_real_instant() -> None:
    # (start_local, the same instant in UTC) on the two London change days of 2026.
    cases = [
        ("2026-03-29T00:59:40", "2026-03-29T00:59:40Z"),
        ("2026-03-29T02:00:00", "2026-03-29T01:00:00Z"),
        ("2026-10-25T00:59:40", "2026-10-24T23:59:40Z"),
        ("2026-10-25T02:00:00", "2026-10-25T02:00:00Z"),
    ]
    for origin, pair in (("2026-03-28T00:00:00Z", cases[:2]), ("2026-10-24T00:00:00Z", cases[2:])):
        rows: list[Row] = [
            ("PLATE-A", _at(start, t), 500060.0 + 4 * t, 5900012.0 + lane)
            for lane, (_, start) in enumerate(pair)
            for t in range(0, 20, 5)
        ]
        recording = _recording(rows)
        plan = _plan(
            [(f"w{i}", local, "", "weekend", "night", "day-1") for i, (local, _) in enumerate(pair)]
        )
        files = _cut(recording, plan, wall_clock_start_utc=origin)
        audit = _audit(files)
        assert [w["start_utc"] for w in audit["windows"]] == [start for _, start in pair]
        assert audit["counts"]["outside_rows"] == 0
        for index, (local, start) in enumerate(pair, 1):
            assert files[f"trace-{index:02d}.json"] == _by_hand(recording, start)[0]
            context = json.loads(files["contexts.json"])["contexts"][index - 1]
            assert context["recorded_date"] == local[:10]

    # One hour apart on the wall clock, but the same real seconds when the clocks go forward.
    hidden = _plan(
        [
            ("a", "2026-03-29T00:59:50", "", "weekend", "night", "day-1"),
            ("b", "2026-03-29T02:00:05", "", "weekend", "night", "day-1"),
        ]
    )
    _refused(
        "rows 2 and 3 overlap in real UTC",
        recording,
        hidden,
        wall_clock_start_utc="2026-03-28T00:00:00Z",
    )


def test_a_window_crossing_midnight_cannot_make_the_next_day_a_second_block() -> None:
    late, morning = "2026-06-01T22:59:50Z", "2026-06-02T07:00:00Z"  # 23:59:50 and 08:00 local.
    rows: list[Row] = [
        ("PLATE-A", _at(start, t), 500060.0 + 4 * t, 5900012.0 + lane)
        for lane, start in enumerate((late, morning))
        for t in range(0, 20, 5)
    ]
    recording = _recording(rows)

    def plan(start_local: str, first_block: str, second_block: str) -> bytes:
        return _plan(
            [
                ("late", start_local, "", "weekday", "night", first_block),
                ("morning", "2026-06-02T08:00", "", "weekday", "AM", second_block),
            ]
        )

    _refused(
        "rows 2 and 3 put one local day in two blocks",
        recording,
        plan("2026-06-01T23:59:50", "day-1", "day-2"),
    )
    files = _cut(recording, plan("2026-06-01T23:59:50", "days-1-2", "days-1-2"))
    assert [c["recorded_date"] for c in json.loads(files["contexts.json"])["contexts"]] == [
        "2026-06-01",
        "2026-06-02",
    ]
    assert files["trace-01.json"] == _by_hand(recording, late)[0]
    # A window that ends exactly at midnight does not touch the next day.
    until_midnight = [
        ("PLATE-A", _at("2026-06-01T22:59:40Z", t), 500060.0, 5900012.0) for t in (0, 5)
    ]
    separate = _cut(
        _recording([*until_midnight, *rows[4:]]), plan("2026-06-01T23:59:40", "day-1", "day-2")
    )
    assert _audit(separate)["counts"]["window_rows"] == 6
    # The v1 rule still holds for two windows that start on one day.
    same_day = [
        ("a", "2026-06-02T08:00", "", "weekday", "AM", "day-2"),
        ("b", "2026-06-02T09:00", "", "weekday", "AM", "other"),
    ]
    _refused("rows 2 and 3 put one local day in two blocks", recording, _plan(same_day))


GOOD = ("w1", "2026-06-01T08:00", "20", "weekday", "AM", "day-1")


def _edited(position: int, value: str) -> tuple[str, ...]:
    return (*GOOD[:position], value, *GOOD[position + 1 :])


@pytest.mark.parametrize(
    ("table", "match"),
    [
        (_table([GOOD], WINDOW_COLUMNS[::-1]), "columns must be exactly window_id,start_local"),
        (_table([GOOD], (*WINDOW_COLUMNS, "weight")), "columns must be exactly"),
        (_table([]), "needs 1 to 40 windows"),
        (_table([(f"w{i}", *GOOD[1:]) for i in range(41)]), "needs 1 to 40 windows"),
        (_table([GOOD[:5]]), "row 2 needs 6 values without padding"),
        (_table([GOOD, _edited(3, " weekday")]), "row 3 needs 6 values without padding"),
        (_table([GOOD]) + b"\n", "row 3 needs 6 values"),
        (_table([GOOD, ("W1", *GOOD[1:])]), "row 3 repeats the window_id of row 2"),
        (_table([_edited(0, "../w1")]), "row 2: window_id must be an ASCII identifier"),
        (_table([_edited(0, "")]), "row 2: window_id must be"),
        (_table([_edited(0, "w" * 65)]), "row 2: window_id must be"),
        (_table([_edited(1, "2026-06-01 08:00")]), "row 2: start_local must be a real local"),
        (_table([_edited(1, "2026-06-01T08:00:00Z")]), "row 2: start_local must be"),
        (_table([_edited(1, "2026-06-01T08:00+01:00")]), "row 2: start_local must be"),
        (_table([_edited(1, "2026-06-01T08:00:00.5")]), "row 2: start_local must be"),
        (_table([_edited(1, "2026-06-01T24:00")]), "row 2: start_local must be"),
        (_table([_edited(1, "2026-02-30T08:00")]), "row 2: start_local must be"),
        (_table([_edited(1, "2026-06-01")]), "row 2: start_local must be"),
        (_table([_edited(2, "9")]), "row 2: duration_s must be whole seconds from 10 to 3600"),
        (_table([_edited(2, "3601")]), "row 2: duration_s must be"),
        (_table([_edited(2, "20.0")]), "row 2: duration_s must be"),
        (_table([_edited(2, "020")]), "row 2: duration_s must be"),
        (_table([GOOD, ("w2", "2026-06-01T09:00", "30", *GOOD[3:])]), "row 3: duration_s differs"),
        (_table([_edited(3, "week day")]), "row 2: day_type must be an ASCII identifier"),
        (_table([_edited(4, "")]), "row 2: period must be"),
        (_table([_edited(5, "day/1")]), "row 2: block_id must be"),
        (b"\xff\xfe", "must be a UTF-8 CSV"),
        (b"", "must be 1 to 256,000 bytes"),
        (b" " * 256_001, "must be 1 to 256,000 bytes"),
    ],
)
def test_the_window_table_is_strict(table: bytes, match: str) -> None:
    _refused(f"windows.csv {match}", _recording(_fleet()), table)


@pytest.mark.parametrize("time_zone", ["Mars/Olympus", "localtime", "europe/london", "", 1])
def test_the_time_zone_must_be_a_listed_iana_name(time_zone: object) -> None:
    with pytest.raises(ValueError, match="time_zone must be a known IANA name"):
        cut_windows(_recording(_fleet()), _manifest(), _plan(), time_zone=time_zone)  # type: ignore[arg-type]


def test_utc_is_a_time_zone_and_a_shared_duration_up_to_an_hour_is_kept() -> None:
    rows: list[Row] = [("PLATE-A", _at(START, t), 500060.0, 5900012.0) for t in (0, 5, 3599, 3600)]
    plan = _table([("w1", "2026-06-01T07:00", 3600, "weekday", "AM", "day-1")])
    files = cut_windows(_recording(rows), _manifest(), plan, time_zone="UTC")
    assert json.loads(files["contexts.json"])["duration_s"] == 3600
    assert json.loads(files["contexts.json"])["time_zone"] == "UTC"
    assert _audit(files)["counts"]["window_rows"] == 3
    assert files["trace-01.json"] == _by_hand(_recording(rows), START, 3600)[0]


def test_malformed_recordings_are_refused_with_the_recording_row_and_no_value() -> None:
    good = _recording(_fleet())
    lines = good.split(b"\n")

    def replaced(number: int, line: bytes) -> bytes:
        return b"\n".join([*lines[:number], line, *lines[number + 1 :]])

    plan = _plan()
    # Data row 1 lies outside every window and is still checked.
    _refused("data row 1 has 3 values", replaced(1, b"PLATE-A,2026-06-01T06:59:50Z,500020.0"), plan)
    _refused("data row 5 has 5 values", replaced(5, lines[5] + b",1"), plan)
    _refused(
        "vehicle_id on data row 2 is empty", replaced(2, b"," + lines[2].split(b",", 1)[1]), plan
    )
    _refused(
        "t_utc on data row 3 must be UTC text",
        replaced(3, lines[3].replace(b"Z,", b"+00:00,")),
        plan,
    )
    _refused(
        "x_m and y_m on data row 4 must be finite",
        replaced(4, lines[4].rsplit(b",", 1)[0] + b",nan"),
        plan,
    )
    _refused("data row 73 has 0 values", good + b"\n", plan)
    _refused(
        "mixes ISO text and epoch", replaced(1, b"PLATE-A,1780297190,500020.0,5900012.0"), plan
    )
    _refused(
        "1 samples have x_m or y_m outside",
        replaced(1, lines[1].rsplit(b",", 1)[0] + b",1e9"),
        plan,
    )
    _refused(
        "columns must be exactly vehicle_id,t_utc,x_m,y_m",
        good.replace(b"x_m,y_m", b"lon,lat"),
        plan,
    )
    _refused("columns must be exactly vehicle_id,t_utc,lon,lat", good, plan, coordinates="lonlat")
    _refused("CSV input cannot be parsed at line 2", replaced(1, b'"PLATE-A"x,1,2,3'), plan)
    _refused("not UTF-8 text; pass parquet=True", b"\xff" + good, plan)
    _refused("header but no data rows", XY.encode() + b"\n", plan)
    _refused("position input must be 1 to 64,000,000 bytes", b"", plan)
    # A fault that only the v1 import can see is reported with its window.
    clash = good + b"PLATE-A,2026-06-01T07:00:00.000Z,500061.0,5900021.0\n"
    _refused(r"windows.csv row 3 \(trace 02\): 1 samples repeat a vehicle and time", clash, plan)
    far = good + b"PLATE-C,2026-06-01T07:00:00.000Z,900000.0,5900021.0\n"
    _refused(r"row 3 \(trace 02\): 1 samples lie outside the area of use", far, plan)

    for manifest, match in [
        (b"{", "manifest: Expected one finite UTF-8 JSON object"),
        (canonical({**MANIFEST, "step_s": 0}), "Check manifest step_s"),
        (
            canonical({**MANIFEST, "wall_clock_start_utc": "2026-06-01T00:00:00+01:00"}),
            "Check manifest wall_clock_start_utc",
        ),
    ]:
        with pytest.raises(ValueError, match=match):
            cut_windows(good, manifest, plan, time_zone=ZONE)


def test_csv_bytes_are_kept_for_epoch_times_crlf_a_byte_order_mark_and_quoted_ids() -> None:
    start_s = int(datetime.fromisoformat(START).timestamp())
    lines = [XY]
    for t in range(-5, 26, 5):
        lines.append(f'"PLATE,A",{start_s + t},{500060 + 4 * t},5900012')
        lines.append(f"PLATE-B,{start_s + t}.5,{500150 - 4 * t}.25,5900015.0")
    recording = b"\xef\xbb\xbf" + "\r\n".join(lines).encode()  # No final line break.
    files = _cut(recording, _plan(PLAN[1:2]))
    hand = _hand_cut(recording, START)
    assert hand.startswith(b"\xef\xbb\xbfvehicle_id") and hand.count(b"\r\n") == 9
    assert _audit(files)["windows"][0]["source_sha256"] == hashlib.sha256(hand).hexdigest()
    assert files["trace-01.json"] == _by_hand(recording, START)[0]
    assert _audit(files)["counts"] == {
        "windows": 1,
        "input_rows": 14,
        "window_rows": 8,
        "outside_rows": 6,
        "edge_truncated_spans": 2,
    }
    # The last row of the recording has no line break and is kept as it is.
    wide = _cut(recording, _plan(PLAN[1:2], duration=30))
    assert (
        json.loads(wide["trace-01.json"])["source_sha256"]
        == hashlib.sha256(_hand_cut(recording, START, 30)).hexdigest()
    )
    assert _hand_cut(recording, START, 30).endswith(b"5900015.0")


def test_lonlat_recordings_are_cut_and_projected_by_the_v1_import() -> None:
    rows: list[Row] = [
        ("PLATE-A", _at(START, t), -2.9990 + 0.00005 * t, 53.2500) for t in range(-5, 26, 5)
    ]
    recording = _recording(rows, "vehicle_id,t_utc,lon,lat")
    files = _cut(recording, _plan(PLAN[1:2]), coordinates="lonlat")
    trace, qa = _by_hand(recording, START, coordinates="lonlat")
    assert files["trace-01.json"] == trace
    assert qa["projection"]["target_crs"] == "EPSG:32630" and qa["input_samples"] == 4
    _refused(
        "1 samples have lon or lat outside",
        recording.replace(b",53.25\n", b",93.25\n", 1),
        _plan(PLAN[1:2]),
        coordinates="lonlat",
    )


def test_parquet_is_streamed_and_cut_as_the_documented_csv_without_changing_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    def table(**columns: object) -> bytes:
        sink = io.BytesIO()
        pq.write_table(pa.table(columns), sink)
        return sink.getvalue()

    rows = _fleet()
    ids = ['PLATE,"A"' if row[0] == "PLATE-A" else row[0] for row in rows]
    epochs = [row[1].timestamp() + 0.25 * (row[0] == "PLATE-B") for row in rows]
    xs, ys = [row[2] + 0.1 for row in rows], [int(row[3]) for row in rows]
    raw = table(vehicle_id=ids, t_utc=epochs, x_m=xs, y_m=ys)

    def whole_table(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the recording was read as one table")

    monkeypatch.setattr(windows, "PARQUET_BATCH_ROWS", 5)
    monkeypatch.setattr(pq.ParquetFile, "read", whole_table)
    files = cut_windows(raw, _manifest(), _plan(), time_zone=ZONE, parquet=True)
    monkeypatch.undo()

    audit = _audit(files)
    assert audit["recording"]["format"] == "parquet"
    assert audit["slices"] == {"format": "csv", "conversion": windows.PARQUET_CONVERSION}
    assert audit["counts"]["input_rows"] == 72 and audit["counts"]["window_rows"] == 42
    # The documented conversion, written here independently of the code under test.
    converted = "".join(
        [XY + "\n"]
        + [
            f'"PLATE,""A""",{epoch:.1f},{x!r},{y}\n'
            if "," in name
            else f"{name},{epoch:.2f},{x!r},{y}\n"
            for name, epoch, x, y in zip(ids, epochs, xs, ys, strict=True)
        ]
    ).encode()
    as_csv = cut_windows(converted, _manifest(), _plan(), time_zone=ZONE)
    for index, (_, _, start_utc, *_context) in enumerate(PLAN, 1):
        name = f"trace-{index:02d}.json"
        assert files[name] == as_csv[name] == _by_hand(converted, start_utc)[0]
        # The same rows cut by hand as Parquet give the same positions under v1.
        start = datetime.fromisoformat(start_utc).timestamp()
        keep = [i for i, epoch in enumerate(epochs) if start <= epoch < start + DURATION]
        part = table(
            vehicle_id=[ids[i] for i in keep],
            t_utc=[epochs[i] for i in keep],
            x_m=[xs[i] for i in keep],
            y_m=[ys[i] for i in keep],
        )
        v1 = import_mobility(
            part,
            MobilityManifest.model_validate({**MANIFEST, "wall_clock_start_utc": start_utc}),
            parquet=True,
        )
        qa = json.loads(files[f"qa-{index:02d}.json"])
        assert {**qa, "source_sha256": ""} == {**v1.qa, "source_sha256": ""}

    # Typed UTC timestamps and whole-number identifiers keep their instants and names.
    stamps = pa.array([row[1] for row in rows], type=pa.timestamp("ms", tz="UTC"))
    codes = [7 if row[0] == "PLATE-A" else 8 for row in rows]
    typed = table(vehicle_id=codes, t_utc=stamps, x_m=[row[2] for row in rows], y_m=ys)
    stamped = cut_windows(typed, _manifest(), _plan(), time_zone=ZONE, parquet=True)
    plain = cut_windows(_recording(rows), _manifest(), _plan(), time_zone=ZONE)
    for index in range(1, len(PLAN) + 1):
        one = json.loads(stamped[f"qa-{index:02d}.json"])
        other = json.loads(plain[f"qa-{index:02d}.json"])
        assert one["trace_sha256"] == other["trace_sha256"]

    def refused(match: str, data: bytes, parquet: bool = True) -> None:
        with pytest.raises(ValueError, match=match) as caught:
            cut_windows(data, _manifest(), _plan(), time_zone=ZONE, parquet=parquet)
        assert "PLATE" not in str(caught.value)

    refused("columns must be exactly", table(vehicle_id=ids, t_utc=epochs, y_m=ys, x_m=xs))
    naive = pa.array([row[1].replace(tzinfo=None) for row in rows], type=pa.timestamp("us"))
    refused("column t_utc", table(vehicle_id=ids, t_utc=naive, x_m=xs, y_m=ys))
    refused("column x_m", table(vehicle_id=ids, t_utc=epochs, x_m=[str(x) for x in xs], y_m=ys))
    holes = [None, *xs[1:]]
    refused(
        "x_m and y_m on data row 1 must", table(vehicle_id=ids, t_utc=epochs, x_m=holes, y_m=ys)
    )
    nanos = pa.array([1_780_297_200_000_000_001] * len(rows), type=pa.timestamp("ns", tz="UTC"))
    refused("cannot be read", table(vehicle_id=ids, t_utc=nanos, x_m=xs, y_m=ys))
    refused("Parquet input cannot be read", _recording(rows))
    refused("pass parquet=True", raw, parquet=False)
    with monkeypatch.context() as patch:
        patch.setattr(windows, "MAX_INPUT_SAMPLES", 71)
        refused("Parquet input exceeds 71 rows", raw)
    # Repetitive columns are small as Parquet and large as CSV: the cut text is bounded too.
    count = 400
    dense = table(
        vehicle_id=["PLATE-" + "A" * 200] * count,
        t_utc=[datetime.fromisoformat(START).timestamp()] * count,
        x_m=[500060.0] * count,
        y_m=[5900012.0] * count,
    )
    assert len(dense) < 200 * count
    monkeypatch.setattr(windows, "MAX_RAW_BYTES", len(dense))
    refused("windows hold more than", dense)


def test_inputs_and_outputs_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    recording, plan = _recording(_fleet()), _plan()
    assert windows.MAX_RAW_BYTES == 64_000_000 and windows.MAX_INPUT_SAMPLES == 1_000_000
    assert windows.MAX_TRACE_BYTES == 128_000_000 and windows.MAX_WINDOWS == 40
    assert windows.MAX_OUTPUT_BYTES == 130_000_000
    size = sum(map(len, _cut(recording, plan).values()))
    traces = sum(len(data) for name, data in _cut(recording, plan).items() if name[:5] == "trace")

    for name, value, match in [
        ("MAX_RAW_BYTES", len(recording) - 1, "position input must be 1 to"),
        ("MAX_INPUT_SAMPLES", 71, "position input has more than 71 rows"),
        ("MAX_TRACE_BYTES", traces - 1, "encoded traces exceed"),
        ("MAX_OUTPUT_BYTES", size - 1, "cut exceeds"),
    ]:
        with monkeypatch.context() as patch:
            patch.setattr(windows, name, value)
            with pytest.raises(ValueError, match=match):
                _cut(recording, plan)
    with monkeypatch.context() as patch:
        patch.setattr(windows, "MAX_TRACE_BYTES", traces)
        patch.setattr(windows, "MAX_OUTPUT_BYTES", size)
        assert sum(map(len, _cut(recording, plan).values())) == size

    for arguments in [
        ("text", _manifest(), plan),
        (recording, "text", plan),
        (recording, _manifest(), "x"),
    ]:
        with pytest.raises(ValueError, match="bytes"):
            cut_windows(*arguments, time_zone=ZONE)  # type: ignore[arg-type]


def _parquet(**columns: object) -> bytes:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    sink = io.BytesIO()
    pq.write_table(pa.table(columns), sink)
    return sink.getvalue()


def test_the_cut_text_cap_counts_utf8_bytes_with_the_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two-byte characters: a cap in characters would admit nearly twice the bytes.
    # Repeated rows keep the Parquet file far smaller than its CSV text.
    name, start, count = "PLATE-" + "é" * 100, datetime.fromisoformat(START).timestamp(), 200
    raw = _parquet(
        vehicle_id=[name] * count,
        t_utc=[start] * count,
        x_m=[500060.0] * count,
        y_m=[5900012.0] * count,
    )
    converted = (XY + "\n").encode() + f"{name},{start:.1f},500060.0,5900012.0\n".encode() * count
    characters = len(converted.decode())
    assert len(raw) < characters == len(converted) - 100 * count
    plan = _plan(PLAN[1:2])
    for cap, accepted in [(len(converted), True), (len(converted) - 1, False), (characters, False)]:
        monkeypatch.setattr(windows, "MAX_RAW_BYTES", cap)
        if accepted:
            files = cut_windows(raw, _manifest(), plan, time_zone=ZONE, parquet=True)
            assert files["trace-01.json"] == _by_hand(converted, PLAN[1][2])[0]
        else:
            with pytest.raises(ValueError, match="windows hold more than") as caught:
                cut_windows(raw, _manifest(), plan, time_zone=ZONE, parquet=True)
            assert "PLATE" not in str(caught.value)

    # A CSV cut is part of the recording's own bytes, so a full-size CSV still fits.
    rows = [("PLATE-éé", _at(START, step), 500060.0 + step, 5900012.0) for step in range(5)]
    recording = b"\xef\xbb\xbf" + _recording(rows)
    monkeypatch.setattr(windows, "MAX_RAW_BYTES", len(recording))
    capped = _cut(recording, plan)
    monkeypatch.undo()
    assert capped == _cut(recording, plan)


def test_a_negative_zero_float_epoch_is_1970_as_in_the_v1_parquet_import() -> None:
    origin = "1970-01-01T00:00:00Z"
    plan = _table([("epoch", "1970-01-01T00:00", DURATION, "weekday", "AM", "day-1")])
    columns = {"x_m": [500060.0, 500064.0, 500068.0], "y_m": [5900012.0] * 3}
    raw = _parquet(vehicle_id=["PLATE-A"] * 3, t_utc=[-0.0, 1.0, 2.0], **columns)
    files = cut_windows(
        raw, _manifest(wall_clock_start_utc=origin), plan, time_zone="UTC", parquet=True
    )
    v1 = import_mobility(
        raw,
        MobilityManifest.model_validate({**MANIFEST, "wall_clock_start_utc": origin}),
        parquet=True,
    )
    qa = json.loads(files["qa-01.json"])
    assert qa["input_samples"] == 3 and qa["trace_sha256"] == v1.qa["trace_sha256"]
    # The documented conversion writes the sample at 1970 as 0.0, never as -0.0.
    converted = (XY + "\n").encode() + b"".join(
        f"PLATE-A,{epoch},{x},5900012.0\n".encode()
        for epoch, x in zip(["0.0", "1.0", "2.0"], columns["x_m"], strict=True)
    )
    assert files["trace-01.json"] == _by_hand(converted, origin)[0]


def test_a_nul_in_a_vehicle_id_is_handled_alike_inside_and_outside_windows() -> None:
    start = datetime.fromisoformat(START).timestamp()
    # A bare NUL, and a NUL in an identifier that the conversion must quote.
    names = ["PLATE-A", "PLATE-A", "PLATE\x00B", "PLATE\x00B,"]
    xs = [500060.0, 500064.0, 500070.0, 500072.0]
    for offset, inside in [(1.0, True), (100.0, False)]:
        epochs = [start + 3, start + 4, start + offset, start + offset + 1]
        raw = _parquet(vehicle_id=names, t_utc=epochs, x_m=xs, y_m=[5900012.0] * 4)
        files = cut_windows(raw, _manifest(), _plan(PLAN[1:2]), time_zone=ZONE, parquet=True)
        assert _audit(files)["counts"]["outside_rows"] == (0 if inside else 2)
        assert not any(b"\x00" in data for data in files.values())
        keep = range(4 if inside else 2)
        part = _parquet(
            vehicle_id=[names[i] for i in keep],
            t_utc=[epochs[i] for i in keep],
            x_m=[xs[i] for i in keep],
            y_m=[5900012.0] * len(keep),
        )
        v1 = import_mobility(
            part,
            MobilityManifest.model_validate({**MANIFEST, "wall_clock_start_utc": PLAN[1][2]}),
            parquet=True,
        )
        qa = json.loads(files["qa-01.json"])
        assert {**qa, "source_sha256": ""} == {**v1.qa, "source_sha256": ""}
