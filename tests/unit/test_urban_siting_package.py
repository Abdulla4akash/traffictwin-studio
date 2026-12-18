"""Unit tests for the urban siting (v2) aggregate package.

``traffictwin.urban.siting`` owns the deep report check and is developed
separately, so these tests replace only the package's private ``_validate`` hook
with a recorder and exercise encoding, flattening and archive refusal in
isolation. Reports are tiny synthetic fixtures with the v1 table columns.
"""

from __future__ import annotations

import copy
import csv
import functools
import hashlib
import io
import json
import warnings
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from traffictwin.env.study_plan import canonical, digest
from traffictwin.urban import package, siting_package
from traffictwin.urban.package import TABLES
from traffictwin.urban.siting_package import (
    MEMBERS,
    PACKAGE_FORMAT,
    SITING_TABLES,
    export_siting,
    freeze_files,
    verify_siting,
)

SHA_A, SHA_B, SHA_C = "a" * 64, "b" * 64, "c" * 64
KEY = {"trace": 1, "seed": 7, "policy": "nearest", "age_ms": 0, "variant": "base", "outage": False}
ZONES = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
            "properties": {"zone_id": "zone-0"},
        }
    ],
}


def _sites(*names: str) -> dict[str, Any]:
    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [0.5, 0.5]},
            "properties": {"site_id": name, "zone_id": "zone-0"},
        }
        for name in names
    ]
    return {"type": "FeatureCollection", "features": features}


def _row(table: str, **values: object) -> dict[str, Any]:
    """A v1-shaped row: every declared column, filled with a plain value of its type."""
    plain = {"string": "x", "integer": 0, "number": 0.5, "boolean": False}
    row = {column.name: plain[column.type] for column in TABLES[table]}
    return {**row, **{key: value for key, value in KEY.items() if key in row}, **values}


def _v1(*sites: str, on_time: int) -> dict[str, Any]:
    run = _row("runs", offered=4, on_time=on_time, dropped=0, on_time_rate=on_time / 4)
    run.update(status="complete", tasks_sha256=SHA_A, scenario_sha256=SHA_B)
    cells = [
        _row("cells", zone_id="zone-0", ingress="", offered=3, on_time_rate=None),
        _row("cells", zone_id="zone-0", ingress=sites[0], offered=5, on_time_rate=0.1 + 0.2),
    ]
    return {
        "format": "traffictwin.urban.report.v1",
        "protocol": {"sites_geojson": _sites(*sites)},
        "runs": [run],
        "class_counts": [_row("class_counts", task_class="video")],
        "cells": cells,
        "zones_geojson": ZONES,
    }


def _inference(table: str, scope: str, **values: object) -> dict[str, Any]:
    row = {**_row(table), "scope": scope, "zone_id": "", "stratum": "", "mean": -0.25}
    group = {"group_set": "ward", "group": "north"} if scope == "group" else {}
    return {"plan": "upgrade", "reference": "baseline", "group_set": "", "group": ""} | {
        **row,
        **group,
        **values,
    }


def _report() -> dict[str, Any]:
    resolution = {
        "n_blocks": 6,
        "complete_blocks": True,
        "method": "sign-flip",
        "min_p": 0.03125,
        "families": [{"family": "overall", "tests": 1}],
        "note": "Six complete blocks.",
    }
    support = {
        "plan": "baseline",
        "trace": 1,
        "zone_id": "zone-0",
        "bin_start_us": 0,
        "span_s": 900,
        "covered_s": 12.5,
        "spans": 3,
        "expected_tasks": 4,
        "low_support": True,
    }
    protocol = {
        "format": "traffictwin.urban.protocol.v2",
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "protocol_sha256": SHA_C,
        "reference": "baseline",
        "plans": [{"plan": "baseline", "protocol": {}}, {"plan": "upgrade", "protocol": {}}],
        "groups": [{"zone_id": "zone-0", "group_set": "ward", "group": "north"}],
        "min_spans": 5,
        "run_count": 2,
        "expected_tasks": 8,
        "support": [support],
        "resolution": resolution,
    }
    service = {
        "plan": "upgrade",
        **KEY,
        "local_on_time": 1,
        "offered_local": 3,
        "offered_v2i": 5,
        "in_flight": 0,
        "channel_busy": 2,
    }
    return {
        "format": "traffictwin.urban.report.v2",
        "report_sha256": SHA_A,
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "limitations": "Exploratory placement simulation.",
        "protocol": protocol,
        "studies": [
            {"plan": "baseline", "report": _v1("rsu-1", on_time=2)},
            {"plan": "upgrade", "report": _v1("rsu-1", "rsu-2", on_time=3)},
        ],
        "service": [service],
        "site_load": [],
        "effects": [
            _inference("effects", "overall", status="available", n_units=6, holm_p_value=None),
            _inference("effects", "group", status="too_few_blocks", n_units=2, lower=None),
        ],
        "trace_means": [
            _inference("trace_means", "zone", zone_id="zone-0", stratum="weekday/am", block_id="b1")
        ],
    }


@pytest.fixture(autouse=True)
def validator(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record each report handed to the siting validator instead of importing it."""
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(siting_package, "_validate", lambda report: seen.append(report))
    return seen


def _members(raw: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _rows(raw: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(raw.decode())))


def _rezip(members: dict[str, bytes], *, reseal: bool = True, **options: int) -> bytes:
    """Write members as a forger would, re-signing checksums unless told not to."""
    members = dict(members)
    if reseal:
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
            info.compress_type = options.get("compression", zipfile.ZIP_STORED)
            archive.writestr(info, data)
    return target.getvalue()


# Export and round trip ----------------------------------------------------------------


def test_export_is_deterministic_closed_and_verifies(validator: list[dict[str, Any]]) -> None:
    report = _report()
    raw = export_siting(report)
    assert validator == [report]
    assert raw == export_siting(copy.deepcopy(report))
    members = _members(raw)
    assert set(members) == MEMBERS and len(MEMBERS) == 16
    assert json.loads(members["report.json"]) == report
    assert json.loads(members["protocol.json"]) == report["protocol"]
    assert json.loads(members["resolution.json"]) == report["protocol"]["resolution"]
    lines = members["checksums.sha256"].decode().splitlines()
    assert lines == [
        f"{hashlib.sha256(data).hexdigest()}  {name}"
        for name, data in sorted(members.items())
        if name != "checksums.sha256"
    ]
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
    assert [info.filename for info in infos] == sorted(MEMBERS)
    assert {(info.compress_type, info.date_time) for info in infos} == {
        (zipfile.ZIP_STORED, (1980, 1, 1, 0, 0, 0))
    }
    assert verify_siting(raw) == {
        "valid": True,
        "format": PACKAGE_FORMAT,
        "report_format": "traffictwin.urban.report.v2",
        "report_sha256": SHA_A,
        "protocol_sha256": SHA_C,
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "reference": "baseline",
        "plans": 2,
        "runs": 2,
    }
    assert validator[-1] == report  # verify validates the parsed report before comparing


def test_tables_flatten_plans_split_offers_and_encode_exactly() -> None:
    members = _members(export_siting(_report()))
    for name, columns in SITING_TABLES.items():
        assert _rows(members[f"{name}.csv"])[0] == [column.name for column in columns]
    assert _rows(members["site_load.csv"]) == [[c.name for c in SITING_TABLES["site_load"]]]
    runs = _rows(members["runs.csv"])
    assert runs[0] == ["plan", *(column.name for column in TABLES["runs"])]
    assert [row[0] for row in runs[1:]] == ["baseline", "upgrade"]
    assert runs[1][runs[0].index("outage")] == "false"
    assert runs[2][runs[0].index("on_time_rate")] == "0.75"
    assert _rows(members["class_counts.csv"])[0][:2] == ["plan", "trace"]
    cells = _rows(members["cells.csv"])
    header = cells[0]
    at = header.index("offered")
    assert header[at : at + 3] == ["offered", "offered_local", "offered_v2i"]
    split = [(row[0], row[header.index("ingress")], row[at + 1], row[at + 2]) for row in cells[1:]]
    assert split == [
        ("baseline", "", "3", "0"),
        ("baseline", "rsu-1", "0", "5"),
        ("upgrade", "", "3", "0"),
        ("upgrade", "rsu-1", "0", "5"),
    ]
    rates = [row[header.index("on_time_rate")] for row in cells[1:3]]
    assert rates == ["", "0.30000000000000004"]  # null is empty; floats are lossless
    support = _rows(members["support.csv"])
    assert support[1] == ["baseline", "1", "zone-0", "0", "900", "12.5", "3", "4", "true"]
    effects = _rows(members["effects.csv"])
    assert effects[0][:6] == ["plan", "reference", "scope", "zone_id", "group_set", "group"]
    assert [row[2:6] for row in effects[1:]] == [
        ["overall", "", "", ""],
        ["group", "", "ward", "north"],
    ]
    assert effects[1][effects[0].index("holm_p_value")] == ""
    assert _rows(members["zone_groups.csv"]) == [
        ["zone_id", "group_set", "group"],
        ["zone-0", "ward", "north"],
    ]
    assert _rows(members["trace_means.csv"])[1][:4] == ["upgrade", "baseline", "zone", "zone-0"]


def test_geojson_names_plans_and_methods_dictionary_is_readable() -> None:
    members = _members(export_siting(_report()))
    sites = json.loads(members["sites.geojson"])
    assert [(f["properties"]["plan"], f["properties"]["site_id"]) for f in sites["features"]] == [
        ("baseline", "rsu-1"),
        ("upgrade", "rsu-1"),
        ("upgrade", "rsu-2"),
    ]
    assert json.loads(members["zones.geojson"]) == ZONES
    methods = json.loads(members["methods.json"])
    assert members["methods.json"].count(b"\n") > 20  # indented for people
    assert methods["package_format"] == PACKAGE_FORMAT
    assert methods["plans"] == ["baseline", "upgrade"] and methods["reference"] == "baseline"
    assert methods["limitations"] == "Exploratory placement simulation."
    assert set(methods["members"]) == MEMBERS
    assert "not an anonymity" in methods["support"]
    units = {c["name"]: c["unit"] for c in methods["tables"]["site_load"]}
    assert units["busy_unit_s"] == "s" and units["utilisation"] == "fraction"


def test_package_holds_no_private_trace_material() -> None:
    raw = export_siting(_report())
    for secret in (b"trace-01", b"window_id", b"qa-01", b"contexts.json", b"mobility.csv"):
        assert secret not in raw


# Freeze files --------------------------------------------------------------------------


EAST = b"east,500150,5900050,180,2,3,1000,4"
LEAN = b"east,500150,5900050,180,1,3,1000,1"
GROUPS = b"zone_id,group_set,group\nr00c00,side,w\nr00c01,side,e\n"
PRIVATE = ("/home/", "https://", "file:", "trips.csv", "secret")


@functools.cache
def _trace() -> tuple[dict[str, bytes], bytes]:
    pytest.importorskip("pyproj")  # Zones and manifests are rebuilt with pyproj.
    from traffictwin.urban import api

    files = api.example_files()
    trace, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    return files, trace


@functools.cache
def _frozen() -> bytes:
    """A real two-plan v2 lock from the tiny synthetic example inputs."""
    from traffictwin.urban.siting import freeze_siting

    files, trace = _trace()
    lean = files["sites.csv"].replace(EAST, LEAN)
    protocol = freeze_siting(
        files["settings.json"],
        [trace],
        [("base", files["sites.csv"]), ("lean", lean)],
        classes=files["classes.csv"],
        groups=GROUPS,
        min_spans=1,
    )
    return canonical(protocol)


def _lock() -> dict[str, Any]:
    return dict(json.loads(_frozen()))


def _rehash(record: dict[str, Any]) -> None:
    record["protocol_sha256"] = digest({k: v for k, v in record.items() if k != "protocol_sha256"})


def _seal(protocol: dict[str, Any]) -> dict[str, Any]:
    """Re-sign every embedded plan protocol, then the lock, as a careful forger would."""
    for entry in protocol["plans"]:
        if isinstance(entry, dict) and isinstance(entry.get("protocol"), dict):
            _rehash(entry["protocol"])
    _rehash(protocol)
    return protocol


def _both(edit: Callable[[dict[str, Any]], object]) -> Callable[[dict[str, Any]], None]:
    """Apply one edit to the same field of every plan protocol."""

    def apply(protocol: dict[str, Any]) -> None:
        for entry in protocol["plans"]:
            edit(entry["protocol"])

    return apply


def test_freeze_files_writes_an_authentic_lock_that_run_siting_reads() -> None:
    protocol = _lock()
    files = freeze_files(protocol)
    assert protocol == _lock()  # the caller's object is not changed
    assert set(files) == {"protocol.json", "support.csv", "resolution.json"}
    assert files["protocol.json"] == _frozen() + b"\n"
    assert json.loads(files["resolution.json"]) == protocol["resolution"]
    support = _rows(files["support.csv"])
    assert support[0] == [column.name for column in SITING_TABLES["support"]]
    assert len(support) == 1 + len(protocol["support"])
    assert support[1][:4] == ["base", "1", "r00c00", "0"]
    from traffictwin.urban.siting_plan import prepare_siting

    rebuilt, _ = prepare_siting(files["protocol.json"], [_trace()[1]])
    assert canonical(rebuilt) == _frozen()


def _zone(protocol: dict[str, Any], value: object) -> None:
    protocol["support"][0]["zone_id"] = value


def _first(field: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda p: p["support"][0].update({field: value})


# Each edit is re-signed (plan protocols and lock), so only the deep check refuses it.
SEALED: list[Callable[[dict[str, Any]], object]] = [
    lambda p: p.update(note="added"),
    lambda p: p.pop("resolution"),
    lambda p: p.update(support="nope"),
    lambda p: p.update(plans=p["plans"][:1]),
    lambda p: p.update(plans=p["plans"][::-1]),
    lambda p: p["plans"][1].update(window="w-1"),
    lambda p: p["plans"][1].update(plan="Base"),
    lambda p: p.update(reference="lean"),
    lambda p: p.update(mobility_source_class="observed"),
    lambda p: p.update(min_spans=3),  # spans of 2 would then be low support
    lambda p: p.update(run_count=p["run_count"] + 1),
    lambda p: p.update(expected_tasks=p["expected_tasks"] + 1),
    lambda p: p["groups"].pop(),
    lambda p: p["groups"].append({"zone_id": "r00c00", "group_set": "other", "group": "w"}),
    lambda p: p["groups"][0].update(note="https://example.invalid/secret"),
    lambda p: p["resolution"].update(extra="x"),
    lambda p: p["resolution"].update(min_p=2.0),
    lambda p: p["resolution"].update(min_p=0.5),
    lambda p: p["resolution"].update(complete_blocks=1),
    lambda p: p["resolution"].update(note="All tests are significant."),
    lambda p: p["resolution"]["families"][0].update(tests=1),
    _both(lambda q: q.update(terms="/home/researcher/terms.pdf")),
    _both(lambda q: q["traces"][0].update(terms_reference="file:///home/trips.csv")),
    _both(lambda q: q["traces"][0].update(fleet_population="https://example.invalid/fleet")),
    _both(lambda q: q.update(zones_geojson_sha256="0" * 64)),
    _both(lambda q: q.update(epsg=4326)),
    _both(lambda q: q.update(epsg="32630")),
    _both(lambda q: q.update(run_count=-1)),
    _both(lambda q: q["design"]["settings"].update(rate=0.9)),
    lambda p: p["plans"][1]["protocol"]["design"]["settings"].update(repetitions=7),
    lambda p: p["plans"][1]["protocol"].update(software_version="0.0.1"),
    lambda p: p["plans"][1]["protocol"]["sites_geojson"]["features"].pop(),
    lambda p: _zone(p, "/home/researcher/trips.csv"),
    lambda p: _zone(p, "https://example.invalid/trips.csv"),
    lambda p: _zone(p, "r99c99"),
    lambda p: p["support"][0].update(extra=1),
    lambda p: p["support"][0].pop("spans"),
    lambda p: p["support"].pop(),
    lambda p: p["support"].append(copy.deepcopy(p["support"][0])),
    lambda p: p["support"].reverse(),
    lambda p: p["support"].insert(0, p["support"].pop(1)),
    _first("spans", True),
    _first("spans", -1),
    _first("span_s", "20"),
    _first("span_s", 20.0000001),
    _first("covered_s", 21.0),
    _first("low_support", "true"),
    _first("low_support", True),
    _first("expected_tasks", 26.0),
    _first("expected_tasks", None),
    _first("bin_start_us", 1),
    _first("trace", 2),
    _first("plan", "other"),
]


@pytest.mark.parametrize("edit", SEALED)
def test_freeze_files_refuses_resealed_forgeries_without_echoing_values(
    edit: Callable[[dict[str, Any]], object],
) -> None:
    protocol = _lock()
    edit(protocol)
    with pytest.raises(ValueError) as caught:
        freeze_files(_seal(protocol))
    message = str(caught.value)
    assert not any(text in message for text in PRIVATE)


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p.update(format="traffictwin.urban.protocol.v1"),
        lambda p: p.update(evidence="OBSERVED"),
        lambda p: p.update(protocol_sha256="secret"),
        lambda p: p.update(protocol_sha256="0" * 64),
        lambda p: p["support"][0].update(covered_s=float("nan")),
        lambda p: p.update(note=float("inf")),
        lambda p: p["support"][0].update(covered_s=19.0),
        lambda p: p["plans"][0]["protocol"]["traces"][0].update(qa_sha256="0" * 64),
    ],
)
def test_freeze_files_refuses_unsigned_or_non_finite_protocols(
    edit: Callable[[dict[str, Any]], object],
) -> None:
    protocol = _lock()
    edit(protocol)
    with pytest.raises(ValueError):
        freeze_files(protocol)


@pytest.mark.parametrize("value", [None, [], "protocol", 1])
def test_freeze_files_refuses_non_objects(value: object) -> None:
    with pytest.raises(ValueError):
        freeze_files(value)  # type: ignore[arg-type]


def test_freeze_files_refuses_a_fake_protocol_with_a_well_formed_digest() -> None:
    """The synthetic package fixture has the right shape but no authentic plans."""
    with pytest.raises(ValueError):
        freeze_files(_report()["protocol"])
    with pytest.raises(ValueError):
        freeze_files(_seal(_report()["protocol"]))


def test_freeze_files_keeps_the_saved_file_within_what_run_siting_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from traffictwin.urban.siting_plan import MAX_PROTOCOL

    assert siting_package.MAX_PROTOCOL_BYTES == MAX_PROTOCOL  # one size policy
    size = len(_frozen())
    monkeypatch.setattr(siting_package, "MAX_PROTOCOL_BYTES", size + 1)
    assert len(freeze_files(_lock())["protocol.json"]) == size + 1
    # Canonical text exactly at the cap would be saved one byte too long.
    monkeypatch.setattr(siting_package, "MAX_PROTOCOL_BYTES", size)
    with pytest.raises(ValueError, match="run_siting reads"):
        freeze_files(_lock())


# Export refusal ------------------------------------------------------------------------


def test_export_stops_when_the_siting_validator_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(report: dict[str, Any]) -> None:
        raise ValueError("Siting report is invalid")

    monkeypatch.setattr(siting_package, "_validate", refuse)
    with pytest.raises(ValueError, match="Siting report is invalid"):
        export_siting(_report())


SECRET = "=HYPERLINK(veh-9)"  # noqa: S105 - a label, not a password


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.update(format="traffictwin.urban.report.v1"),
        lambda r: r.update(evidence="OBSERVED"),
        lambda r: r["service"][0].update(window_id="w-7"),
        lambda r: r["service"][0].pop("channel_busy"),
        lambda r: r["service"][0].update(in_flight=1.0),
        lambda r: r["service"][0].update(outage="false"),
        lambda r: r["service"][0].update(policy=SECRET),
        lambda r: r["service"][0].update(policy="line\nbreak"),
        lambda r: r["service"][0].update(policy=""),
        lambda r: r["effects"][0].update(mean=float("nan")),
        lambda r: r["studies"][0]["report"]["runs"][0].update(plan="spoof"),
        lambda r: r["studies"][0]["report"]["cells"][0].update(offered=None),
        lambda r: r["studies"][0]["report"]["cells"][0].update(ingress=None),
        lambda r: r["studies"][1]["report"]["protocol"]["sites_geojson"]["features"][0][
            "properties"
        ].update(plan="other"),
        lambda r: r["studies"][1]["report"].update(zones_geojson={"type": "FeatureCollection"}),
        lambda r: r["studies"].reverse(),
        lambda r: r["studies"].pop(),
        lambda r: r["studies"][0].update(window="w-1"),
        lambda r: r["protocol"].pop("resolution"),
        lambda r: r["protocol"].pop("groups"),
        lambda r: r.pop("site_load"),
        lambda r: r.update(limitations=float("inf")),
    ],
)
def test_export_refuses_malformed_reports_without_echoing_values(
    edit: Callable[[dict[str, Any]], object],
) -> None:
    report = _report()
    edit(report)
    with pytest.raises(ValueError) as caught:
        export_siting(report)
    assert "veh-9" not in str(caught.value) and "w-" not in str(caught.value)


def test_export_caps_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(siting_package, "MAX_REPORT_BYTES", 1_000)
    with pytest.raises(ValueError, match="report.json exceeds"):
        export_siting(_report())


def test_size_caps_match_the_siting_check_at_the_exact_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Caps bound canonical JSON, as siting does; each member adds one newline."""
    from traffictwin.urban import siting, siting_plan

    assert siting_package.MAX_REPORT_BYTES == siting.MAX_REPORT
    assert siting_package.MAX_PROTOCOL_BYTES == siting_plan.MAX_PROTOCOL
    assert package.MAX_PACKAGE_BYTES == 220_000_000  # the shared cap is not raised
    report = _report()
    sizes = {
        "MAX_REPORT_BYTES": canonical(report),
        "MAX_PROTOCOL_BYTES": canonical(report["protocol"]),
    }
    for cap, text in sizes.items():
        monkeypatch.setattr(siting_package, cap, len(text))
        raw = export_siting(report)
        assert verify_siting(raw)["valid"] is True
        monkeypatch.setattr(siting_package, cap, len(text) - 1)
        with pytest.raises(ValueError, match="exceeds"):
            export_siting(report)
        with pytest.raises(ValueError, match="size caps"):
            verify_siting(raw)
        monkeypatch.setattr(siting_package, cap, 10**9)


def test_export_refuses_packages_over_the_shared_cap_with_advice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = export_siting(_report())
    monkeypatch.setattr(siting_package, "MAX_PACKAGE_BYTES", len(raw) // 2)
    with pytest.raises(ValueError, match="220 MB. Reduce the design or use wider bins"):
        export_siting(_report())


def _load(**values: object) -> dict[str, Any]:
    plain = {"string": "x", "integer": 0, "number": 0.5, "boolean": False}
    row = {column.name: plain[column.type] for column in SITING_TABLES["site_load"]}
    return {**row, **KEY, "plan": "upgrade", "site_id": "rsu-1", **values}


def test_site_load_utilisation_is_never_null() -> None:
    report = _report()
    report["site_load"] = [_load(utilisation=0.25)]
    rows = _rows(_members(export_siting(report))["site_load.csv"])
    assert rows[1][rows[0].index("utilisation")] == "0.25"
    report["site_load"] = [_load(utilisation=None)]
    with pytest.raises(ValueError, match=r"site_load row 1\.utilisation"):
        export_siting(report)


def test_methods_describe_support_and_load_semantics_exactly() -> None:
    methods = json.loads(_members(export_siting(_report()))["methods.json"])
    tables = {
        name: {column["name"]: column for column in columns}
        for name, columns in methods["tables"].items()
    }
    support = tables["support"]
    assert "Bin width" not in support["span_s"]["description"]
    assert "total represented vehicle seconds" in support["span_s"]["description"]
    assert "not the bin width" in support["span_s"]["description"]
    covered = support["covered_s"]["description"]
    assert "nominal coverage disc" in covered and "not measured radio coverage" in covered
    assert "simulated or synthetic" in covered
    assert "several spans" in support["spans"]["description"]
    assert "rate times span_s" in support["expected_tasks"]["description"]
    load = tables["site_load"]
    assert load["utilisation"]["nullable"] is False
    assert "never null" in load["utilisation"]["description"]
    assert "created in the bin" in load["arrivals"]["description"]
    assert "always 0" in tables["service"]["in_flight"]["description"]
    assert "creat" in methods["clocks"] and "clock bin" in methods["clocks"]
    assert "one newline" in methods["sizes"] and "220 MB" in methods["sizes"]
    assert "can exceed the bin width" in methods["support"]


# Verify refusal ------------------------------------------------------------------------


def test_every_sampled_byte_change_is_refused() -> None:
    raw = export_siting(_report())
    for position in range(0, len(raw), max(1, len(raw) // 97)):
        changed = bytearray(raw)
        changed[position] ^= 0x01
        with pytest.raises(ValueError):
            verify_siting(bytes(changed))
    with pytest.raises(ValueError):
        verify_siting(raw + b"\0")
    with pytest.raises(ValueError):
        verify_siting(b"\0" + raw)


def test_resealed_member_edits_are_refused() -> None:
    members = _members(export_siting(_report()))
    edits = {
        "runs.csv": members["runs.csv"].replace(b"baseline", b"upgrade", 1),
        "methods.json": members["methods.json"].replace(b"Exploratory", b"Confirmed!!"),
        "sites.geojson": members["sites.geojson"].replace(b'"plan"', b'"ward"'),
        "support.csv": members["support.csv"] + b"baseline,1,zone-0,0,900,1,1,1,true\n",
    }
    for name, content in edits.items():
        with pytest.raises(ValueError, match="canonical"):
            verify_siting(_rezip({**members, name: content}))
    # A consistent but unsigned ledger change is refused too.
    ledger = members["checksums.sha256"].replace(b"  ", b" *", 1)
    with pytest.raises(ValueError, match="canonical"):
        verify_siting(_rezip({**members, "checksums.sha256": ledger}, reseal=False))


def test_report_edits_need_validation_and_canonical_bytes(
    validator: list[dict[str, Any]],
) -> None:
    members = _members(export_siting(_report()))
    report = json.loads(members["report.json"])
    pretty = json.dumps(report, indent=1, sort_keys=True).encode()
    with pytest.raises(ValueError, match="canonical"):
        verify_siting(_rezip({**members, "report.json": pretty}))
    assert validator[-1] == report  # parsed report reaches the validator first
    report["limitations"] = "Changed."
    edited = package._json(report)
    with pytest.raises(ValueError, match="canonical"):
        verify_siting(_rezip({**members, "report.json": edited}))


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b'{"format": 1, "format": 2}',
        b"[1, 2]",
        b"\xff\xfe",
        b"[" * 100_000 + b"]" * 100_000,
    ],
)
def test_bad_report_json_is_refused_before_other_members(
    content: bytes, validator: list[dict[str, Any]]
) -> None:
    members = dict.fromkeys(MEMBERS, b"\0 untrusted")
    members["report.json"] = content
    with pytest.raises(ValueError, match="report.json"):
        verify_siting(_rezip(members))
    assert validator == []


def _archive(entries: list[tuple[str, bytes]], compression: int = zipfile.ZIP_STORED) -> bytes:
    target = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns on the duplicate entry
        with zipfile.ZipFile(target, "w", compression=compression) as archive:
            for name, data in entries:
                archive.writestr(name, data)
    return target.getvalue()


def test_unexpected_archives_are_refused_from_the_directory(
    validator: list[dict[str, Any]],
) -> None:
    members = _members(export_siting(_report()))
    validator.clear()
    entries = sorted(members.items())
    cases = [
        entries + [("extra.txt", b"x")],
        entries + [("report.json", members["report.json"])],
        [entry for entry in entries if entry[0] != "cells.csv"],
        [("../" + name if name == "report.json" else name, data) for name, data in entries],
        [("/" + name if name == "zones.geojson" else name, data) for name, data in entries],
    ]
    for case in cases:
        with pytest.raises(ValueError, match="members differ"):
            verify_siting(_archive(case))
    with pytest.raises(ValueError, match="stored"):
        verify_siting(_archive(entries, zipfile.ZIP_DEFLATED))
    for bad in (b"", b"PK\x03\x04 truncated", "text"):
        with pytest.raises(ValueError, match="readable|bytes"):
            verify_siting(bad)  # type: ignore[arg-type]
    assert validator == []


@pytest.mark.parametrize(
    ("cap", "value"),
    [("MAX_REPORT_BYTES", 100), ("MAX_PROTOCOL_BYTES", 100), ("MAX_PACKAGE_BYTES", 100)],
)
def test_size_caps_are_checked_before_reading(
    monkeypatch: pytest.MonkeyPatch, cap: str, value: int, validator: list[dict[str, Any]]
) -> None:
    raw = export_siting(_report())
    validator.clear()
    monkeypatch.setattr(siting_package, cap, value)
    with pytest.raises(ValueError, match="220 MB|size caps"):
        verify_siting(raw)
    assert validator == []


def test_real_v1_reports_flatten_with_their_own_columns() -> None:
    """Rows from the real v1 pipeline pass the encoder unchanged apart from the plan."""
    pytest.importorskip("pyproj")
    from traffictwin.urban import api

    files = api.example_files()
    trace, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    frozen = api.freeze_urban(
        files["settings.json"], [trace], files["sites.csv"], classes=files["classes.csv"]
    )
    v1 = api.run_urban(json.dumps(frozen).encode(), [trace])
    report = _report()
    for study in report["studies"]:
        study["report"] = copy.deepcopy(v1)
    members = _members(export_siting(report))
    cells = _rows(members["cells.csv"])
    assert len(cells) == 1 + 2 * len(v1["cells"])
    header = cells[0]
    offered = [int(row[header.index("offered")]) for row in cells[1:]]
    local = [int(row[header.index("offered_local")]) for row in cells[1:]]
    v2i = [int(row[header.index("offered_v2i")]) for row in cells[1:]]
    assert [a + b for a, b in zip(local, v2i, strict=True)] == offered
    assert len(_rows(members["runs.csv"])) == 1 + 2 * len(v1["runs"])
