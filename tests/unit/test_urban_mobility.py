"""Contract tests for the urban mobility importer on small first-party fixtures.

Every input vehicle is named ``PLATE-…`` and the refusal helpers assert that no
such name, coordinate or sample time reaches an error message.
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("pyproj")

from traffictwin.env.holdout import mobility_content_sha256
from traffictwin.env.model import MICROSECONDS, MobilityTrace, Rsu
from traffictwin.env.scenarios import scenario_from_mobility
from traffictwin.env.simulator import generate_tasks
from traffictwin.env.study_plan import StudyPlan, canonical, digest, freeze_study, read_record
from traffictwin.urban import mobility
from traffictwin.urban.mobility import (
    LIMITATIONS,
    ImportedTrace,
    MobilityManifest,
    decode_trace,
    encode_trace,
    import_mobility,
)

START = "2026-01-31T08:00:00Z"
START_S = int(datetime(2026, 1, 31, 8, tzinfo=UTC).timestamp())
BASE: dict[str, Any] = {
    "source_class": "observed",
    "fleet_population": "fixture taxis licensed in the test city",
    "penetration": 0.25,
    "terms_reference": "first-party fixture, no licence needed",
    "wall_clock_start_utc": START,
    "gap_ceiling_s": 60,
    "speed_flag_mps": 40.0,
    "step_s": 1,
    "epsg": 27700,
    "coordinates": "xy",
}
XY = "vehicle_id,t_utc,x_m,y_m"
LONLAT = "vehicle_id,t_utc,lon,lat"
Row = tuple[str, float, float, float]


def _manifest(**changes: object) -> MobilityManifest:
    return MobilityManifest.model_validate({**BASE, **changes})


def _csv(rows: Sequence[Row], header: str = XY) -> bytes:
    """Rows are vehicle, seconds after the start, then the two coordinates."""

    lines = [
        f"{vehicle},{START_S + offset},{first},{second}" for vehicle, offset, first, second in rows
    ]
    return "\n".join([header, *lines, ""]).encode()


def _refused(raw: bytes, match: str, *, parquet: bool = False, **changes: object) -> None:
    with pytest.raises(ValueError, match=match) as caught:
        import_mobility(raw, _manifest(**changes), parquet=parquet)
    _private(caught.value)


def _private(error: BaseException) -> None:
    message = str(error)
    assert "PLATE" not in message and "4321" not in message and str(START_S)[:6] not in message
    assert error.__cause__ is None


def _reseal(data: dict[str, Any]) -> bytes:
    """Recompute the fingerprint, as someone editing an artifact by hand could."""

    body = {key: value for key, value in data.items() if key != "artifact_sha256"}
    return canonical({**body, "artifact_sha256": digest(body)})


# The first vehicle is silent for 120 s; the second is sampled off the grid.
TWO_VEHICLES: list[Row] = [
    *(("PLATE-A", t, 4321.0 + 5 * t, 900.0) for t in (*range(11), *range(130, 141))),
    ("PLATE-B", 0.5, 10.0, 0.0),
    ("PLATE-B", 2.5, 30.0, 8.0),
]


def test_manifest_is_strict_frozen_and_only_the_format_has_a_default() -> None:
    manifest = _manifest()
    assert manifest.format == "traffictwin.mobility.v1"
    assert _manifest(penetration="unknown").penetration == "unknown"
    assert _manifest(penetration=1).penetration == 1.0
    assert read_record(MobilityManifest, canonical(manifest.model_dump(mode="json"))) == manifest
    for name in BASE:
        with pytest.raises(ValueError, match=name):
            MobilityManifest.model_validate({key: BASE[key] for key in BASE if key != name})
    with pytest.raises(ValueError, match="Extra inputs"):
        _manifest(note="x")
    with pytest.raises(ValueError, match="frozen"):
        manifest.step_s = 5  # type: ignore[misc]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("format", "traffictwin.mobility.v2"),
        ("source_class", "live"),
        ("fleet_population", ""),
        ("fleet_population", " padded"),
        ("terms_reference", "two\nlines"),
        ("penetration", 0),
        ("penetration", 1.01),
        ("penetration", True),
        ("penetration", "all"),
        ("wall_clock_start_utc", "2026-01-31T08:00:00+00:00"),
        ("wall_clock_start_utc", "2026-01-31 08:00:00Z"),
        ("wall_clock_start_utc", "2026-01-31T08:00:00.5Z"),
        ("wall_clock_start_utc", "2026-02-30T08:00:00Z"),
        ("wall_clock_start_utc", "1969-12-31T23:59:59Z"),
        ("wall_clock_start_utc", datetime(2026, 1, 31, 8, tzinfo=UTC)),
        ("gap_ceiling_s", 0),
        ("gap_ceiling_s", 60.0),
        ("speed_flag_mps", 0),
        ("speed_flag_mps", float("inf")),
        ("step_s", 0),
        ("step_s", "1"),
        ("epsg", "27700"),
        ("coordinates", "latlon"),
    ],
)
def test_manifest_refuses_values_outside_the_declared_types_and_ranges(
    name: str, value: object
) -> None:
    with pytest.raises(ValueError, match=name):
        _manifest(**{name: value})


@pytest.mark.parametrize(
    ("epsg", "reason"),
    [
        (4326, "not a projected CRS"),  # geographic degrees
        (2227, "not a projected CRS"),  # US survey feet
        (7405, "not a projected CRS"),  # compound, with a height axis
        (32761, "not a projected CRS"),  # polar: no easting axis
        (2048, "not a projected CRS"),  # westing and southing
        (3857, "not ground metres"),  # web map
        (1024, "not a known coordinate reference system"),
    ],
)
def test_epsg_must_be_a_planar_easting_northing_crs_in_metres(epsg: int, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        _manifest(epsg=epsg)
    assert [_manifest(epsg=code).epsg for code in (27700, 32630, 3035)] == [27700, 32630, 3035]


def test_csv_import_interpolates_onto_the_grid_and_names_spans_without_input_ids() -> None:
    item = import_mobility(_csv(TWO_VEHICLES), _manifest())
    trace = item.trace
    assert trace.source == "urban_observed" and trace.step_us == MICROSECONDS
    assert trace.vehicles == ("span-000001", "span-000002", "span-000003")
    # PLATE-B has samples at 0.5 s and 2.5 s, so only 1 s and 2 s are on the grid.
    assert trace.times_us["span-000002"] == (1_000_000, 2_000_000)
    assert trace.xs_m["span-000002"] == (15.0, 25.0)
    assert trace.ys_m["span-000002"] == (2.0, 6.0)
    assert trace.xs_m["span-000001"] == tuple(4321.0 + 5 * t for t in range(11))
    assert trace.times_us["span-000003"][0] == 130 * MICROSECONDS
    assert item.source_sha256 == hashlib.sha256(_csv(TWO_VEHICLES)).hexdigest()
    assert item.manifest == _manifest()

    coarse = import_mobility(_csv(TWO_VEHICLES), _manifest(step_s=4)).trace
    assert coarse.step_us == 4 * MICROSECONDS
    assert coarse.times_us["span-000001"] == (0, 4_000_000, 8_000_000)
    assert coarse.xs_m["span-000001"] == (4321.0, 4341.0, 4361.0)
    assert len(coarse.vehicles) == 2  # PLATE-B reaches no 4 s grid time

    again = import_mobility(_csv(TWO_VEHICLES[::-1]), _manifest())
    spreadsheet = b"\xef\xbb\xbf" + _csv(TWO_VEHICLES).replace(b"\n", b"\r\n")
    assert import_mobility(spreadsheet, _manifest()).trace == trace
    assert again.trace == trace and again.source_sha256 != item.source_sha256


def test_a_silence_of_120_s_ends_the_span_and_no_task_arises_until_the_vehicle_returns() -> None:
    rows = TWO_VEHICLES[:22]
    site = (Rsu(rsu_id="rsu-01", x_m=4400.0, y_m=900.0),)

    def arrivals(item: ImportedTrace) -> dict[str, list[int]]:
        scenario = scenario_from_mobility(
            "urban", item.trace, site, duration_s=200, arrival_rate_per_vehicle_s=2.0
        )
        found: dict[str, list[int]] = {name: [] for name in item.trace.vehicles}
        for task in generate_tasks(scenario, seed=3):
            found[task.vehicle_id].append(task.arrival_us)
        return found

    item = import_mobility(_csv(rows), _manifest(gap_ceiling_s=119))
    trace = item.trace
    assert [trace.presence_us(name) for name in trace.vehicles] == [
        (0, 11_000_000),
        (130_000_000, 141_000_000),
    ]
    # The last position of a span is held for exactly one step, then nothing is present.
    assert trace.position("span-000001", 10_999_999) == (4371.0, 900.0)
    assert trace.position("span-000001", 11_000_000) is None
    assert all(trace.position(name, 70_000_000) is None for name in trace.vehicles)
    first, second = arrivals(item).values()
    assert len(first) > 5 and all(0 < time_us < 11_000_000 for time_us in first)
    assert len(second) > 5 and all(130_000_000 < time_us < 141_000_000 for time_us in second)
    assert item.qa["gaps"] == 1 and item.qa["interpolated_samples"] == 0

    # A ceiling of exactly 120 s is the declared choice to bridge the same silence.
    bridged = import_mobility(_csv(rows), _manifest(gap_ceiling_s=120))
    assert bridged.trace.vehicles == ("span-000001",)
    assert bridged.qa["gaps"] == 0 and bridged.qa["interpolated_samples"] == 119
    assert any(11_000_000 <= time_us < 130_000_000 for time_us in arrivals(bridged)["span-000001"])


def test_qa_accounts_for_every_sample_and_flags_speed_without_dropping() -> None:
    rows: list[Row] = [
        *TWO_VEHICLES,
        TWO_VEHICLES[3],  # an exact repeat
        TWO_VEHICLES[-1],  # another
        ("PLATE-C", 7.25, 1.0, 1.0),  # alone and between grid times
        ("PLATE-D", 20, 0.0, 0.0),
        ("PLATE-D", 22, 0.0, 80.0),  # 40 m/s: at the flag value, not over it
        ("PLATE-D", 23, 0.0, 120.01),  # just over 40 m/s
    ]
    raw = _csv(rows)
    item = import_mobility(raw, _manifest())
    qa = item.qa
    assert qa == {
        "format": "traffictwin.mobility.qa.v1",
        "input_samples": 30,
        "kept_samples": 27,
        "dropped_samples": 3,
        "dropped_duplicate_samples": 2,
        "dropped_off_grid_samples": 1,
        "gaps": 1,
        "speed_flags": 1,
        "output_samples": 28,
        "interpolated_samples": 3,
        "vehicles": 4,
        "spans": 4,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "manifest_sha256": digest(_manifest().model_dump(mode="json")),
        "trace_sha256": mobility_content_sha256(item.trace),
        "execution_trace_sha256": item.trace.fingerprint(),
        "projection": None,
        "limitations": LIMITATIONS,
    }
    assert qa["input_samples"] == qa["kept_samples"] + qa["dropped_samples"]
    assert qa["output_samples"] == sum(len(times) for times in item.trace.times_us.values())
    assert item.trace.ys_m["span-000003"] == (0.0, 40.0, 80.0, 120.01)  # flagged and kept
    assert import_mobility(raw, _manifest(speed_flag_mps=45.0)).qa["speed_flags"] == 0
    assert "PLATE" not in json.dumps(qa) and "4321" not in json.dumps(qa)


def test_conflicting_repeats_pre_start_samples_and_empty_grids_are_refused() -> None:
    conflict = [*TWO_VEHICLES, ("PLATE-A", 3, 4321.0, 900.0)]
    _refused(_csv(conflict), "1 samples repeat a vehicle and time with a different position")
    _refused(_csv([("PLATE-A", -1, 4321.0, 1.0), *TWO_VEHICLES]), "1 samples are earlier than")
    _refused(_csv(TWO_VEHICLES[-2:]), "no sample falls on the declared grid", step_s=5)
    _refused(_csv([]), "no data rows")
    late = [("PLATE-A", 1000 * START_S, 4321.0, 1.0)]  # epoch milliseconds by mistake
    _refused(_csv(late), "or epoch seconds")
    _refused(_csv([("PLATE-A", 0, 1.1e8, 4321.0)]), "1 samples have x_m or y_m outside")


def test_iso_and_epoch_times_agree_and_other_forms_are_refused() -> None:
    def iso(offset: float) -> str:
        whole = datetime.fromtimestamp(START_S + int(offset), tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
        return f"{whole}.{round(offset % 1 * 1000):03d}Z" if offset % 1 else f"{whole}Z"

    lines = [f"{vehicle},{iso(offset)},{x_m},{y_m}" for vehicle, offset, x_m, y_m in TWO_VEHICLES]
    as_iso = "\n".join([XY, *lines]).encode()
    assert import_mobility(as_iso, _manifest()).trace == (
        import_mobility(_csv(TWO_VEHICLES), _manifest()).trace
    )
    mixed = as_iso + f"\nPLATE-A,{START_S + 200},4321.0,1.0".encode()
    _refused(mixed, "mixes ISO text and epoch seconds")
    for text in (
        "2026-01-31T08:00:01",
        "2026-01-31T08:00:01+00:00",
        "2026-01-31 08:00:01Z",
        "2026-02-30T08:00:01Z",
        "2026-01-31T08:00:01.1234567Z",
        f"{START_S}.1234567",
        "1.7e9",
        "-5",
        "nan",
        "",
    ):
        _refused(f"{XY}\nPLATE-A,{text},4321.0,1.0\n".encode(), "t_utc on data row 1 must be")


@pytest.mark.parametrize(
    "text", ["nan", "inf", "1e999", "0x10", " 4321", "4321 ", "1_0", "4321m", "", "٤٣٢١"]
)
def test_coordinates_must_be_plain_finite_decimals(text: str) -> None:
    raw = f"{XY}\nPLATE-A,{START_S},1.0,2.0\nPLATE-A,{START_S + 1},{text},2.0\n".encode()
    _refused(raw, "x_m and y_m on data row 2 must be finite decimal numbers")


def test_the_table_must_have_exactly_the_declared_columns() -> None:
    body = f"\nPLATE-A,{START_S},4321.0,1.0\n"
    for header in ("vehicle_id,t_utc,y_m,x_m", XY + ",speed", "vehicle_id,t_utc,x_m", LONLAT):
        _refused((header + body + (",9" if "speed" in header else "")).encode(), "columns must be")
    _refused(body[1:].encode(), "columns must be exactly vehicle_id,t_utc,x_m,y_m")  # no header
    _refused(
        (XY + body).encode(),
        "columns must be exactly vehicle_id,t_utc,lon,lat",
        coordinates="lonlat",
    )
    _refused((XY + body + "PLATE-A,4321.0\n").encode(), "data row 2 has 2 values")
    _refused((XY + body + "\n" + body).encode(), "data row 2 has 0 values")
    _refused((XY + f"\n PLATE-A,{START_S},4321.0,1.0\n").encode(), "vehicle_id on data row 1")
    _refused((XY + f'\n"PLATE-A,{START_S},4321.0,1.0\n').encode(), "cannot be parsed at line")
    _refused(XY.encode() + b"\nPLATE-\xff,1,2,3\n", "not UTF-8 text")
    for raw in (b"", "not bytes"):
        with pytest.raises(ValueError, match="must be 1 to"):
            import_mobility(raw, _manifest())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must be a MobilityManifest"):
        import_mobility(_csv(TWO_VEHICLES), BASE)  # type: ignore[arg-type]


def test_lonlat_is_projected_from_epsg_4326_with_a_recorded_local_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pyproj

    points = [(-2.2426, 53.4808), (-2.2400, 53.4821)]
    rows: list[Row] = [("PLATE-A", index, lon, lat) for index, (lon, lat) in enumerate(points)]
    item = import_mobility(_csv(rows, LONLAT), _manifest(coordinates="lonlat"))
    reference = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:27700", always_xy=True)
    for index, (lon, lat) in enumerate(points):
        x_m, y_m = reference.transform(lon, lat)
        assert item.trace.xs_m["span-000001"][index] == pytest.approx(x_m, abs=5)
        assert item.trace.ys_m["span-000001"][index] == pytest.approx(y_m, abs=5)
    projection = item.qa["projection"]
    assert projection["source_crs"] == "EPSG:4326" and projection["target_crs"] == "EPSG:27700"
    assert "British National Grid" in projection["operation"]
    assert projection["proj_version"] == pyproj.proj_version_str
    assert decode_trace(encode_trace(item)) == item
    utm = import_mobility(_csv(rows, LONLAT), _manifest(coordinates="lonlat", epsg=32630))
    assert utm.trace.xs_m["span-000001"][0] == pytest.approx(550262.512, abs=0.01)

    swapped: list[Row] = [(vehicle, offset, lat, lon) for vehicle, offset, lon, lat in rows]
    _refused(_csv(swapped, LONLAT), "2 samples lie outside the area of use", coordinates="lonlat")
    paris: list[Row] = [*rows, ("PLATE-A", 5, 2.35, 48.85)]
    _refused(_csv(paris, LONLAT), "1 samples lie outside the area of use", coordinates="lonlat")
    _refused(_csv([("PLATE-A", 0, 181.0, 53.4)], LONLAT), "outside ±180", coordinates="lonlat")
    monkeypatch.setattr("pyproj.network.is_network_enabled", lambda: True)
    _refused(_csv(rows, LONLAT), "PROJ_NETWORK=OFF", coordinates="lonlat")


# Manchester city centre, as British National Grid and as UTM zone 30N metres.
CITY_BNG = (383_000.0, 398_000.0)
CITY_UTM = (553_000.0, 5_925_000.0)


def _xy_rows(*points: tuple[float, float]) -> list[Row]:
    return [("PLATE-A", index, x_m, y_m) for index, (x_m, y_m) in enumerate(points)]


def _refused_quietly(raw: bytes, match: str, **changes: object) -> None:
    with pytest.raises(ValueError, match=match) as caught:
        import_mobility(raw, _manifest(**changes))
    _private(caught.value)
    assert not any(str(int(value))[:4] in str(caught.value) for value in (*CITY_BNG, *CITY_UTM))


def test_declared_xy_positions_must_lie_in_the_area_of_use_of_the_epsg() -> None:
    # The British National Grid false origin is real ground off the Isles of Scilly.
    near_zero = import_mobility(_csv(_xy_rows((0.0, 0.0), (10.0, -500.0))), _manifest())
    assert near_zero.trace.xs_m["span-000001"] == (0.0, 10.0)
    assert decode_trace(encode_trace(near_zero)) == near_zero
    city = import_mobility(_csv(_xy_rows(CITY_BNG)), _manifest())
    assert city.trace.ys_m["span-000001"] == (CITY_BNG[1],)
    utm = import_mobility(_csv(_xy_rows(CITY_UTM)), _manifest(epsg=32630))
    assert decode_trace(encode_trace(utm)) == utm

    swapped_utm = _csv(_xy_rows(CITY_UTM, CITY_UTM[::-1]))
    _refused_quietly(swapped_utm, "1 samples lie outside the area of use of EPSG:32630", epsg=32630)
    # UTM metres declared as national grid, and national grid metres far off the area.
    _refused_quietly(_csv(_xy_rows(CITY_UTM)), "1 samples lie outside .* EPSG:27700")
    aberdeen_swapped = (806_000.0, 394_000.0)
    _refused_quietly(_csv(_xy_rows(CITY_BNG, aberdeen_swapped)), "1 samples lie outside")
    _refused_quietly(_csv(_xy_rows((0.0, -2000.0), (-9e7, 9e7))), "2 samples lie outside")
    # An off-grid sample is checked too, although no grid position uses it.
    off_grid = [*_xy_rows(CITY_BNG), ("PLATE-B", 0.5, *CITY_UTM)]
    _refused_quietly(_csv(off_grid), "1 samples lie outside")


def test_area_check_runs_offline_in_bounded_chunks_before_any_transform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from traffictwin.urban import spatial

    monkeypatch.setattr(spatial, "_AREA_CHUNK", 2)
    points = [CITY_BNG, (0.0, -2000.0), CITY_BNG, (806_000.0, 394_000.0), CITY_BNG]
    with pytest.raises(ValueError, match="2 samples lie outside"):
        import_mobility(_csv(_xy_rows(*points)), _manifest(gap_ceiling_s=86_400))
    assert spatial.count_outside_area(27700, [p[0] for p in points], [p[1] for p in points]) == 2
    transformers: list[int] = []
    real = spatial._crs

    def counted(epsg: int) -> spatial._Crs:
        transformers.append(epsg)
        return real(epsg)

    monkeypatch.setattr(spatial, "_crs", counted)
    spatial.count_outside_area(27700, [CITY_BNG[0]] * 9, [CITY_BNG[1]] * 9)
    assert transformers == [27700]  # one pair of transformers per call, not per point

    monkeypatch.setattr("pyproj.network.is_network_enabled", lambda: True)
    monkeypatch.setattr(mobility, "count_outside_area", lambda *_, **__: pytest.fail("used"))
    _refused(_csv(_xy_rows(CITY_BNG)), "PROJ_NETWORK=OFF")


def test_decoded_traces_with_positions_outside_the_epsg_area_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    utm = json.loads(encode_trace(import_mobility(_csv(_xy_rows(CITY_UTM)), _manifest(epsg=32630))))
    utm["spans"][0][1:] = [[CITY_UTM[1]], [CITY_UTM[0]]]
    near_zero = json.loads(encode_trace(import_mobility(_csv(TWO_VEHICLES), _manifest())))
    near_zero["manifest"]["epsg"] = 32630
    for data in (utm, near_zero):
        with pytest.raises(ValueError, match="positions lie outside the area of use") as caught:
            decode_trace(_reseal(data))
        _private(caught.value)
        assert "5925" not in str(caught.value)
    raw = encode_trace(import_mobility(_csv(TWO_VEHICLES), _manifest()))
    monkeypatch.setattr("pyproj.network.is_network_enabled", lambda: True)
    with pytest.raises(ValueError, match="PROJ_NETWORK=OFF"):
        decode_trace(raw)


def test_parquet_gives_the_same_trace_as_csv_and_refuses_other_schemas() -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    def table(**columns: object) -> bytes:
        sink = io.BytesIO()
        pq.write_table(pa.table(columns), sink)
        return sink.getvalue()

    ids = [row[0] for row in TWO_VEHICLES]
    times = [START_S + row[1] for row in TWO_VEHICLES]
    xs, ys = [row[2] for row in TWO_VEHICLES], [row[3] for row in TWO_VEHICLES]
    expected = import_mobility(_csv(TWO_VEHICLES), _manifest())
    raw = table(vehicle_id=ids, t_utc=times, x_m=xs, y_m=ys)
    item = import_mobility(raw, _manifest(), parquet=True)
    assert item.trace == expected.trace
    assert item.source_sha256 == hashlib.sha256(raw).hexdigest() != expected.source_sha256
    counts = {key: value for key, value in item.qa.items() if key != "source_sha256"}
    assert counts == {k: v for k, v in expected.qa.items() if k != "source_sha256"}
    assert decode_trace(encode_trace(item)) == item

    whole = [("PLATE-A" if row[0] == "PLATE-A" else "PLATE-B", int(row[1])) for row in TWO_VEHICLES]
    typed = table(
        vehicle_id=[11 if name == "PLATE-A" else 12 for name, _ in whole],
        t_utc=[START_S + offset for _, offset in whole],
        x_m=[int(x_m) for x_m in xs],
        y_m=ys,
    )
    assert import_mobility(typed, _manifest(), parquet=True).qa["vehicles"] == 2

    _refused(table(vehicle_id=ids, t_utc=times, y_m=ys, x_m=xs), "columns must be", parquet=True)
    stamps = [datetime.fromtimestamp(value, tz=UTC) for value in times]
    aware = table(vehicle_id=ids, t_utc=stamps, x_m=xs, y_m=ys)
    assert import_mobility(aware, _manifest(), parquet=True).trace == item.trace
    naive = [dt.replace(tzinfo=None) for dt in stamps]
    _refused(table(vehicle_id=ids, t_utc=naive, x_m=xs, y_m=ys), "column t_utc", parquet=True)
    unsafe = pa.array([float(t) for t in times], type=pa.float32())
    _refused(table(vehicle_id=ids, t_utc=unsafe, x_m=xs, y_m=ys), "column t_utc", parquet=True)
    nanos = pa.array(
        [round(t * 1_000_000) * 1000 + 1 for t in times], type=pa.timestamp("ns", tz="UTC")
    )
    _refused(table(vehicle_id=ids, t_utc=nanos, x_m=xs, y_m=ys), "cannot be read", parquet=True)
    texts = [str(value) for value in xs]
    _refused(table(vehicle_id=ids, t_utc=times, x_m=texts, y_m=ys), "column x_m", parquet=True)
    holes = [None, *xs[1:]]
    _refused(table(vehicle_id=ids, t_utc=times, x_m=holes, y_m=ys), "data row 1 must", parquet=True)
    _refused(_csv(TWO_VEHICLES), "Parquet input cannot be read", parquet=True)
    _refused(raw, "pass parquet=True")


def test_optional_readers_are_loaded_on_use_and_a_missing_one_is_explained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = _manifest()
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    with pytest.raises(ValueError, match=r"requires PyArrow. Install TrafficTwin with \[studio\]"):
        import_mobility(b"PAR1", manifest, parquet=True)
    assert import_mobility(_csv(TWO_VEHICLES), manifest).qa["spans"] == 3
    monkeypatch.setitem(sys.modules, "pyproj", None)
    with pytest.raises(ValueError, match=r"requires pyproj. Install TrafficTwin with \[studio\]"):
        _manifest()


def test_input_and_grid_expansion_are_bounded_before_work_is_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sparse: list[Row] = [("PLATE-A", 0, 4321.0, 0.0), ("PLATE-A", 86_400, 4321.0, 9.0)]
    monkeypatch.setattr(mobility, "MAX_OUTPUT_SAMPLES", 86_400)
    monkeypatch.setattr(mobility, "_resample", lambda *_: pytest.fail("expanded before the check"))
    _refused(_csv(sparse), "more than 86,400 positions", gap_ceiling_s=86_400)
    monkeypatch.setattr(mobility, "MAX_INPUT_SAMPLES", 23)
    _refused(_csv(TWO_VEHICLES), "more than 23 rows")
    monkeypatch.setattr(mobility, "MAX_RAW_BYTES", 100)
    _refused(_csv(TWO_VEHICLES), "must be 1 to 100 bytes")
    _refused(_csv([("PLATE-A", mobility.MAX_HORIZON_S + 1, 4321.0, 0.0)]), "more than 31 days")


def test_encoded_trace_round_trips_byte_for_byte_and_carries_no_input_identifier() -> None:
    item = import_mobility(_csv(TWO_VEHICLES), _manifest())
    raw = encode_trace(item)
    data = json.loads(raw)
    assert decode_trace(raw) == item and encode_trace(decode_trace(raw)) == raw
    assert raw == canonical(data) and b"PLATE" not in raw
    assert set(data) == {"artifact_sha256", "format", "manifest", "qa", "source_sha256", "spans"}
    assert data["format"] == "traffictwin.mobility.trace.v1"
    assert data["artifact_sha256"] == digest(
        {k: v for k, v in data.items() if k != "artifact_sha256"}
    )
    assert data["manifest"] == _manifest().model_dump(mode="json") and data["qa"] == item.qa
    assert data["spans"][1] == [1, [15.0, 25.0], [2.0, 6.0]]
    # The decoded trace is a usable study input.
    plan = read_record(StudyPlan, canonical({"sites": [[4350.0, 900.0]], "duration_s": 150}))
    assert freeze_study(plan, traces=[decode_trace(raw).trace]).trace_sha256 == (
        item.qa["trace_sha256"],
    )


def test_decoding_refuses_every_edit_even_when_the_fingerprint_is_recomputed() -> None:
    raw = encode_trace(import_mobility(_csv(TWO_VEHICLES), _manifest()))

    def edited(path: tuple[str | int, ...], value: object) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(raw)
        target: Any = data
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        return data

    moved = edited(("spans", 0, 1, 2), 9999.0)
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        decode_trace(canonical(moved))
    reordered = json.loads(raw)
    reordered["spans"].reverse()
    resealed = {
        "does not describe its manifest and positions": [
            moved,
            edited(("spans", 0, 0), 1),
            edited(("manifest", "step_s"), 2),
            edited(("manifest", "source_class"), "simulated"),
            edited(("source_sha256",), "0" * 64),
            edited(("qa", "limitations"), "none"),
        ],
        "not in canonical form": [reordered],
        "sample counts do not balance": [
            edited(("qa", "kept_samples"), 23),
            edited(("qa", "dropped_samples"), 1),
            edited(("qa", "speed_flags"), 22),
            edited(("qa", "interpolated_samples"), 25),
            edited(("qa", "vehicles"), 1),
        ],
        "projection does not match": [edited(("manifest", "coordinates"), "lonlat")],
        "rounded to one millimetre": [edited(("spans", 0, 1, 2), 4331.0004)],
        "empty, uneven or outside": [
            edited(("spans", 0, 1), [1.0]),
            edited(("spans", 2, 0), mobility.MAX_HORIZON_S),
            edited(("spans", 0, 0), -1),
        ],
        "is not valid": [
            edited(("note",), "x"),
            edited(("format",), "traffictwin.mobility.trace.v2"),
            edited(("qa", "format"), "traffictwin.mobility.qa.v2"),
            edited(("qa", "gaps"), True),
            edited(("manifest", "epsg"), 3857),
            edited(("spans", 0, 1, 2), "PLATE-A at 4321.5"),
            edited(("spans", 0, 1, 2), None),
        ],
    }
    for reason, cases in resealed.items():
        for data in cases:
            with pytest.raises(ValueError, match=reason) as caught:
                decode_trace(_reseal(data))
            _private(caught.value)
    # The fingerprint covers values; the canonical check also fixes how they are written.
    for other in (
        raw + b"\n",
        json.dumps(json.loads(raw)).encode(),
        raw.replace(b"4321.0,", b"4321,"),
    ):
        with pytest.raises(ValueError, match="not in canonical form"):
            decode_trace(other)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b'"PLATE-A"',
        b"\xff\xfe",
        b'{"format":"traffictwin.mobility.trace.v1","format":"x"}',
        b'{"spans":[[0,[NaN],[1.0]]]}',
        b"[" * 100_000,
        b"{" + b" " * mobility.MAX_ARTIFACT_BYTES + b"}",
        "text",
        None,
    ],
)
def test_decoding_malformed_input_raises_value_error(raw: object) -> None:
    with pytest.raises(ValueError) as caught:
        decode_trace(raw)  # type: ignore[arg-type]
    _private(caught.value)


def test_encoding_refuses_a_trace_that_was_changed_after_import() -> None:
    item = import_mobility(_csv(TWO_VEHICLES), _manifest())
    trace = item.trace
    renamed = MobilityTrace(
        source=trace.source,
        step_us=trace.step_us,
        times_us={f"PLATE-{name}": value for name, value in trace.times_us.items()},
        xs_m={f"PLATE-{name}": value for name, value in trace.xs_m.items()},
        ys_m={f"PLATE-{name}": value for name, value in trace.ys_m.items()},
    )
    off_grid = replace(
        trace, times_us={k: tuple(t + 1 for t in v) for k, v in trace.times_us.items()}
    )
    for changed in (
        replace(item, trace=renamed),
        replace(item, trace=off_grid),
        replace(item, trace=replace(trace, source="urban_simulated")),
        replace(item, manifest=_manifest(gap_ceiling_s=61)),
        replace(item, qa={**item.qa, "kept_samples": 23}),
        replace(item, qa={**item.qa, "output_samples": 23}),
        replace(item, qa={key: value for key, value in item.qa.items() if key != "gaps"}),
        replace(item, qa={**item.qa, "note": object()}),
        replace(item, source_sha256="f" * 64),
        None,
    ):
        with pytest.raises(ValueError, match="not an unchanged imported trace|is not valid"):
            encode_trace(changed)  # type: ignore[arg-type]
    assert encode_trace(replace(item, qa=dict(item.qa))) == encode_trace(item)


def test_off_grid_excursions_and_silence_cannot_pass_as_kept_samples() -> None:
    rows = [("PLATE-A", 0.0, 0.0, 0.0), ("PLATE-A", 5.0, 100.0, 0.0), ("PLATE-A", 10.0, 0.0, 0.0)]
    sample = import_mobility(_csv(rows), _manifest(step_s=10))
    assert sample.qa["input_samples"] == 3
    assert sample.qa["kept_samples"] == 2
    assert sample.qa["dropped_off_grid_samples"] == sample.qa["dropped_samples"] == 1
    assert decode_trace(encode_trace(sample)) == sample
    with pytest.raises(ValueError, match="step_s must not exceed"):
        _manifest(step_s=10, gap_ceiling_s=5)
    assert mobility._time_us(1000.0000001) is None
