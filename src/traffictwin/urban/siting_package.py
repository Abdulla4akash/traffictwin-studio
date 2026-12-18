"""Deterministic, verifiable aggregate packages for urban siting (v2) studies.

``freeze_files`` writes the researcher-facing files of a frozen siting protocol
after checking that it is exactly the authentic v2 lock: closed schema, embedded
v1 protocols, public zones, recomputed metadata and digest, and support rows.
``export_siting`` turns a report from ``traffictwin.urban.siting.run_siting``
into a stored ZIP (``traffictwin.urban.package.v2``) of the entire report and
protocol, tidy CSV tables, combined site and zone GeoJSON, a compact methods,
units and limitations dictionary and per-member SHA-256 checksums.

Every export first calls ``traffictwin.urban.siting.validate_siting_report``,
which owns the closed schemas, identities and recomputed statistics. This module
only flattens what that check accepted. ``verify_siting`` inspects nothing but the
ZIP directory before it reads ``report.json`` under a size cap, validates it and
re-exports it: the package is valid only if the canonical bytes are identical, so
any changed member, checksum line, ordering, timestamp or extra byte is refused.

Packages hold aggregates only: no trace bytes, file names, window identifiers or
journeys. Results are always ``SIMULATED_EXPLORATORY``. Error messages name
members and columns, never values. The v1 ``verify_package`` is unchanged.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from traffictwin.benchmark_json import unique_object
from traffictwin.urban.package import (
    FORMULA,
    KEY,
    MAX_PACKAGE_BYTES,
    SHA256,
    TABLES,
    Column,
    _category,
    _int,
    _json,
    _label,
    _num,
    _sha,
    _zip,
)

__all__ = [
    "MAX_PROTOCOL_BYTES",
    "MAX_REPORT_BYTES",
    "MEMBERS",
    "PACKAGE_FORMAT",
    "SITING_TABLES",
    "export_siting",
    "freeze_files",
    "verify_siting",
    "load_verified_siting",
]

PACKAGE_FORMAT: Final = "traffictwin.urban.package.v2"
REPORT_FORMAT: Final = "traffictwin.urban.report.v2"
PROTOCOL_FORMAT: Final = "traffictwin.urban.protocol.v2"
EVIDENCE: Final = "SIMULATED_EXPLORATORY"
MAX_REPORT_BYTES: Final = 160_000_000
MAX_PROTOCOL_BYTES: Final = 16_000_000
MAX_TEXT: Final = 256
PROTOCOL_KEYS: Final = frozenset(
    {
        "format", "reference", "plans", "groups", "evidence", "mobility_source_class",
        "min_spans", "run_count", "expected_tasks", "resolution", "support", "protocol_sha256",
    }
)  # fmt: skip
RESOLUTION_KEYS: Final = frozenset(
    {"n_blocks", "complete_blocks", "method", "min_p", "families", "note"}
)

COUNT = 2**53
PLAN = _label("plan", "Site plan (candidate) the row belongs to")
REFERENCE = _label("reference", "Reference site plan: the first declared plan")
TRACE = _int("trace", "index", "1-based trace position in the protocol", 1, 0)


def _count(name: str, description: str) -> Column:
    return _int(name, "count", description, 0, COUNT)


def _v1(name: str) -> dict[str, Column]:
    return {column.name: column for column in TABLES[name]}


def _inference(name: str) -> tuple[Column, ...]:
    """v1 inference columns, scoped to plan versus reference and to zone groups."""
    v1 = _v1(name)
    scope = _category(
        "scope", "overall run, one zone, or one zone group", "overall", "zone", "group"
    )
    mean = _num(
        "mean",
        "fraction_difference",
        "Candidate minus reference plan on-time fraction for the same policy and matched "
        "workload; null on a zero denominator",
        -1,
        1,
    )
    groups = (
        _label("group_set", "Zone group set; empty unless scope is group", empty=True),
        _label("group", "Zone group; empty unless scope is group", empty=True),
    )
    rest = [mean if column.name == "mean" else column for column in TABLES[name][2:]]
    return (PLAN, REFERENCE, scope, v1["zone_id"], *groups, *rest)


def _cells() -> tuple[Column, ...]:
    """v1 cells with the offered tasks split by whether they had an ingress site."""
    split = (
        _count("offered_local", "Tasks offered without an ingress site (local)"),
        _count("offered_v2i", "Tasks offered with an ingress site (V2I)"),
    )
    columns: list[Column] = [PLAN]
    for column in TABLES["cells"]:
        columns.append(column)
        if column.name == "offered":
            columns.extend(split)
    return tuple(columns)


SITING_TABLES: Final[dict[str, tuple[Column, ...]]] = {
    "support": (
        PLAN,
        TRACE,
        _label("zone_id", "Zone where spans were observed, or outside"),
        _int("bin_start_us", "us", "Bin start after the trace start", 0, 10**15),
        Column(
            "span_s",
            "number",
            "s",
            "Vehicle presence time in the zone and bin, summed over every span: total "
            "represented vehicle seconds, not the bin width",
            0,
            10**15,
        ),
        Column(
            "covered_s",
            "number",
            "s",
            "Part of span_s whose position lies inside at least one site's nominal coverage "
            "disc (edge included, overlaps counted once, outages not deducted). Geometry "
            "only, not measured radio coverage; positions come from the trace whatever its "
            "mobility_source_class, including simulated or synthetic traces",
            0,
            10**15,
        ),
        _count(
            "spans",
            "Spans with presence in the zone and bin, each counted once; one vehicle can "
            "contribute several spans",
        ),
        Column(
            "expected_tasks",
            "number",
            "count",
            "Expected Poisson task count, rate times span_s; not a realised count",
            0,
            COUNT,
        ),
        Column(
            "low_support",
            "boolean",
            "flag",
            "Fewer spans than min_spans; a support warning, not an anonymity guarantee",
        ),
    ),
    "effects": _inference("effects"),
    "trace_means": _inference("trace_means"),
    "service": (
        PLAN,
        *KEY,
        _count("local_on_time", "Tasks run locally and completed by their deadline"),
        _count("offered_local", "Tasks offered without an ingress site"),
        _count("offered_v2i", "Tasks offered with an ingress site"),
        _count(
            "in_flight",
            "V2I tasks that never reached an execution site; always 0 in a validated report "
            "because the simulator drains every task after the recording ends",
        ),
        _count("channel_busy", "Tasks dropped on a busy channel"),
    ),
    "site_load": (
        PLAN,
        *KEY,
        _label("site_id", "Execution site"),
        _int("bin_start_us", "us", "Bin start after the trace start", 0, 10**15),
        _count("arrivals", "Tasks created in the bin that reached this execution site"),
        _count("admitted", "Of arrivals, tasks admitted to the waiting room"),
        _count("rejected_queue_full", "Of arrivals, tasks rejected on a full waiting room"),
        _count("rejected_unavailable", "Of arrivals, tasks rejected by a site outage"),
        _count("forwarded_in", "Of arrivals, tasks whose ingress was another site"),
        _count("compute_completed", "Of admitted tasks, those whose computation finished"),
        _count("on_time", "Of completed tasks, those finished by their deadline"),
        Column(
            "busy_unit_s",
            "number",
            "s",
            "Compute unit seconds busy within this clock bin, clipped to the recording",
            0,
            10**15,
        ),
        Column(
            "utilisation",
            "number",
            "fraction",
            "busy_unit_s divided by the site's fixed units times the bin width; never null",
            0,
            1,
        ),
    ),
    "zone_groups": (
        _label("zone_id", "Zone"),
        _label("group_set", "Declared group set"),
        _label("group", "Group of the zone within the set"),
    ),
    "class_counts": (PLAN, *TABLES["class_counts"]),
    "runs": (PLAN, *TABLES["runs"]),
    "cells": _cells(),
}
JSON_MEMBERS: Final = (
    "report.json",
    "protocol.json",
    "resolution.json",
    "sites.geojson",
    "zones.geojson",
    "methods.json",
)
MEMBERS: Final = frozenset(
    {*JSON_MEMBERS, *(f"{name}.csv" for name in SITING_TABLES), "checksums.sha256"}
)
MEMBER_NOTES: Final = {
    "report.json": "The entire siting report; the package is rebuilt from it",
    "protocol.json": "The entire frozen siting protocol",
    "resolution.json": "Blocks, completeness and test method the protocol can resolve",
    "sites.geojson": "Every plan's sites; each feature names its plan",
    "zones.geojson": "Study zones shared by every plan",
    "methods.json": "This dictionary of methods, units, encodings and limitations",
    "checksums.sha256": "SHA-256 of every other member",
    **{f"{name}.csv": f"Tidy table {name}" for name in SITING_TABLES},
}
ENCODING: Final = (
    "UTF-8 CSV, comma separated, one header row, LF line ends. Headers are fixed even when "
    "a table is empty. An empty cell in a numeric or boolean column is null. Booleans are "
    "true or false. Numbers use the shortest text that round-trips the exact value. JSON "
    "members are ASCII with sorted keys."
)
ESTIMATE: Final = (
    "Effects and trace means are the candidate plan minus the reference plan on-time "
    "fraction for the same placement policy on the same matched workload."
)
SUPPORT_NOTE: Final = (
    "Support rows describe exposure, not outcomes. span_s sums the presence time of every "
    "span in the zone and bin, so it can exceed the bin width. covered_s uses nominal "
    "coverage discs, which are the same for observed, simulated and synthetic traces. "
    "low_support marks bins with fewer than min_spans spans. It warns about thin "
    "support and is not an anonymity or disclosure-control guarantee."
)
CLOCKS: Final = (
    "Site load counts belong to the bin in which each task was created, even when it is "
    "admitted or finishes later. busy_unit_s and utilisation use the clock bin."
)
SIZES: Final = (
    "report.json and protocol.json are canonical JSON plus one newline. Their caps apply "
    "to the canonical text, as in the siting check. A whole package, every member "
    "included, is capped at 220 MB. A report near its own cap may not fit."
)
NOT_CLAIMED: Final = (
    "A local aggregate package. It is not published data, does not carry an RO-Crate and "
    "makes no external validation claim."
)


# Encoding --------------------------------------------------------------------------


def _fits(column: Column, value: object) -> bool:
    """Exact JSON type only; the siting validator owns ranges and labels."""
    if value is None:
        return column.nullable
    if column.type == "boolean":
        return type(value) is bool
    if column.type == "integer":
        return type(value) is int
    if column.type == "number":
        return type(value) is int or (type(value) is float and value - value == 0)
    return (
        isinstance(value, str)
        and len(value) <= MAX_TEXT
        and (value != "" or column.empty)
        and not value.startswith(FORMULA)
        and value.isprintable()
    )


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value) if isinstance(value, float) else str(value)


def _table(name: str, rows: Iterable[Mapping[str, Any]]) -> bytes:
    columns = SITING_TABLES[name]
    names = [column.name for column in columns]
    keys = set(names)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(names)
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping) or set(row) != keys:
            raise ValueError(f"{name} row {index + 1} has missing or unrecognised columns")
        for column in columns:
            if not _fits(column, row[column.name]):
                raise ValueError(f"{name} row {index + 1}.{column.name} is invalid")
        writer.writerow([_cell(row[column]) for column in names])
    return buffer.getvalue().encode("utf-8")


def _object(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    return value


def _list(value: object, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{where} must be a list")
    return value


def _bounded(value: object, limit: int, where: str) -> bytes:
    """Apply the same byte budget to the CLI file, protocol reader and ZIP member."""
    raw = _json(value)
    if len(raw) > limit:
        raise ValueError(f"{where} exceeds {limit // 1_000_000} MB")
    return raw


def _check_resolution(value: object) -> dict[str, Any]:
    resolution = _object(value, "Protocol resolution")
    min_p = resolution.get("min_p")
    if not (
        set(resolution) == RESOLUTION_KEYS
        and type(resolution["n_blocks"]) is int
        and resolution["n_blocks"] >= 0
        and type(resolution["complete_blocks"]) is bool
        and isinstance(resolution["method"], str)
        and isinstance(resolution["note"], str)
        and (min_p is None or (type(min_p) is float and 0 <= min_p <= 1))
        and isinstance(resolution["families"], list)
        and all(isinstance(family, dict) for family in resolution["families"])
    ):
        raise ValueError("Protocol resolution has missing, unrecognised or invalid fields")
    return resolution


def _protocol(value: object) -> tuple[dict[str, Any], bytes]:
    protocol = _object(value, "Siting protocol")
    if protocol.get("format") != PROTOCOL_FORMAT or protocol.get("evidence") != EVIDENCE:
        raise ValueError(f"Expected a {PROTOCOL_FORMAT} protocol with {EVIDENCE} evidence")
    claimed = protocol.get("protocol_sha256")
    if not isinstance(claimed, str) or SHA256.fullmatch(claimed) is None:
        raise ValueError("Siting protocol lacks its digest")
    return protocol, _bounded(protocol, MAX_PROTOCOL_BYTES, "protocol.json")


def _public_zones(plan: dict[str, Any]) -> tuple[tuple[str, ...], object]:
    """Rebuild the public zone names and GeoJSON from a plan design, as freezing did."""
    from traffictwin.env.study_plan import canonical, read_record
    from traffictwin.urban.design import Design
    from traffictwin.urban.spatial import build_zones

    epsg = plan.get("epsg")
    if type(epsg) is not int or not 1024 <= epsg <= 32767:
        raise ValueError("Plan protocol holds an invalid EPSG code")
    try:
        design = read_record(Design, canonical(plan.get("design")))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Plan protocol design is not a valid urban study design") from None
    polygons = canonical(design.polygons) if design.polygons is not None else None
    zones = build_zones(epsg, grid=design.settings.grid, geojson=polygons)
    return tuple(zones.ids), zones.geojson


def _authentic(protocol: dict[str, Any]) -> None:
    """Require exactly the v2 lock ``freeze_siting`` would write for these public inputs.

    Every embedded v1 protocol passes the v1 package check against zones rebuilt
    from its own design. The plan metadata, groups, resolution and digest are then
    recomputed and compared canonically, and the support table is reconciled with
    the exposure check that ``validate_siting_report`` uses.
    """
    from traffictwin.env.model import MICROSECONDS
    from traffictwin.env.study_plan import canonical, digest
    from traffictwin.urban.contrasts import parse_groups
    from traffictwin.urban.package import _check_protocol
    from traffictwin.urban.siting_checks import _exposures
    from traffictwin.urban.siting_plan import MAX_RUNS, group_source, metadata
    from traffictwin.urban.spatial import OUTSIDE

    if set(protocol) - {"pairwise"} != PROTOCOL_KEYS:
        raise ValueError("Siting protocol has missing or unrecognised fields")
    entries = _list(protocol["plans"], "Protocol plans")
    if not 2 <= len(entries) <= 4:
        raise ValueError("A siting protocol holds 2 to 4 site plans")
    plans = []
    for item in entries:
        entry = _object(item, "Protocol plan")
        if set(entry) != {"plan", "protocol"}:
            raise ValueError("Protocol plan has missing or unrecognised fields")
        plans.append({"plan": entry["plan"], "protocol": entry["protocol"]})
    zones, geojson = _public_zones(_object(plans[0]["protocol"], "Plan protocol"))
    for entry in plans:
        # The v1 check binds each plan's digest, closed schema, design, sites and
        # trace records to the rebuilt zones; metadata then requires equal designs.
        body = _object(entry["protocol"], "Plan protocol")
        run_count = body.get("run_count")
        if type(run_count) is not int or not 0 <= run_count <= MAX_RUNS:
            raise ValueError("Plan protocol holds an invalid run count")
        shape = {
            "mobility_source_class": protocol["mobility_source_class"],
            "zones_geojson": geojson,
            "runs": range(run_count),
        }
        _check_protocol(body, shape)
    groups = parse_groups(group_source(_list(protocol["groups"], "Protocol groups")), zones)
    body, settings = metadata(
        plans, protocol["min_spans"], groups, zones, pairwise=protocol.get("pairwise", False)
    )
    body["support"] = protocol["support"]
    if canonical(protocol) != canonical({**body, "protocol_sha256": digest(body)}):
        raise ValueError("Siting protocol differs from the lock its plans and support imply")
    _exposures(protocol, settings, zones)
    # Freezing writes plan, trace, zone (declared, then outside) and bin order, and
    # run_siting refuses any other order, so a re-sorted table is not authentic.
    step = settings.bin_s * MICROSECONDS
    order = [
        (plan["plan"], trace, zone, start)
        for plan in plans
        for trace in range(1, len(settings.contexts) + 1)
        for zone in (*zones, OUTSIDE)
        for start in range(0, settings.duration_s * MICROSECONDS, step)
    ]
    found = [
        tuple(row[k] for k in ("plan", "trace", "zone_id", "bin_start_us"))
        for row in body["support"]
    ]
    if found != order:
        raise ValueError("Support rows are not in plan, trace, zone and bin order")


def freeze_files(protocol: dict[str, Any]) -> dict[str, bytes]:
    """Return ``protocol.json``, ``support.csv`` and ``resolution.json`` for a frozen protocol.

    The saved JSON includes its trailing newline in the protocol size limit.
    """
    checked, raw = _protocol(protocol)
    try:
        _authentic(checked)
        support = _table("support", checked["support"])
    except (AttributeError, IndexError, KeyError, OverflowError, RecursionError, TypeError):
        raise ValueError("Siting protocol does not match the frozen v2 schema") from None
    return {
        "protocol.json": raw,
        "support.csv": support,
        "resolution.json": _json(_check_resolution(checked["resolution"])),
    }


def _studies(report: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    studies = []
    for item in _list(report.get("studies"), "Report studies"):
        study = _object(item, "Report study")
        plan = study.get("plan")
        if set(study) != {"plan", "report"} or not isinstance(plan, str):
            raise ValueError("Report study has missing or unrecognised fields")
        studies.append((plan, _object(study["report"], "Plan report")))
    plans = [_object(item, "Protocol plan").get("plan") for item in report["protocol"]["plans"]]
    if not 2 <= len(studies) <= 4 or [plan for plan, _ in studies] != plans:
        raise ValueError("Report studies must follow the 2 to 4 protocol plans in order")
    return studies


def _with_plan(plan: str, rows: object, where: str) -> list[dict[str, Any]]:
    flat = []
    for row in _list(rows, where):
        record = _object(row, where)
        if "plan" in record:
            raise ValueError(f"{where} already has a plan column")
        flat.append({"plan": plan, **record})
    return flat


def _split(cell: dict[str, Any]) -> dict[str, Any]:
    offered, ingress = cell.get("offered"), cell.get("ingress")
    if type(offered) is not int or not isinstance(ingress, str):
        raise ValueError("cells row has an invalid offered count or ingress")
    local = offered if ingress == "" else 0
    return {**cell, "offered_local": local, "offered_v2i": offered - local}


def _sites(studies: Sequence[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    features = []
    for plan, study in studies:
        collection = _object(
            _object(study.get("protocol"), "Plan protocol").get("sites_geojson"), "Plan sites"
        )
        for item in _list(collection.get("features"), "Plan site features"):
            feature = _object(item, "Plan site feature")
            properties = _object(feature.get("properties"), "Plan site properties")
            if "plan" in properties:
                raise ValueError("Plan site properties already name a plan")
            features.append({**feature, "properties": {"plan": plan, **properties}})
    return {"type": "FeatureCollection", "features": features}


def _methods(report: Mapping[str, Any], studies: Sequence[tuple[str, Any]]) -> bytes:
    protocol = report["protocol"]
    resolution = protocol["resolution"]
    dictionary: dict[str, Any] = {
        "package_format": PACKAGE_FORMAT,
        "report_format": report["format"],
        "protocol_format": protocol["format"],
        "evidence": report["evidence"],
        "mobility_source_class": report["mobility_source_class"],
        "report_sha256": report["report_sha256"],
        "protocol_sha256": protocol["protocol_sha256"],
        "reference": protocol["reference"],
        "plans": [plan for plan, _ in studies],
        "min_spans": protocol["min_spans"],
        "run_count": protocol["run_count"],
        "expected_tasks": protocol["expected_tasks"],
        "estimate": ESTIMATE,
        "support": SUPPORT_NOTE,
        "clocks": CLOCKS,
        "sizes": SIZES,
        "resolution_method": resolution["method"],
        "resolution_note": resolution["note"],
        "limitations": report["limitations"],
        "encoding": ENCODING,
        "not_claimed": NOT_CLAIMED,
        "members": MEMBER_NOTES,
        "tables": {
            name: [
                {
                    "name": column.name,
                    "type": column.type,
                    "unit": column.unit,
                    "nullable": column.nullable,
                    "description": column.description,
                }
                for column in columns
            ]
            for name, columns in SITING_TABLES.items()
        },
    }
    if protocol.get("pairwise"):
        dictionary["pairwise"] = True
        dictionary["estimate"] = ESTIMATE + (
            " Each later plan is compared to every earlier one. The reference column "
            "gives the comparator for that row. Holm families include all declared pairs."
        )
        for columns in dictionary["tables"].values():
            for column in columns:
                if column["name"] == "reference":
                    column["description"] = "Earlier plan used for this matched comparison"
    text = json.dumps(dictionary, allow_nan=False, sort_keys=True, indent=2, ensure_ascii=True)
    return (text + "\n").encode("ascii")


def _validate(report: dict[str, Any]) -> None:
    """Deep check owned by the siting module; imported lazily to keep modules decoupled."""
    from traffictwin.urban.siting import (  # type: ignore[import-untyped, import-not-found, unused-ignore]
        validate_siting_report,
    )

    validate_siting_report(report)


def _members(report: dict[str, Any]) -> dict[str, bytes]:
    """Flatten a report the siting validator has accepted into the package members."""
    if report.get("format") != REPORT_FORMAT or report.get("evidence") != EVIDENCE:
        raise ValueError(f"Expected a {REPORT_FORMAT} report with {EVIDENCE} evidence")
    data = {"report.json": _bounded(report, MAX_REPORT_BYTES, "report.json")}
    protocol, data["protocol.json"] = _protocol(report.get("protocol"))
    studies = _studies(report)
    zones = studies[0][1].get("zones_geojson")
    if zones is None or any(study.get("zones_geojson") != zones for _, study in studies):
        raise ValueError("Every plan must share the study zones")
    tables: dict[str, list[Any]] = {
        "support": _list(protocol.get("support"), "Protocol support"),
        "zone_groups": _list(protocol.get("groups"), "Protocol groups"),
        **{
            name: _list(report.get(name), f"Report {name}")
            for name in ("effects", "trace_means", "service", "site_load")
        },
    }
    for name in ("runs", "class_counts", "cells"):
        tables[name] = [
            row for plan, study in studies for row in _with_plan(plan, study.get(name), name)
        ]
    tables["cells"] = [_split(cell) for cell in tables["cells"]]
    data.update({f"{name}.csv": _table(name, rows) for name, rows in tables.items()})
    data["resolution.json"] = _json(_check_resolution(protocol.get("resolution")))
    data["sites.geojson"] = _json(_sites(studies))
    data["zones.geojson"] = _json(zones)
    data["methods.json"] = _methods(report, studies)
    data["checksums.sha256"] = "".join(
        f"{_sha(raw)}  {path}\n" for path, raw in sorted(data.items())
    ).encode("ascii")
    return data


def export_siting(report: dict[str, Any]) -> bytes:
    """Validate a siting report, then return its deterministic aggregate package ZIP."""
    _validate(report)
    try:
        members = _members(report)
    except (KeyError, TypeError, AttributeError):
        raise ValueError("Report does not match the siting report schema") from None
    if sum(map(len, members.values())) > MAX_PACKAGE_BYTES:
        # The shared 220 MB package cap is not raised for siting. Tables repeat the
        # report, so a valid report close to its own cap can be too large to package.
        raise ValueError("Package exceeds 220 MB. Reduce the design or use wider bins")
    return _zip(members)


# Verification ----------------------------------------------------------------------


def _read_report(raw: bytes) -> object:
    """Check only the ZIP directory, then read and parse ``report.json`` under its cap."""
    if not isinstance(raw, bytes) or len(raw) > MAX_PACKAGE_BYTES:
        raise ValueError("Package must be bytes of at most 220 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or set(names) != MEMBERS:
                raise ValueError("Package members differ from the expected set")
            sizes = {info.filename: info.file_size for info in infos}
            if (
                any(info.compress_type != zipfile.ZIP_STORED for info in infos)
                or any(info.compress_size != info.file_size for info in infos)
                or sum(sizes.values()) > MAX_PACKAGE_BYTES
                or sizes["report.json"] > MAX_REPORT_BYTES
                or sizes["protocol.json"] > MAX_PROTOCOL_BYTES
            ):
                raise ValueError("Package members must be stored and within their size caps")
            text = archive.read("report.json")
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        EOFError,
        RuntimeError,
        NotImplementedError,
    ):
        raise ValueError("Package is not a readable ZIP archive") from None
    try:
        return json.loads(text.decode("utf-8"), object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise ValueError("report.json must be UTF-8 JSON with unique keys") from None


def load_verified_siting(raw: bytes) -> dict[str, Any]:
    """Read the report only after checking its arithmetic and exact package bytes."""
    report = _read_report(raw)
    if not isinstance(report, dict):
        raise ValueError("report.json must hold a siting report object")
    if export_siting(report) != raw:
        raise ValueError("Package differs from its canonical encoding")
    return report


def verify_siting(raw: bytes) -> dict[str, Any]:
    """Validate the embedded report and require the exact canonical package bytes."""
    report = load_verified_siting(raw)
    return {
        "valid": True,
        "format": PACKAGE_FORMAT,
        "report_format": report["format"],
        "report_sha256": report["report_sha256"],
        "protocol_sha256": report["protocol"]["protocol_sha256"],
        "evidence": EVIDENCE,
        "mobility_source_class": report["mobility_source_class"],
        "reference": report["protocol"]["reference"],
        "plans": len(report["studies"]),
        "runs": sum(len(study["report"]["runs"]) for study in report["studies"]),
    }
