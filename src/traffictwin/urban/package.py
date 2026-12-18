"""Deterministic, verifiable export packages for urban trace study reports.

``export_package`` turns a report from ``traffictwin.urban.study.run_urban`` into
a ZIP of tidy CSV tables (optionally Parquet), GeoJSON, protocol, QA, methods,
limitations, a Data Package descriptor with a type and unit for every column,
checksums and RO-Crate metadata. ``verify_package`` rebuilds the report from
the tables, checks both digests and re-exports it: the package is valid only if
the re-encoding is byte-for-byte identical, so any changed byte is refused.

Everything stays in memory. Results are always ``SIMULATED_EXPLORATORY``; the
mobility source class is reported separately. Packages carry aggregate labels
only: no vehicle identifier, path, location trail, journey timestamp or input
row, and error messages never echo values.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from traffictwin.benchmark_json import unique_object
from traffictwin.env.study_plan import canonical, digest

__all__ = [
    "MAX_PACKAGE_BYTES",
    "QA_COUNT_TOKENS",
    "QA_ID_TOKENS",
    "QA_SENSITIVE_TOKENS",
    "TABLES",
    "export_package",
    "verify_package",
]

REPORT_FORMAT: Final = "traffictwin.urban.report.v1"
PROTOCOL_FORMAT: Final = "traffictwin.urban.protocol.v1"
PACKAGE_FORMAT: Final = "traffictwin.urban.package.v1"
EVIDENCE: Final = "SIMULATED_EXPLORATORY"
SOURCE_CLASSES: Final = frozenset({"observed", "simulated", "synthetic"})
MAX_PACKAGE_BYTES: Final = 220_000_000
MAX_JSON_BYTES: Final = 16_000_000
MAX_QA_BYTES: Final = 1_000_000
MAX_LIMITATIONS: Final = 20_000
RO_CRATE_CONTEXT: Final = "https://w3id.org/ro/crate/1.3/context"
RO_CRATE_SPECIFICATION: Final = "https://w3id.org/ro/crate/1.3"
DATA_PACKAGE_PROFILE: Final = "https://datapackage.org/profiles/2.0/datapackage.json"
ZIP_TIME: Final = (1980, 1, 1, 0, 0, 0)
REPORT_KEYS: Final = frozenset(
    {
        "format",
        "protocol",
        "evidence",
        "mobility_source_class",
        "baseline",
        "limitations",
        "runs",
        "cells",
        "class_counts",
        "zones_geojson",
        "qa",
        "effects",
        "trace_means",
        "method",
        "report_sha256",
    }
)
# A QA key containing one of these underscore-separated tokens must also contain a
# QA_COUNT_TOKENS token and hold a number. Identifier tokens are refused outright.
QA_SENSITIVE_TOKENS: Final = frozenset(
    {
        "vehicle", "vehicles", "id", "ids", "path", "paths", "file", "files", "filename",
        "url", "uri", "trail", "trails", "trajectory", "trajectories", "track", "tracks",
        "journey", "journeys", "route", "routes", "lat", "lon", "latitude", "longitude",
        "x", "y", "position", "positions", "point", "points", "timestamp", "timestamps",
        "time", "times", "row", "rows", "raw", "sample", "samples", "example", "examples",
    }
)  # fmt: skip

QA_COUNT_TOKENS: Final = frozenset({"n", "count", "counts", "fraction", "share", "rate", "total"})
QA_ID_TOKENS: Final = frozenset({"id", "ids", "uid", "identifier", "identifiers"})

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
STRATUM = re.compile(rf"{IDENTIFIER.pattern}/{IDENTIFIER.pattern}")
SHA256 = re.compile(r"[0-9a-f]{64}")
INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)")
INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")
QA_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
QA_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}|[0-9]{2}:[0-9]{2}:[0-9]{2}")
FORMULA = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class Column:
    """One tidy column: JSON type, unit, value rule and whether null is allowed."""

    name: str
    type: str  # string | integer | number | boolean
    unit: str
    description: str
    low: float = 0
    high: float = 0
    choices: tuple[str, ...] = ()
    nullable: bool = False
    empty: bool = False  # string: "" allowed

    def check(self, value: object, traces: int) -> bool:
        if value is None:
            return self.nullable
        if self.type == "boolean":
            return type(value) is bool
        if self.type == "integer":
            high = traces if self.unit == "index" else self.high
            return type(value) is int and self.low <= value <= high
        if self.type == "number":
            return (
                isinstance(value, int | float)
                and not isinstance(value, bool)
                and math.isfinite(value)
                and self.low <= value <= self.high
            )
        if not isinstance(value, str) or (value == "" and self.empty):
            return value == "" and self.empty
        if value.startswith(FORMULA):
            return False
        return _string_rule(self.unit, value, self.choices)


def _string_rule(unit: str, value: str, choices: tuple[str, ...]) -> bool:
    if unit == "category":
        return value in choices
    if unit == "sha256":
        return SHA256.fullmatch(value) is not None
    if unit == "stratum":
        return STRATUM.fullmatch(value) is not None
    if unit in {"datetime_utc", "datetime_local"}:
        zone = "Z" if unit == "datetime_utc" else "[+-][0-9]{2}:[0-9]{2}"
        if not re.fullmatch(INSTANT.pattern + zone, value):
            return False
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
        return True
    return IDENTIFIER.fullmatch(value) is not None


def _int(name: str, unit: str, description: str, low: int, high: int) -> Column:
    return Column(name, "integer", unit, description, low, high)


def _num(name: str, unit: str, description: str, low: float, high: float) -> Column:
    return Column(name, "number", unit, description, low, high, nullable=True)


def _label(name: str, description: str, *, empty: bool = False) -> Column:
    return Column(name, "string", "identifier", description, empty=empty)


def _category(name: str, description: str, *choices: str) -> Column:
    return Column(name, "string", "category", description, choices=choices)


COUNT = 2**53
KEY = (
    _int("trace", "index", "1-based trace position in the protocol", 1, 0),
    _int("seed", "seed", "Workload random seed", -(2**63), 2**63 - 1),
    _label("policy", "Placement policy"),
    _int("age_ms", "ms", "Observation age", 0, 10**9),
    _label("variant", "Workload variant"),
    Column("outage", "boolean", "flag", "Run includes the declared RSU outage"),
)
COUNTS = (
    _int("offered", "count", "Tasks offered", 0, COUNT),
    _int("on_time", "count", "Tasks completed by their deadline", 0, COUNT),
    _int("dropped", "count", "Tasks dropped", 0, COUNT),
)
RATE = _num("on_time_rate", "fraction", "on_time / offered; null without offers", 0, 1)
RUN_STATUS = _category(
    "status", "complete, or no_offers when nothing was offered", "complete", "no_offers"
)
DIFFERENCE = "Policy minus baseline on-time fraction; null on a zero denominator"
SCOPE = _category("scope", "overall run or one zone", "overall", "zone")
TABLES: Final[dict[str, tuple[Column, ...]]] = {
    "runs": (
        *KEY,
        *COUNTS,
        RATE,
        RUN_STATUS,
        Column("tasks_sha256", "string", "sha256", "Digest binding the task inputs"),
        Column("scenario_sha256", "string", "sha256", "Digest of the simulated scenario"),
    ),
    "class_counts": (*KEY, _label("task_class", "Task class"), *COUNTS, RATE),
    "cells": (
        *KEY,
        _label("zone_id", "Zone where tasks were created, or outside"),
        _label("ingress", "Ingress site; empty when a task had none", empty=True),
        _int("bin_start_us", "us", "Bin start after the trace start", 0, 10**15),
        *COUNTS,
        _int("dropped_queue_full", "count", "Tasks dropped on a full queue", 0, COUNT),
        _int("dropped_rsu_unavailable", "count", "Tasks dropped by an RSU outage", 0, COUNT),
        _int("dropped_channel_busy", "count", "Tasks dropped on a busy channel", 0, COUNT),
        _int("dropped_other", "count", "Tasks dropped for another reason", 0, COUNT),
        RUN_STATUS,
        RATE,
        Column("bin_start_utc", "string", "datetime_utc", "Bin start, UTC"),
        Column("bin_start_local", "string", "datetime_local", "Bin start, study time zone"),
        _int("bin_s", "s", "Bin width", 1, 31 * 86_400),
    ),
    "trace_means": (
        SCOPE,
        _label("zone_id", "Zone; empty for the overall scope", empty=True),
        Column("stratum", "string", "stratum", "day_type/period"),
        _int("trace", "index", "1-based trace position in the protocol", 1, 0),
        _label("block_id", "Independent block"),
        *KEY[2:],
        _num("mean", "fraction_difference", DIFFERENCE, -1, 1),
    ),
    "effects": (
        SCOPE,
        _label("zone_id", "Zone; empty for the overall scope", empty=True),
        Column("stratum", "string", "stratum", "day_type/period; empty when weighted", empty=True),
        *KEY[2:],
        _num("mean", "fraction_difference", DIFFERENCE, -1, 1),
        _int("n_units", "count", "Independent blocks", 0, 10**6),
        _category(
            "status",
            "Estimate availability",
            "available",
            "too_few_blocks",
            "incomplete_blocks",
            "zero_denominator",
        ),
        _num("lower", "fraction_difference", "Lower bound of the 95% interval", -1, 1),
        _num("upper", "fraction_difference", "Upper bound of the 95% interval", -1, 1),
        _num("p_value", "probability", "Two-sided sign-flip p-value", 0, 1),
        _num("holm_p_value", "probability", "Holm-adjusted p-value; null for strata", 0, 1),
    ),
}
JSON_MEMBERS: Final = ("sites.geojson", "zones.geojson", "qa.json", "protocol.json", "methods.json")
BASE_MEMBERS: Final = frozenset(
    {
        *(f"{name}.csv" for name in TABLES),
        *JSON_MEMBERS,
        "limitations.txt",
        "datapackage.json",
        "ro-crate-metadata.json",
        "checksums.sha256",
    }
)
PARQUET_MEMBERS: Final = frozenset(f"{name}.parquet" for name in TABLES)


# Report checks ---------------------------------------------------------------------


def _json(value: object) -> bytes:
    try:
        text = json.dumps(value, allow_nan=False, sort_keys=True, indent=2, ensure_ascii=True)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Report holds a value that is not finite JSON") from None
    return (text + "\n").encode("ascii")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _feature_collection(value: object, where: str, properties: set[str] | None) -> None:
    if not isinstance(value, dict) or value.get("type") != "FeatureCollection":
        raise ValueError(f"{where} must be a GeoJSON FeatureCollection")
    features = value.get("features")
    if set(value) - {"type", "features"} or not isinstance(features, list):
        raise ValueError(f"{where} must hold only a features list")
    for feature in features:
        if (
            not isinstance(feature, dict)
            or set(feature) != {"type", "geometry", "properties"}
            or feature["type"] != "Feature"
            or not isinstance(feature["properties"], dict)
            or not isinstance(feature["geometry"], dict)
            or (properties is not None and set(feature["properties"]) != properties)
        ):
            raise ValueError(f"{where} has an unexpected feature")


def _qa_value(value: object, key: str, depth: int) -> None:
    tokens = set(key.split("_"))
    if tokens & QA_ID_TOKENS:
        raise ValueError(f"QA field {key} looks like an identifier and is not exported")
    numeric = value is None or isinstance(value, bool | int | float)
    if tokens & QA_SENSITIVE_TOKENS and not (numeric and tokens & QA_COUNT_TOKENS):
        raise ValueError(f"QA field {key} may hold only a count, share or rate")
    if numeric:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("QA holds a non-finite number")
        return
    if depth > 4:
        raise ValueError("QA is nested too deeply")
    if isinstance(value, str):
        if (
            len(value) > 200
            or any(mark in value for mark in ("/", "\\", "://"))
            or QA_TIME.search(value)
            or not value.isprintable()
        ):
            raise ValueError(f"QA field {key} holds text that may identify a journey or file")
    elif isinstance(value, list):
        if len(value) > 1000:
            raise ValueError(f"QA field {key} holds too many items")
        for item in value:
            _qa_value(item, key, depth + 1)
    elif isinstance(value, dict):
        _qa_object(value, depth + 1)
    else:
        raise ValueError("QA holds an unsupported value")


def _qa_object(value: Mapping[str, object], depth: int) -> None:
    for key, item in value.items():
        if not isinstance(key, str) or not QA_KEY.fullmatch(key):
            raise ValueError("QA keys must be lower-case snake_case names")
        _qa_value(item, key, depth)


def _check_qa(qa: object, protocol: Mapping[str, Any]) -> None:
    traces = protocol["traces"]
    if not isinstance(qa, list) or len(qa) != len(traces):
        raise ValueError("QA must hold one object per protocol trace")
    for index, (item, trace) in enumerate(zip(qa, traces, strict=True), 1):
        if not isinstance(item, dict) or len(canonical(item)) > MAX_QA_BYTES:
            raise ValueError(f"QA for trace {index} must be an object of at most 1 MB")
        _qa_object(item, 0)
        if not isinstance(trace, dict) or trace.get("qa_sha256") != digest(item):
            raise ValueError(f"QA for trace {index} disagrees with its protocol digest")


def _check_protocol(protocol: object, report: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(protocol, dict) or protocol.get("format") != PROTOCOL_FORMAT:
        raise ValueError("Report must embed a frozen urban study protocol")
    body = {key: value for key, value in protocol.items() if key != "protocol_sha256"}
    claimed = protocol.get("protocol_sha256")
    if not isinstance(claimed, str) or claimed != digest(body):
        raise ValueError("Protocol digest does not match its content")
    if protocol.get("evidence") != EVIDENCE:
        raise ValueError(f"Protocol evidence must be {EVIDENCE}")
    if protocol.get("mobility_source_class") != report["mobility_source_class"]:
        raise ValueError("Protocol and report disagree on the mobility source class")
    if protocol.get("zones_geojson_sha256") != digest(report["zones_geojson"]):
        raise ValueError("Zones do not match the protocol digest")
    traces = protocol.get("traces")
    if not isinstance(traces, list) or not 1 <= len(traces) <= 10_000:
        raise ValueError("Protocol must list its traces")
    if protocol.get("run_count") != len(report["runs"]):
        raise ValueError("Run table does not match the protocol run count")
    if not isinstance(protocol.get("software_version"), str):
        raise ValueError("Protocol must name its software version")
    _feature_collection(protocol.get("sites_geojson"), "Protocol sites", None)
    return protocol


def _check_rows(name: str, rows: object, traces: int) -> None:
    columns = TABLES[name]
    names = {column.name for column in columns}
    if not isinstance(rows, list):
        raise ValueError(f"Report {name} must be a list of rows")
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != names:
            raise ValueError(f"{name}[{index}] has missing or unrecognised columns")
        for column in columns:
            if not column.check(row[column.name], traces):
                raise ValueError(f"{name}[{index}].{column.name} is invalid")


def _check_report(report: object) -> dict[str, Any]:
    if not isinstance(report, dict) or set(report) != REPORT_KEYS:
        raise ValueError("Report has missing or unrecognised fields")
    if report["format"] != REPORT_FORMAT:
        raise ValueError(f"Report format must be {REPORT_FORMAT}")
    if report["evidence"] != EVIDENCE:
        raise ValueError(f"Study results are always {EVIDENCE}")
    source = report["mobility_source_class"]
    if not isinstance(source, str) or source not in SOURCE_CLASSES:
        raise ValueError("Mobility source class must be observed, simulated or synthetic")
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    try:
        expected = digest(body)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Report holds a value that is not finite JSON") from None
    if report["report_sha256"] != expected:
        raise ValueError("Report digest does not match its content")
    protocol = _check_protocol(report["protocol"], report)
    _feature_collection(report["zones_geojson"], "Zones", {"zone_id"})
    _check_qa(report["qa"], protocol)
    baseline, method, text = report["baseline"], report["method"], report["limitations"]
    if not isinstance(baseline, str) or not IDENTIFIER.fullmatch(baseline):
        raise ValueError("Baseline must be a policy identifier")
    if not isinstance(method, dict) or method.get("baseline") != baseline:
        raise ValueError("Method must describe the same baseline")
    if not isinstance(text, str) or not 0 < len(text) <= MAX_LIMITATIONS:
        raise ValueError("Limitations must be non-empty text")
    if not all(char.isprintable() or char == "\n" for char in text):
        raise ValueError("Limitations hold control characters")
    for name in TABLES:
        _check_rows(name, report[name], len(protocol["traces"]))
    return report


# Encoding --------------------------------------------------------------------------


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value) if isinstance(value, float) else str(value)


def _csv(name: str, rows: list[dict[str, Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    columns = [column.name for column in TABLES[name]]
    writer.writerow(columns)
    writer.writerows([_cell(row[column]) for column in columns] for row in rows)
    return buffer.getvalue().encode("utf-8")


def _parquet(name: str, rows: list[dict[str, Any]]) -> bytes:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise ValueError("Parquet export needs the pyarrow package") from None
    types = {"string": pa.string(), "integer": pa.int64(), "number": pa.float64()}
    fields, arrays = [], []
    for column in TABLES[name]:
        kind = types.get(column.type, pa.bool_())
        values = [row[column.name] for row in rows]
        if column.type == "number":
            values = [None if value is None else float(value) for value in values]
        metadata = {"unit": column.unit, "description": column.description}
        fields.append(pa.field(column.name, kind, nullable=column.nullable, metadata=metadata))
        arrays.append(pa.array(values, type=kind))
    table = pa.Table.from_arrays(arrays, schema=pa.schema(fields))
    sink = io.BytesIO()
    pq.write_table(table, sink, compression="snappy")
    return sink.getvalue()


def _field(column: Column) -> dict[str, Any]:
    field: dict[str, Any] = {
        "name": column.name,
        "type": column.type,
        "unit": column.unit,
        "description": column.description,
        "constraints": {"required": not column.nullable},
        "missingValues": [""] if column.nullable else [],
    }
    if column.type == "boolean":
        field.update(trueValues=["true"], falseValues=["false"])
    if column.choices:
        field["constraints"]["enum"] = list(column.choices)
    if column.type in {"integer", "number"} and column.unit != "index":
        field["constraints"].update(minimum=column.low, maximum=column.high)
    return field


def _schema(name: str) -> dict[str, Any]:
    return {"fields": [_field(column) for column in TABLES[name]]}


def _resource(path: str, raw: bytes, media: str) -> dict[str, Any]:
    stem, suffix = path.rsplit(".", 1)
    item: dict[str, Any] = {
        "name": f"{stem}-{suffix}",
        "path": path,
        "mediatype": media,
        "bytes": len(raw),
        "hash": f"sha256:{_sha(raw)}",
    }
    if stem in TABLES:
        item.update(format=suffix, schema=_schema(stem))
        if suffix == "csv":
            item.update(encoding="utf-8", dialect={"delimiter": ",", "header": True})
    return item


MEDIA: Final = {
    "csv": "text/csv",
    "parquet": "application/vnd.apache.parquet",
    "geojson": "application/geo+json",
    "json": "application/json",
    "txt": "text/plain",
}


def _identity(report: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "package_format": PACKAGE_FORMAT,
        "report_format": report["format"],
        "report_sha256": report["report_sha256"],
        "protocol_sha256": report["protocol"]["protocol_sha256"],
        "evidence": report["evidence"],
        "mobility_source_class": report["mobility_source_class"],
        "baseline": report["baseline"],
    }


def _crate(report: Mapping[str, Any], members: Mapping[str, bytes]) -> bytes:
    files = [
        {
            "@id": path,
            "@type": "File",
            "name": path,
            "encodingFormat": MEDIA[path.rsplit(".", 1)[1]],
            "contentSize": len(raw),
            "sha256": _sha(raw),
        }
        for path, raw in sorted(members.items())
    ]
    graph = [
        {
            "@id": "ro-crate-metadata.json",
            "@type": "CreativeWork",
            "about": {"@id": "./"},
            "conformsTo": {"@id": RO_CRATE_SPECIFICATION},
        },
        {
            "@id": "./",
            "@type": "Dataset",
            "name": "TrafficTwin urban trace study (simulated exploratory)",
            "description": (
                f"Aggregate {EVIDENCE} placement study on {report['mobility_source_class']} "
                "mobility. No trajectories, vehicle identifiers or raw inputs are included."
            ),
            "identifier": f"urn:sha256:{report['report_sha256']}",
            "keywords": ["TrafficTwin", EVIDENCE, report["mobility_source_class"]],
            "hasPart": [{"@id": item["@id"]} for item in files],
            "mentions": [{"@id": "#traffictwin"}],
        },
        {
            "@id": "#traffictwin",
            "@type": "SoftwareApplication",
            "name": "TrafficTwin",
            "version": report["protocol"]["software_version"],
        },
        *files,
    ]
    return _json({"@context": RO_CRATE_CONTEXT, "@graph": graph})


def _zip(members: Mapping[str, bytes]) -> bytes:
    if sum(map(len, members.values())) > MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds 220 MB")
    target = io.BytesIO()
    with zipfile.ZipFile(target, mode="w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, raw)
    return target.getvalue()


def export_package(report: dict[str, Any], *, parquet: bool = False) -> bytes:
    """Return a deterministic ZIP for a checked report; raise ``ValueError`` otherwise."""
    checked = _check_report(report)
    data: dict[str, bytes] = {f"{name}.csv": _csv(name, checked[name]) for name in TABLES}
    if parquet:
        data.update({f"{name}.parquet": _parquet(name, checked[name]) for name in TABLES})
    data["sites.geojson"] = _json(checked["protocol"]["sites_geojson"])
    data["zones.geojson"] = _json(checked["zones_geojson"])
    data["qa.json"] = _json(checked["qa"])
    data["protocol.json"] = _json(checked["protocol"])
    data["methods.json"] = _json(checked["method"])
    data["limitations.txt"] = (checked["limitations"] + "\n").encode("utf-8")
    package = {
        "$schema": DATA_PACKAGE_PROFILE,
        "name": "traffictwin-urban-study",
        "id": f"urn:sha256:{checked['report_sha256']}",
        "title": "TrafficTwin urban trace study (simulated exploratory)",
        "traffictwin": _identity(checked),
        "resources": [
            _resource(path, raw, MEDIA[path.rsplit(".", 1)[1]])
            for path, raw in sorted(data.items())
        ],
    }
    data["datapackage.json"] = _json(package)
    data["ro-crate-metadata.json"] = _crate(checked, data)
    data["checksums.sha256"] = "".join(
        f"{_sha(raw)}  {path}\n" for path, raw in sorted(data.items())
    ).encode("ascii")
    return _zip(data)


# Verification ----------------------------------------------------------------------


def _read_members(raw: bytes) -> dict[str, bytes]:
    if not isinstance(raw, bytes) or len(raw) > MAX_PACKAGE_BYTES:
        raise ValueError("Package must be bytes of at most 220 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise ValueError("Package repeats a member")
            if set(names) not in (BASE_MEMBERS, BASE_MEMBERS | PARQUET_MEMBERS):
                raise ValueError("Package members differ from the expected set")
            if sum(info.file_size for info in infos) > MAX_PACKAGE_BYTES or any(
                info.compress_type != zipfile.ZIP_STORED for info in infos
            ):
                raise ValueError("Package members must be stored and at most 220 MB in total")
            return {info.filename: archive.read(info) for info in infos}
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        EOFError,
        RuntimeError,
        NotImplementedError,
    ):
        raise ValueError("Package is not a readable ZIP archive") from None


def _load(raw: bytes, where: str) -> object:
    if len(raw) > MAX_PACKAGE_BYTES:
        raise ValueError(f"{where} is too large")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        canonical(value)
    except (ValueError, RecursionError, OverflowError):
        raise ValueError(f"{where} must be finite UTF-8 JSON with unique keys") from None
    return value


def _parse_cell(column: Column, text: str, where: str) -> object:
    if text == "" and column.type != "string":
        return None
    if column.type == "string":
        return text
    if column.type == "boolean":
        if text not in {"true", "false"}:
            raise ValueError(f"{where} must be true or false")
        return text == "true"
    if INTEGER.fullmatch(text) and len(text) <= 24:
        return int(text)
    if column.type == "number" and len(text) <= 32:
        try:
            value = float(text)
        except ValueError:
            value = math.nan
        if math.isfinite(value) and repr(value) == text:
            return value
    raise ValueError(f"{where} is not a canonical {column.type}")


def _parse_table(name: str, raw: bytes) -> list[dict[str, Any]]:
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
        lines = list(reader)
    except (UnicodeDecodeError, csv.Error):
        raise ValueError(f"{name}.csv is not valid UTF-8 CSV") from None
    columns = TABLES[name]
    if not lines or lines[0] != [column.name for column in columns]:
        raise ValueError(f"{name}.csv columns differ from the declared schema")
    rows = []
    for index, line in enumerate(lines[1:]):
        if len(line) != len(columns):
            raise ValueError(f"{name}.csv row {index + 1} has the wrong number of fields")
        rows.append(
            {
                column.name: _parse_cell(column, text, f"{name}.csv row {index + 1}.{column.name}")
                for column, text in zip(columns, line, strict=True)
            }
        )
    return rows


def _check_descriptor(package: object, members: Mapping[str, bytes]) -> dict[str, Any]:
    if not isinstance(package, dict) or not isinstance(package.get("traffictwin"), dict):
        raise ValueError("datapackage.json lacks the TrafficTwin identity")
    resources = package.get("resources")
    if not isinstance(resources, list):
        raise ValueError("datapackage.json lacks resources")
    seen: set[str] = set()
    for resource in resources:
        path = resource.get("path") if isinstance(resource, dict) else None
        if not isinstance(path, str) or path not in members or path in seen:
            raise ValueError("datapackage.json lists an unknown or repeated resource")
        seen.add(path)
        stem = path.rsplit(".", 1)[0]
        if stem in TABLES and resource.get("schema") != _schema(stem):
            raise ValueError(
                f"datapackage.json schema for {path} differs from the expected names, "
                "types and units"
            )
    identity: dict[str, Any] = package["traffictwin"]
    if identity.get("package_format") != PACKAGE_FORMAT or identity.get("evidence") != EVIDENCE:
        raise ValueError("datapackage.json has a forged or unknown identity")
    return identity


def verify_package(raw: bytes) -> dict[str, Any]:
    """Check a package fully in memory; return its identity or raise ``ValueError``."""
    members = _read_members(raw)
    listed: dict[str, str] = {}
    for line in members["checksums.sha256"].decode("ascii", "replace").split("\n")[:-1]:
        hexdigest, _, path = line.partition("  ")
        if path in listed or not SHA256.fullmatch(hexdigest):
            raise ValueError("checksums.sha256 is malformed")
        listed[path] = hexdigest
    if listed != {path: _sha(data) for path, data in members.items() if path != "checksums.sha256"}:
        raise ValueError("Checksums do not match the package members")
    identity = _check_descriptor(_load(members["datapackage.json"], "datapackage.json"), members)
    limitations = members["limitations.txt"].decode("utf-8", "replace")
    if not limitations.endswith("\n"):
        raise ValueError("limitations.txt must end with one newline")
    report: dict[str, Any] = {
        "format": identity.get("report_format"),
        "protocol": _load(members["protocol.json"], "protocol.json"),
        "evidence": identity.get("evidence"),
        "mobility_source_class": identity.get("mobility_source_class"),
        "baseline": identity.get("baseline"),
        "limitations": limitations[:-1],
        "zones_geojson": _load(members["zones.geojson"], "zones.geojson"),
        "qa": _load(members["qa.json"], "qa.json"),
        "method": _load(members["methods.json"], "methods.json"),
        "report_sha256": identity.get("report_sha256"),
    }
    for name in TABLES:
        report[name] = _parse_table(name, members[f"{name}.csv"])
    protocol = report["protocol"]
    sites = protocol.get("sites_geojson") if isinstance(protocol, dict) else None
    if _load(members["sites.geojson"], "sites.geojson") != sites:
        raise ValueError("sites.geojson differs from the protocol sites")
    _check_report(report)  # Includes both digests.
    parquet = "runs.parquet" in members
    if export_package(report, parquet=parquet) != raw:
        raise ValueError("Package differs from its canonical encoding")
    return {
        "valid": True,
        "report_sha256": report["report_sha256"],
        "protocol_sha256": report["protocol"]["protocol_sha256"],
        "evidence": EVIDENCE,
        "mobility_source_class": report["mobility_source_class"],
        "parquet": parquet,
        "rows": {name: len(report[name]) for name in TABLES},
        "members": sorted(members),
    }
