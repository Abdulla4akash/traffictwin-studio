"""Unit tests for the deterministic urban study export package.

Reports come from the real pipeline: ``api.example_files`` -> ``import_local`` ->
``freeze_urban`` -> ``run_urban``. Negative cases edit such a report and re-seal
every digest, as a forger would, so only the schema can refuse them.
"""

from __future__ import annotations

import copy
import csv
import functools
import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from traffictwin.env.study_plan import digest
from traffictwin.urban import api, package
from traffictwin.urban.mobility import LIMITATIONS as TRACE_LIMITATIONS
from traffictwin.urban.package import QA_FIELDS, TABLES, export_package, verify_package

pyproj = pytest.importorskip("pyproj")  # Every manifest EPSG is checked with pyproj.

SECRETS = ("veh-9", "/home", "private", "383000", "08:14")
SLASHED = "axis order change (2D) + Inverse of WGS 84 to ETRS89/DREF91/2016 (1) + UTM zone 30N"


def _run(files: dict[str, bytes], *, zones: bytes | None = None) -> dict[str, Any]:
    trace, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    protocol = api.freeze_urban(
        files["settings.json"],
        [trace],
        files["sites.csv"],
        classes=files["classes.csv"],
        zones=zones,
    )
    return api.run_urban(json.dumps(protocol).encode(), [trace])


@functools.cache
def _planar() -> dict[str, Any]:
    return _run(api.example_files())


@functools.cache
def _geographic() -> dict[str, Any]:
    """The example corridor given in lon/lat degrees, with private GeoJSON zone attributes."""
    from pyproj.network import is_network_enabled  # type: ignore[attr-defined, unused-ignore]

    if is_network_enabled():
        pytest.skip("PROJ network access must be off for a local projection")
    files = api.example_files()
    to_degrees = pyproj.Transformer.from_crs(32630, 4326, always_xy=True)
    lines = ["vehicle_id,t_utc,lon,lat"]
    for row in files["mobility.csv"].decode().splitlines()[1:]:
        vehicle, clock, x, y = row.split(",")
        lon, lat = to_degrees.transform(float(x), float(y))
        lines.append(f"{vehicle},{clock},{lon:.9f},{lat:.9f}")
    manifest = {**json.loads(files["manifest.json"]), "coordinates": "lonlat"}
    settings = json.loads(files["settings.json"])
    del settings["grid"]
    features = []
    for index, x0 in enumerate((500_000, 500_100)):
        corners = [(x0, 5_900_000), (x0 + 100, 5_900_000), (x0 + 100, 5_900_100), (x0, 5_900_100)]
        ring = [[round(v, 9) for v in to_degrees.transform(*corner)] for corner in corners]
        features.append(
            {
                "type": "Feature",
                "id": f"private-{index}",
                "properties": {"zone_id": f"zone-{index}", "owner": "private note veh-9"},
                "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
            }
        )
    files.update(
        {
            "mobility.csv": ("\n".join(lines) + "\n").encode(),
            "manifest.json": json.dumps(manifest).encode(),
            "settings.json": json.dumps(settings).encode(),
        }
    )
    zones = {"type": "FeatureCollection", "features": features}
    return _run(files, zones=json.dumps(zones).encode())


def _report() -> dict[str, Any]:
    return copy.deepcopy(_planar())


def _seal(report: dict[str, Any], *, protocol: bool = True) -> dict[str, Any]:
    """Re-hash QA, zones and protocol into the protocol, then the report."""
    if protocol:
        frozen = report["protocol"]
        for trace, qa in zip(frozen["traces"], report["qa"], strict=True):
            trace["qa_sha256"] = digest(qa)
        frozen["zones_geojson_sha256"] = digest(report["zones_geojson"])
        body = {key: value for key, value in frozen.items() if key != "protocol_sha256"}
        frozen["protocol_sha256"] = digest(body)
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    return {**body, "report_sha256": digest(body)}


def _members(raw: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _repack(members: dict[str, bytes], name: str, content: bytes) -> bytes:
    """Replace one member and re-sign checksums, as a forger would."""
    members = {**members, name: content}
    members["checksums.sha256"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n"
        for path, data in sorted(members.items())
        if path != "checksums.sha256"
    ).encode()
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for path, data in sorted(members.items()):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system, info.external_attr = 3, 0o100644 << 16
            archive.writestr(info, data)
    return target.getvalue()


def test_reseal_reproduces_real_reports() -> None:
    for report in (_planar(), _geographic()):
        assert _seal(copy.deepcopy(report)) == report  # Negative cases fail only by their edit.


def test_default_package_is_deterministic_tidy_and_verifies() -> None:
    report = _report()
    raw = export_package(report)
    assert raw == export_package(copy.deepcopy(report))
    members = _members(raw)
    assert "runs.parquet" not in members and "report.json" not in members
    result = verify_package(raw)
    assert result["valid"] is True and result["parquet"] is False
    assert result["report_sha256"] == report["report_sha256"]
    assert result["protocol_sha256"] == report["protocol"]["protocol_sha256"]
    assert result["evidence"] == "SIMULATED_EXPLORATORY"
    assert result["mobility_source_class"] == "synthetic"
    assert result["rows"] == {name: len(report[name]) for name in TABLES}
    assert all(result["rows"].values())
    # The real mobility QA, with its vehicle count and full limitations, is exported.
    qa = json.loads(members["qa.json"])
    assert qa == report["qa"] and set(qa[0]) == QA_FIELDS
    assert qa[0]["vehicles"] == 2 and qa[0]["limitations"] == TRACE_LIMITATIONS
    assert len(TRACE_LIMITATIONS) > 200 and qa[0]["projection"] is None
    cells = list(csv.DictReader(io.StringIO(members["cells.csv"].decode())))
    empty = [row for row in cells if row["offered"] == "0"]
    assert empty and all(row["on_time_rate"] == "" for row in empty)  # null preserved
    assert any(row["ingress"] == "" for row in cells)
    package = json.loads(members["datapackage.json"])
    tables = {r["path"]: r for r in package["resources"] if r["path"].endswith(".csv")}
    assert len(tables) == len(TABLES)
    for path, resource in tables.items():
        header = members[path].decode().split("\n", 1)[0].split(",")
        fields = resource["schema"]["fields"]
        assert [field["name"] for field in fields] == header
        assert len(set(header)) == len(header)
        assert all(field["unit"] and field["type"] for field in fields)
    units = {f["name"]: f["unit"] for f in tables["cells.csv"]["schema"]["fields"]}
    assert units["bin_start_us"] == "us" and units["outage"] == "flag"
    assert units["on_time_rate"] == "fraction" and units["offered"] == "count"
    assert "ro-crate-metadata.json" not in members and result["ro_crate"] is False
    assert not {"publication_date", "license_text"}.intersection(package["traffictwin"])
    assert json.loads(members["sites.geojson"]) == report["protocol"]["sites_geojson"]
    for name in ("vehicle", "trajectory", "lat"):
        assert not any(name in path for path in members)
    assert b"example-0" not in raw and b"example-1" not in raw  # Input vehicle ids.


@pytest.mark.parametrize("parquet", [False, True])
def test_geographic_projection_study_round_trips(parquet: bool) -> None:
    if parquet:
        pytest.importorskip("pyarrow")
    report = copy.deepcopy(_geographic())
    projection = report["qa"][0]["projection"]
    assert projection["source_crs"] == "EPSG:4326" and projection["target_crs"] == "EPSG:32630"
    assert report["protocol"]["design"]["polygons"] == report["zones_geojson"]
    raw = export_package(report, parquet=parquet)
    assert raw == export_package(copy.deepcopy(report), parquet=parquet)
    assert verify_package(raw)["parquet"] is parquet
    assert b"private" not in raw and b"veh-9" not in raw  # Zone attributes were dropped.
    # PROJ operation names may contain '/'. Such a report still exports and verifies.
    report["qa"][0]["projection"]["operation"] = SLASHED
    raw = export_package(_seal(report), parquet=parquet)
    assert json.loads(_members(raw)["qa.json"])[0]["projection"]["operation"] == SLASHED
    assert verify_package(raw)["valid"] is True


def test_parquet_tables_are_deterministic_and_typed() -> None:
    pq = pytest.importorskip("pyarrow.parquet")
    raw = export_package(_report(), parquet=True)
    assert raw == export_package(_report(), parquet=True)
    assert verify_package(raw)["parquet"] is True
    members = _members(raw)
    descriptor = json.loads(members["datapackage.json"])
    assert (
        descriptor["traffictwin"]["pyarrow_version"] == pytest.importorskip("pyarrow").__version__
    )
    descriptor["traffictwin"]["pyarrow_version"] = "0.0.0"
    with pytest.raises(ValueError, match="PyArrow version"):
        verify_package(_repack(members, "datapackage.json", json.dumps(descriptor).encode()))
    table = pq.read_table(io.BytesIO(_members(raw)["cells.parquet"]))
    offered = table.column("offered").to_pylist()
    rates = table.column("on_time_rate").to_pylist()
    assert 0 in offered and all(r is None for o, r in zip(offered, rates, strict=True) if o == 0)
    assert table.schema.field("bin_start_us").metadata[b"unit"] == b"us"


@pytest.mark.parametrize("parquet", [False, True])
def test_any_single_byte_change_is_refused(parquet: bool) -> None:
    if parquet:
        pytest.importorskip("pyarrow")
    raw = export_package(_report(), parquet=parquet)
    for offset in range(0, len(raw), max(1, len(raw) // 300)):
        changed = bytearray(raw)
        changed[offset] ^= 0x01
        with pytest.raises(ValueError):
            verify_package(bytes(changed))
    with pytest.raises(ValueError):
        verify_package(raw + b"\0")


def test_resigned_edits_are_refused() -> None:
    raw = export_package(_report())
    members = _members(raw)
    package = json.loads(members["datapackage.json"])
    del package["resources"][0]["schema"]["fields"][0]["unit"]
    forged = json.dumps(package).encode()
    with pytest.raises(ValueError, match="names, types and units"):
        verify_package(_repack(members, "datapackage.json", forged))
    runs = members["runs.csv"].decode().replace("scenario_sha256\n", "scenario_sha256,note\n", 1)
    with pytest.raises(ValueError, match="columns differ"):
        verify_package(_repack(members, "runs.csv", runs.encode()))
    lines = list(csv.reader(io.StringIO(members["runs.csv"].decode())))
    lines[1][lines[0].index("on_time")] = str(int(lines[1][lines[0].index("on_time")]) - 1)
    edited = io.StringIO()
    csv.writer(edited, lineterminator="\n").writerows(lines)
    with pytest.raises(ValueError, match="digest"):
        verify_package(_repack(members, "runs.csv", edited.getvalue().encode()))
    package = json.loads(members["datapackage.json"])
    package["traffictwin"]["evidence"] = "OBSERVED"
    with pytest.raises(ValueError, match="forged"):
        verify_package(_repack(members, "datapackage.json", json.dumps(package).encode()))
    with pytest.raises(ValueError, match="members"):
        verify_package(_repack(members, "report.json", b"{}"))
    qa = json.loads(members["qa.json"])
    qa[0]["vehicle_ids"] = ["veh-9"]
    with pytest.raises(ValueError) as caught:
        verify_package(_repack(members, "qa.json", json.dumps(qa).encode()))
    assert "veh-9" not in str(caught.value)


def test_export_refuses_bad_reports() -> None:
    report = _report()
    report["runs"][0]["vehicle_id"] = "veh-1"
    with pytest.raises(ValueError, match="unrecognised columns"):
        export_package(_seal(report))
    report = _report()
    del report["runs"][0]["on_time_rate"]
    with pytest.raises(ValueError, match="unrecognised columns"):
        export_package(_seal(report))
    report = _report()
    report["runs"][0]["policy"] = "=HYPERLINK(1)"
    with pytest.raises(ValueError, match=r"runs\[0\].policy is invalid") as caught:
        export_package(_seal(report))
    assert "HYPERLINK" not in str(caught.value)
    report = _report()
    report["effects"][0]["zone_id"] = 0
    with pytest.raises(ValueError, match=r"effects\[0\].zone_id is invalid"):
        export_package(_seal(report))
    report = _report()
    report["evidence"] = "OBSERVED"
    with pytest.raises(ValueError, match="SIMULATED_EXPLORATORY"):
        export_package(_seal(report))
    report = _report()
    report["report_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Report digest"):
        export_package(report)
    report = _report()
    report["protocol"]["run_count"] = 5
    with pytest.raises(ValueError, match="Protocol digest"):
        export_package(_seal(report, protocol=False))
    report = _report()
    report["protocol"]["run_count"] += 1
    with pytest.raises(ValueError, match="run count"):
        export_package(_seal(report))
    report = _report()
    report["cells"][0]["on_time_rate"] = float("nan")
    with pytest.raises(ValueError):
        export_package(_seal(report))


def _set(*path: object, value: object) -> Callable[[dict[str, Any]], None]:
    def edit(report: dict[str, Any]) -> None:
        target: Any = report
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return edit


def _delete(*path: object) -> Callable[[dict[str, Any]], None]:
    def edit(report: dict[str, Any]) -> None:
        target: Any = report
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return edit


def _multi(*changes: tuple[str, object]) -> Callable[[dict[str, Any]], None]:
    def edit(report: dict[str, Any]) -> None:
        report["qa"][0].update(changes)

    return edit


QA_LEAKS = {
    "identifier field": _set("qa", 0, "vehicle_id", value=4211),
    "identifier list": _set("qa", 0, "vehicle_ids", value=["veh-9"]),
    "text in a count": _set("qa", 0, "vehicles", value="veh-9"),
    "boolean count": _set("qa", 0, "spans", value=True),
    "negative count": _set("qa", 0, "gaps", value=-1),
    "path in limitations": _set("qa", 0, "limitations", value="/home/user/private/trace.csv"),
    "time in limitations": _set("qa", 0, "limitations", value="gap at 2026-03-02T08:14:03"),
    "positions": _set("qa", 0, "positions", value=[[383000.5, 398000.25]]),
    "unknown key": _set("qa", 0, "Unknown Key", value=1),
    "missing count": _delete("qa", 0, "kept_samples"),
    "unbound digest": _set("qa", 0, "source_sha256", value="0" * 64),
    "wrong format": _set("qa", 0, "format", value="private"),
    "projection on planar input": _set(
        "qa",
        0,
        "projection",
        value={
            "source_crs": "EPSG:4326",
            "target_crs": "EPSG:32630",
            "operation": "UTM zone 30N",
            "accuracy_m": 0.0,
            "proj_version": "9.5.1",
        },
    ),
}


@pytest.mark.parametrize("edit", QA_LEAKS.values(), ids=QA_LEAKS.keys())
def test_qa_leaks_are_refused_without_echoing_values(
    edit: Callable[[dict[str, Any]], None],
) -> None:
    report = _report()
    edit(report)
    with pytest.raises(ValueError, match="QA") as caught:
        export_package(_seal(report))
    assert not any(secret in str(caught.value) for secret in (*SECRETS, "4211"))


PROJECTION_LEAKS = {
    "path operation": _set("operation", value="/home/user/private/grid.tif"),
    "url operation": _set("operation", value="https://cdn.proj.org/veh-9"),
    "doubled slash": _set("operation", value="UTM zone 30N//private"),
    "backslash": _set("operation", value="C\\private\\veh-9"),
    "long operation": _set("operation", value="UTM zone 30N " * 30),
    "extra key": _set("input_file", value="private.csv"),
    "other target": _set("target_crs", value="EPSG:27700"),
    "other source": _set("source_crs", value="EPSG:3857"),
    "negative accuracy": _set("accuracy_m", value=-1.0),
    "text accuracy": _set("accuracy_m", value="veh-9"),
    "version path": _set("proj_version", value="9.5.1/private"),
    "missing": _delete("proj_version"),
}


@pytest.mark.parametrize("edit", PROJECTION_LEAKS.values(), ids=PROJECTION_LEAKS.keys())
def test_projection_leaks_are_refused(edit: Callable[[dict[str, Any]], None]) -> None:
    report = copy.deepcopy(_geographic())
    edit(report["qa"][0]["projection"])
    with pytest.raises(ValueError, match="QA for trace 1 projection") as caught:
        export_package(_seal(report))
    assert not any(secret in str(caught.value) for secret in SECRETS)


def test_geographic_trace_must_record_its_projection() -> None:
    report = copy.deepcopy(_geographic())
    report["qa"][0]["projection"] = None
    with pytest.raises(ValueError, match="QA for trace 1 projection"):
        export_package(_seal(report))


SITE = ("protocol", "sites_geojson", "features", 0)
ZONE = ("zones_geojson", "features", 0)
REPORT_LEAKS = {
    "protocol key": _set("protocol", "input_path", value="/home/user/private/trace.csv"),
    "protocol version": _set("protocol", "software_version", value="/home/private"),
    "trace key": _set("protocol", "traces", 0, "path", value="/home/user/private"),
    "trace fleet": _set("protocol", "traces", 0, "fleet_population", value="/home/private"),
    "trace start": _set("protocol", "traces", 0, "start_utc", value="2026-01-05T08:14:03.5Z"),
    "trace terms": _set("protocol", "traces", 0, "terms_sha256", value="private"),
    "design key": _set("protocol", "design", "notes", value="private veh-9"),
    "design site key": _set("protocol", "design", "sites", 0, "owner", value="veh-9"),
    "design settings key": _set("protocol", "design", "settings", "path", value="/home"),
    "design polygons": _set("protocol", "design", "polygons", value={"owner": "veh-9"}),
    "site property": _set(*SITE, "properties", "owner", value="private veh-9"),
    "site value": _set(*SITE, "properties", "units", value=63),
    "site zone": _set(*SITE, "properties", "zone_id", value="veh-9"),
    "site feature id": _set(*SITE, "id", value="veh-9"),
    "site geometry key": _set(*SITE, "geometry", "crs", value="private"),
    "site third coordinate": _set(*SITE, "geometry", "coordinates", value=[-3.0, 53.2, 383000]),
    "site collection key": _set("protocol", "sites_geojson", "name", value="private"),
    "zone property": _set(*ZONE, "properties", "owner", value="private veh-9"),
    "zone feature id": _set(*ZONE, "id", value="veh-9"),
    "zone bbox": _set(*ZONE, "geometry", "bbox", value=[383000, 0, 383001, 1]),
    "zone geometry type": _set(*ZONE, "geometry", "type", value="LineString"),
    "zone projected ring": _set(
        *ZONE, "geometry", "coordinates", value=[[[383000, 1], [383001, 1], [383000, 2]]]
    ),
    "zone collection key": _set("zones_geojson", "crs", value="private"),
    "method key": _set("method", "input_file", value="/home/user/private"),
    "method path": _set("method", "metric", value="/home/user/private"),
    "method time": _set("method", "unit", value="block at 08:14"),
    "method families": _set("method", "holm_families", value=["/home/private"]),
    "method statuses": _set("method", "statuses", "available", value="private veh-9"),
    "method strata": _set("method", "strata", 0, "owner", value="veh-9"),
    "method columns": _set("method", "extra_columns", value=["veh-9"]),
    "limitations": _set("limitations", value="Exploratory. Input at /home/user/private."),
    "baseline": _set("baseline", value="least-loaded"),
    "undeclared policy": _set("runs", 0, "policy", value="random"),
    "undeclared ingress": _set("cells", 0, "ingress", value="veh-9"),
    "undeclared zone": _set("cells", 0, "zone_id", value="veh-9"),
    "undeclared class": _set("class_counts", 0, "task_class", value="veh-9"),
    "undeclared block": _set("trace_means", 0, "block_id", value="veh-9"),
    "undeclared stratum": _set("effects", 1, "stratum", value="veh-9/PM"),
    "undeclared age": _set("runs", 0, "age_ms", value=383000),
}


@pytest.mark.parametrize("edit", REPORT_LEAKS.values(), ids=REPORT_LEAKS.keys())
def test_resealed_unrecognised_content_is_refused_without_echoing(
    edit: Callable[[dict[str, Any]], None],
) -> None:
    report = _report()
    edit(report)
    with pytest.raises(ValueError) as caught:
        export_package(_seal(report))
    assert not any(secret in str(caught.value) for secret in SECRETS)


def test_geographic_design_polygons_must_match_zones() -> None:
    report = copy.deepcopy(_geographic())
    report["protocol"]["design"]["polygons"]["features"][0]["properties"]["owner"] = "veh-9"
    with pytest.raises(ValueError, match="design") as caught:
        export_package(_seal(report))
    assert "veh-9" not in str(caught.value)


QA_IMPOSSIBLE = {  # Each is in range per count, re-sealed, yet no import could write it.
    "kept beyond input": _set("qa", 0, "kept_samples", value=11),
    "drops not itemised": _multi(("dropped_samples", 1), ("input_samples", 11)),
    "no spans": _set("qa", 0, "spans", value=0),
    "spans beyond vehicles and gaps": _set("qa", 0, "spans", value=3),
    "interpolated beyond output": _set("qa", 0, "interpolated_samples", value=43),
    "output beyond limit": _multi(("output_samples", 300_001), ("interpolated_samples", 300_000)),
    "vehicles beyond samples": _set("qa", 0, "vehicles", value=11),
    "gaps beyond samples": _set("qa", 0, "gaps", value=9),
    "count that looks private": _set("qa", 0, "input_samples", value=383000),
}


@pytest.mark.parametrize("edit", QA_IMPOSSIBLE.values(), ids=QA_IMPOSSIBLE.keys())
def test_resealed_unbalanced_qa_counts_are_refused(
    edit: Callable[[dict[str, Any]], None],
) -> None:
    report = _report()
    edit(report)
    with pytest.raises(ValueError, match="QA for trace 1 sample counts") as caught:
        export_package(_seal(report))
    assert not any(secret in str(caught.value) for secret in SECRETS)


def test_qa_values_must_not_need_coercion() -> None:
    report = copy.deepcopy(_geographic())
    assert report["qa"][0]["projection"]["accuracy_m"] == 0.0
    report["qa"][0]["projection"]["accuracy_m"] = 1.5  # Any float the import could record.
    assert verify_package(export_package(_seal(report)))["valid"] is True
    report["qa"][0]["projection"]["accuracy_m"] = 2  # The model would turn this into 2.0.
    with pytest.raises(ValueError, match="exact form"):
        export_package(_seal(report))


def test_verify_applies_the_qa_balance(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _report()
    report["qa"][0]["kept_samples"] = 11
    forged = _seal(report)
    with monkeypatch.context() as patch:  # A writer without the balance check.
        patch.setattr(package, "_check_balance", lambda record, where: None)
        raw = export_package(forged)
    with pytest.raises(ValueError, match="sample counts"):
        verify_package(raw)


def test_export_bounds_the_whole_archive_as_verify_does(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = export_package(_report())
    members = sum(len(data) for data in _members(raw).values())
    assert members < len(raw)  # Headers and the central directory add bytes.
    monkeypatch.setattr(package, "MAX_PACKAGE_BYTES", len(raw))
    assert verify_package(export_package(_report()))["valid"] is True
    monkeypatch.setattr(package, "MAX_PACKAGE_BYTES", members)
    with pytest.raises(ValueError, match="220 MB"):
        verify_package(raw)
    # The members alone fit, but the archive would not verify: export refuses it.
    with pytest.raises(ValueError, match="Package exceeds 220 MB"):
        export_package(_report())


def test_qa_must_match_protocol_digest() -> None:
    report = _report()
    report["qa"][0]["vehicles"] = 1
    with pytest.raises(ValueError, match="protocol digest"):
        export_package(_seal(report, protocol=False))


def test_crate_requires_explicit_metadata_and_binds_it_to_the_package() -> None:
    raw = export_package(_report(), publication_date="2026-09-30", license_text="CC-BY-4.0")
    assert verify_package(raw)["ro_crate"] is True
    members = _members(raw)
    crate = json.loads(members["ro-crate-metadata.json"])
    assert crate["@context"] == "https://w3id.org/ro/crate/1.3/context"
    root = next(item for item in crate["@graph"] if item["@id"] == "./")
    assert root["datePublished"] == "2026-09-30" and root["license"] == "CC-BY-4.0"
    assert {part["@id"] for part in root["hasPart"]} == set(members) - {
        "checksums.sha256",
        "ro-crate-metadata.json",
    }
    root["license"] = "CC0-1.0"
    with pytest.raises(ValueError, match="canonical"):
        verify_package(_repack(members, "ro-crate-metadata.json", json.dumps(crate).encode()))


@pytest.mark.parametrize(
    ("when", "terms"),
    [
        (None, "CC0-1.0"),
        ("2026-01-01", None),
        ("2026-02-29", "CC0-1.0"),
        ("20261224", "CC0-1.0"),
        ("2026-02-12", ""),
        ("2026-02-12", "x" * 241),
        ("2026-02-12", "/private/terms"),
        ("2026-02-12", "A\\nB"),
    ],
)
def test_crate_refuses_ambiguous_publication_statements(
    when: str | None, terms: str | None
) -> None:
    with pytest.raises(ValueError, match="license|date"):
        export_package(_report(), publication_date=when, license_text=terms)
