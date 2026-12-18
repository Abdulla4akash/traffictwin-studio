"""Unit tests for the deterministic urban study export package."""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import zipfile
from typing import Any

import pytest

from traffictwin.env.study_plan import digest
from traffictwin.urban.package import TABLES, export_package, verify_package

KEY = {"seed": 7, "age_ms": 0, "variant": "independent", "outage": False}
SQUARE = [[[-2.25, 53.47], [-2.24, 53.47], [-2.24, 53.48], [-2.25, 53.48], [-2.25, 53.47]]]


def _zones() -> dict[str, Any]:
    feature = {
        "type": "Feature",
        "properties": {"zone_id": "r0c0"},
        "geometry": {"type": "Polygon", "coordinates": SQUARE},
    }
    return {"type": "FeatureCollection", "features": [feature]}


def _report() -> dict[str, Any]:
    qa = [{"rows_dropped_count": 0, "vehicles_count": 3, "gap_fraction": 0.25}] * 2
    zones = _zones()
    protocol: dict[str, Any] = {
        "format": "traffictwin.urban.protocol.v1",
        "software_version": "0.0.0",
        "model_version": "1",
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "epsg": 27700,
        "design": {"settings": {"policies": ["ingress", "random"]}},
        "traces": [{"trace": i, "qa_sha256": digest(item)} for i, item in enumerate(qa, 1)],
        "run_count": 4,
        "expected_tasks": 40,
        "sites_geojson": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [-2.245, 53.475]},
                    "properties": {"site_id": "rsu-1", "zone_id": "r0c0", "capacity": 2},
                }
            ],
        },
        "zones_geojson_sha256": digest(zones),
    }
    protocol["protocol_sha256"] = digest(protocol)
    runs, classes, cells, means = [], [], [], []
    for trace in (1, 2):
        for policy, on_time in (("ingress", 6), ("random", 8)):
            key = {"trace": trace, "policy": policy, **KEY}
            counts = {"offered": 10, "on_time": on_time, "dropped": 1}
            runs.append(
                {
                    **key,
                    **counts,
                    "on_time_rate": on_time / 10,
                    "status": "complete",
                    "tasks_sha256": "a" * 64,
                    "scenario_sha256": "b" * 64,
                }
            )
            classes.append({**key, "task_class": "default", **counts, "on_time_rate": 0.6})
            for zone, offered, done, ingress in (
                ("r0c0", 10, on_time, "rsu-1"),
                ("outside", 0, 0, ""),
            ):
                cells.append(
                    {
                        **key,
                        "zone_id": zone,
                        "ingress": ingress,
                        "bin_start_us": 0,
                        "offered": offered,
                        "on_time": done,
                        "dropped": 1 if offered else 0,
                        "dropped_queue_full": 1 if offered else 0,
                        "dropped_rsu_unavailable": 0,
                        "dropped_channel_busy": 0,
                        "dropped_other": 0,
                        "status": "complete" if offered else "no_offers",
                        "on_time_rate": done / offered if offered else None,
                        "bin_start_utc": "2026-03-02T08:00:00Z",
                        "bin_start_local": "2026-03-02T08:00:00+00:00",
                        "bin_s": 600,
                    }
                )
        means.append(
            {
                "scope": "overall",
                "zone_id": "",
                "stratum": "weekday/am",
                "trace": trace,
                "block_id": f"week-{trace}",
                "policy": "random",
                "age_ms": 0,
                "variant": "independent",
                "outage": False,
                "mean": 0.2,
            }
        )
    effect = {
        "scope": "overall",
        "zone_id": "",
        "stratum": "",
        "policy": "random",
        "age_ms": 0,
        "variant": "independent",
        "outage": False,
        "mean": 0.2,
        "n_units": 2,
        "status": "too_few_blocks",
        "lower": None,
        "upper": None,
        "p_value": None,
        "holm_p_value": None,
    }
    report: dict[str, Any] = {
        "format": "traffictwin.urban.report.v1",
        "protocol": protocol,
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "baseline": "ingress",
        "limitations": "Exploratory placement simulation on fixed mobility.",
        "runs": runs,
        "cells": cells,
        "class_counts": classes,
        "zones_geojson": zones,
        "qa": qa,
        "effects": [effect, {**effect, "stratum": "weekday/am", "zone_id": ""}],
        "trace_means": means,
        "method": {"baseline": "ingress", "metric": "on-time fraction on_time / offered"},
    }
    return _seal(report)


def _seal(report: dict[str, Any]) -> dict[str, Any]:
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
    assert result["rows"] == {
        "runs": 4,
        "class_counts": 4,
        "cells": 8,
        "trace_means": 2,
        "effects": 2,
    }
    cells = list(csv.DictReader(io.StringIO(members["cells.csv"].decode())))
    assert cells[1]["ingress"] == "" and cells[1]["on_time_rate"] == ""  # null preserved
    package = json.loads(members["datapackage.json"])
    tables = [r for r in package["resources"] if r["path"].endswith(".csv")]
    assert len(tables) == len(TABLES)
    for resource in tables:
        header = members[resource["path"]].decode().split("\n", 1)[0].split(",")
        fields = resource["schema"]["fields"]
        assert [field["name"] for field in fields] == header
        assert len(set(header)) == len(header)
        assert all(field["unit"] and field["type"] for field in fields)
    units = {f["name"]: f["unit"] for f in tables[0]["schema"]["fields"]}  # cells
    assert units["bin_start_us"] == "us" and units["outage"] == "flag"
    assert units["on_time_rate"] == "fraction" and units["offered"] == "count"
    crate = json.loads(members["ro-crate-metadata.json"])
    assert crate["@context"] == "https://w3id.org/ro/crate/1.3/context"
    assert json.loads(members["sites.geojson"]) == report["protocol"]["sites_geojson"]
    for name in ("vehicle", "trajectory", "lat"):
        assert not any(name in path for path in members)


def test_parquet_tables_are_deterministic_and_typed() -> None:
    pq = pytest.importorskip("pyarrow.parquet")
    raw = export_package(_report(), parquet=True)
    assert raw == export_package(_report(), parquet=True)
    assert verify_package(raw)["parquet"] is True
    table = pq.read_table(io.BytesIO(_members(raw)["cells.parquet"]))
    assert table.column("on_time_rate").to_pylist()[1] is None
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
    edited = members["runs.csv"].replace(b",0.6,", b",0.7,", 1)
    with pytest.raises(ValueError, match="digest"):
        verify_package(_repack(members, "runs.csv", edited))
    package = json.loads(members["datapackage.json"])
    package["traffictwin"]["evidence"] = "OBSERVED"
    with pytest.raises(ValueError, match="forged"):
        verify_package(_repack(members, "datapackage.json", json.dumps(package).encode()))
    with pytest.raises(ValueError, match="members"):
        verify_package(_repack(members, "report.json", b"{}"))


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
        export_package(_seal(report))
    report = _report()
    report["cells"][0]["on_time_rate"] = float("nan")
    with pytest.raises(ValueError):
        export_package(_seal(report))


@pytest.mark.parametrize(
    "qa",
    [
        {"vehicle_id": 4211},
        {"vehicles_count": 3, "first_track": "veh-9"},
        {"note": "/home/user/private/trace.csv"},
        {"note": "gap at 2026-03-02T08:14:03"},
        {"positions": [[383000.5, 398000.25]]},
        {"Unknown Key": 1},
    ],
)
def test_qa_leaks_are_refused_without_echoing_values(qa: dict[str, Any]) -> None:
    report = _report()
    report["qa"] = [qa, report["qa"][1]]
    report["protocol"]["traces"][0]["qa_sha256"] = digest(qa)
    protocol = {k: v for k, v in report["protocol"].items() if k != "protocol_sha256"}
    report["protocol"]["protocol_sha256"] = digest(protocol)
    with pytest.raises(ValueError, match="QA") as caught:
        export_package(_seal(report))
    message = str(caught.value)
    assert not any(secret in message for secret in ("4211", "veh-9", "/home", "08:14", "383000"))


def test_qa_must_match_protocol_digest() -> None:
    report = _report()
    report["qa"] = [{"vehicles_count": 4}, report["qa"][1]]
    with pytest.raises(ValueError, match="protocol digest"):
        export_package(_seal(report))
