"""Deterministic, verifiable export packages for urban trace study reports.

``export_package`` turns a report from ``traffictwin.urban.study.run_urban`` into
a ZIP of tidy CSV tables (optionally Parquet), GeoJSON, protocol, QA, methods,
limitations, a Data Package descriptor with a type and unit for every column,
checksums and optional RO-Crate metadata. ``verify_package`` rebuilds the report from
the tables, checks both digests and re-exports it: the package is valid only if
the re-encoding is byte-for-byte identical, so any changed byte is refused.

Everything stays in memory. Results are always ``SIMULATED_EXPLORATORY``; the
mobility source class is reported separately. Packages carry aggregate labels
only: no vehicle identifier, path, location trail, journey timestamp or input
row, and error messages never echo values.

Every embedded document has a closed schema matching what ``run_urban`` writes.
The protocol, its trace records, design, site and zone GeoJSON, the per-trace
QA of ``traffictwin.urban.mobility`` and the method description accept only
their defined keys, and every label in a table must name a declared policy,
variant, task class, block, stratum, site or zone. A re-hashed report with an
extra field, property or label is refused, as is a QA record whose sample counts
break the balance that ``traffictwin.urban.mobility`` enforces at import.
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
from datetime import date, datetime
from typing import Any, Final

from traffictwin.benchmark_json import unique_object
from traffictwin.env.study_plan import canonical, digest, read_record
from traffictwin.urban.design import Design
from traffictwin.urban.inference import (
    CONFIDENCE,
    EFFECT_COLUMNS,
    MINIMUM_BLOCKS,
    STATUSES,
    TRACE_MEAN_COLUMNS,
)
from traffictwin.urban.mobility import LIMITATIONS as TRACE_LIMITATIONS
from traffictwin.urban.mobility import MAX_INPUT_SAMPLES
from traffictwin.urban.mobility import _Qa as MobilityQa
from traffictwin.urban.spatial import OUTSIDE
from traffictwin.urban.study import LIMITATIONS as STUDY_LIMITATIONS

__all__ = [
    "MAX_PACKAGE_BYTES",
    "QA_FIELDS",
    "TABLES",
    "export_package",
    "load_verified_report",
    "verify_package",
]

REPORT_FORMAT: Final = "traffictwin.urban.report.v1"
PROTOCOL_FORMAT: Final = "traffictwin.urban.protocol.v1"
PACKAGE_FORMAT: Final = "traffictwin.urban.package.v1"
EVIDENCE: Final = "SIMULATED_EXPLORATORY"
SOURCE_CLASSES: Final = frozenset({"observed", "simulated", "synthetic"})
MAX_PACKAGE_BYTES: Final = 220_000_000
MAX_JSON_BYTES: Final = 16_000_000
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
PROTOCOL_KEYS: Final = frozenset(
    {
        "format", "software_version", "model_version", "evidence", "mobility_source_class",
        "epsg", "design", "traces", "run_count", "expected_tasks", "sites_geojson",
        "zones_geojson_sha256", "protocol_sha256",
    }
)  # fmt: skip
TRACE_DIGESTS: Final = (
    "terms_sha256",
    "source_sha256",
    "content_sha256",
    "execution_sha256",
    "manifest_sha256",
    "qa_sha256",
)
TRACE_KEYS: Final = frozenset(
    {
        "trace", "start_utc", "fleet_population", "penetration", "step_s", "gap_ceiling_s",
        "speed_flag_mps", "coordinates", *TRACE_DIGESTS,
    }
)  # fmt: skip
# The per-trace QA written by traffictwin.urban.mobility: aggregate counts, content
# digests, the projection record and its fixed limitations text, and nothing else.
QA_FORMAT: Final = "traffictwin.mobility.qa.v1"
QA_COUNTS: Final = (
    "input_samples", "kept_samples", "dropped_samples", "dropped_duplicate_samples",
    "dropped_off_grid_samples", "gaps", "speed_flags", "output_samples",
    "interpolated_samples", "vehicles", "spans",
)  # fmt: skip
QA_DIGESTS: Final = {  # QA field -> protocol trace field holding the same digest
    "source_sha256": "source_sha256",
    "manifest_sha256": "manifest_sha256",
    "trace_sha256": "content_sha256",
    "execution_trace_sha256": "execution_sha256",
}
QA_FIELDS: Final = frozenset({"format", *QA_COUNTS, *QA_DIGESTS, "projection", "limitations"})
PROJECTION_FIELDS: Final = frozenset(
    {"source_crs", "target_crs", "operation", "accuracy_m", "proj_version"}
)
METHOD_TEXT: Final = (
    "metric", "difference", "zone_metric", "unit", "weighting", "cross_stratum_rule",
    "interval_method", "test_method", "stratum_rows",
)  # fmt: skip
METHOD_KEYS: Final = frozenset(
    {
        *METHOD_TEXT, "holm_families", "statuses", "baseline", "strata", "n_blocks",
        "n_traces", "n_zones", "complete_blocks", "minimum_blocks", "confidence",
        "repetitions", "seed", "effect_columns", "trace_mean_columns", "extra_columns",
    }
)  # fmt: skip
STRATUM_KEYS: Final = frozenset({"stratum", "weight", "n_blocks"})
FEATURE_KEYS: Final = frozenset({"type", "geometry", "properties"})
GEOMETRY_KEYS: Final = frozenset({"type", "coordinates"})
COLLECTION_KEYS: Final = frozenset({"type", "features"})
NESTING: Final = {"Point": 0, "Polygon": 2, "MultiPolygon": 3}

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
STRATUM = re.compile(rf"{IDENTIFIER.pattern}/{IDENTIFIER.pattern}")
SHA256 = re.compile(r"[0-9a-f]{64}")
INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)")
INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")
START = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
FLEET = re.compile(r"[\w][\w .(),&-]{0,127}")  # As accepted by freeze_urban.
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,39}")
PROJ_VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}")
# PROJ operation names may contain '/', as in "WGS 84 / UTM zone 30N". No leading,
# trailing or doubled slash, backslash, colon, tilde or '@', so no path or URL.
OPERATION = re.compile(r"[A-Za-z0-9(][A-Za-z0-9 ,;'_.()+-]*(?:/[A-Za-z0-9 ,;'_.()+-]+)*")
PROSE = re.compile(r"(?:[A-Za-z0-9 ,;'_.()-]| / )+")  # Method text; '/' only as " / ".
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
        "checksums.sha256",
    }
)
PARQUET_MEMBERS: Final = frozenset(f"{name}.parquet" for name in TABLES)


# Report checks ---------------------------------------------------------------------


def _json(value: object) -> bytes:
    try:
        text = json.dumps(
            value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Report holds a value that is not finite JSON") from None
    return (text + "\n").encode("ascii")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _fields(value: object, keys: frozenset[str], where: str) -> dict[str, Any]:
    """Return ``value`` if it is an object with exactly ``keys``. Never name other keys."""
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f"{where} has missing or unrecognised fields")
    return value


def _is_int(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _is_number(value: object, low: float, high: float) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and low <= value <= high
    )


def _is_text(value: object, pattern: re.Pattern[str], limit: int = 64) -> bool:
    return isinstance(value, str) and len(value) <= limit and pattern.fullmatch(value) is not None


def _positions(value: object, depth: int) -> bool:
    """Nested non-empty lists of ``[longitude, latitude]`` pairs, ``depth`` levels deep."""
    if not isinstance(value, list) or not value:
        return False
    if depth == 0:
        return len(value) == 2 and _is_number(value[0], -180, 180) and _is_number(value[1], -90, 90)
    return all(_positions(item, depth - 1) for item in value)


def _properties(value: object, where: str, kinds: frozenset[str]) -> list[object]:
    """Check a FeatureCollection holding only plain geometry; return feature properties."""
    collection = _fields(value, COLLECTION_KEYS, where)
    features = collection["features"]
    if collection["type"] != "FeatureCollection" or not isinstance(features, list) or not features:
        raise ValueError(f"{where} must be a non-empty GeoJSON FeatureCollection")
    found = []
    for item in features:
        feature = _fields(item, FEATURE_KEYS, f"{where} feature")
        geometry = _fields(feature["geometry"], GEOMETRY_KEYS, f"{where} geometry")
        kind = geometry["type"]
        if (
            feature["type"] != "Feature"
            or not isinstance(kind, str)
            or kind not in kinds
            or not _positions(geometry["coordinates"], NESTING[kind])
        ):
            raise ValueError(f"{where} has an unexpected feature")
        found.append(feature["properties"])
    return found


def _check_zones(value: object) -> frozenset[str]:
    ids = []
    for properties in _properties(value, "Zones", frozenset({"Polygon", "MultiPolygon"})):
        zone = _fields(properties, frozenset({"zone_id"}), "Zone properties")["zone_id"]
        if not _is_text(zone, IDENTIFIER) or zone == OUTSIDE:
            raise ValueError("Zone identifiers must be plain labels")
        ids.append(zone)
    if len(set(ids)) != len(ids):
        raise ValueError("Zone identifiers repeat")
    return frozenset(ids)


def _check_design(value: object, zones_geojson: object) -> Design:
    try:
        design = read_record(Design, canonical(value))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Protocol design is not a valid urban study design") from None
    if design.model_dump(mode="json") != value or design.polygons not in (None, zones_geojson):
        raise ValueError("Protocol design has unrecognised fields or zones")
    return design


def _check_sites(value: object, design: Design, zones: frozenset[str]) -> frozenset[str]:
    found = _properties(value, "Protocol sites", frozenset({"Point"}))
    if len(found) != len(design.sites):
        raise ValueError("Protocol sites differ from the design sites")
    for site, properties in zip(design.sites, found, strict=True):
        zone = properties.get("zone_id") if isinstance(properties, dict) else None
        expected = {
            "site_id": site.rsu_id,
            "zone_id": zone,
            **site.model_dump(mode="json", exclude={"rsu_id", "zone_id"}),
        }
        if (
            not isinstance(zone, str)
            or zone not in zones | {OUTSIDE}
            or site.zone_id not in (None, zone)
            or properties != expected
        ):
            raise ValueError("Protocol sites differ from the design sites")
    return frozenset(site.rsu_id for site in design.sites)


def _check_trace(value: object, index: int) -> dict[str, Any]:
    trace = _fields(value, TRACE_KEYS, f"Protocol trace {index}")
    penetration, speed = trace["penetration"], trace["speed_flag_mps"]
    if not (
        _is_int(trace["trace"], index, index)
        and _is_text(trace["start_utc"], START)
        and _is_text(trace["fleet_population"], FLEET, 128)
        and (penetration == "unknown" or (_is_number(penetration, 0, 1) and penetration > 0))
        and _is_int(trace["step_s"], 1, 3600)
        and _is_int(trace["gap_ceiling_s"], 1, 86_400)
        and _is_number(speed, 0, 1000)
        and speed > 0
        and trace["coordinates"] in ("xy", "lonlat")
        and all(_is_text(trace[key], SHA256) for key in TRACE_DIGESTS)
    ):
        raise ValueError(f"Protocol trace {index} holds a value outside its schema")
    return trace


def _check_protocol(
    protocol: object, report: Mapping[str, Any]
) -> tuple[Design, list[dict[str, Any]], frozenset[str], frozenset[str]]:
    """Return the design, trace records, zone identifiers and site identifiers."""
    if not isinstance(protocol, dict) or protocol.get("format") != PROTOCOL_FORMAT:
        raise ValueError("Report must embed a frozen urban study protocol")
    body = {key: value for key, value in protocol.items() if key != "protocol_sha256"}
    claimed = protocol.get("protocol_sha256")
    if not isinstance(claimed, str) or claimed != digest(body):
        raise ValueError("Protocol digest does not match its content")
    _fields(protocol, PROTOCOL_KEYS, "Protocol")
    if protocol["evidence"] != EVIDENCE:
        raise ValueError(f"Protocol evidence must be {EVIDENCE}")
    if protocol["mobility_source_class"] != report["mobility_source_class"]:
        raise ValueError("Protocol and report disagree on the mobility source class")
    if protocol["zones_geojson_sha256"] != digest(report["zones_geojson"]):
        raise ValueError("Zones do not match the protocol digest")
    records = protocol["traces"]
    if not isinstance(records, list) or not 1 <= len(records) <= 10_000:
        raise ValueError("Protocol must list its traces")
    if not _is_int(protocol["run_count"], len(report["runs"]), len(report["runs"])):
        raise ValueError("Run table does not match the protocol run count")
    if not (
        _is_text(protocol["software_version"], VERSION, 40)
        and _is_text(protocol["model_version"], IDENTIFIER)
        and _is_int(protocol["epsg"], 1024, 32767)
        and _is_int(protocol["expected_tasks"], 0, COUNT)
    ):
        raise ValueError("Protocol holds an invalid version, EPSG code or task count")
    zones = _check_zones(report["zones_geojson"])
    design = _check_design(protocol["design"], report["zones_geojson"])
    sites = _check_sites(protocol["sites_geojson"], design, zones)
    traces = [_check_trace(record, index) for index, record in enumerate(records, 1)]
    if len(traces) != len(design.settings.contexts):
        raise ValueError("Protocol must list one trace per design context")
    return design, traces, zones, sites


def _check_projection(value: object, coordinates: str, epsg: int, where: str) -> None:
    if value is None and coordinates == "xy":
        return
    projection = _fields(value, PROJECTION_FIELDS, f"{where} projection")
    accuracy = projection["accuracy_m"]
    if not (
        coordinates == "lonlat"
        and projection["source_crs"] == "EPSG:4326"
        and projection["target_crs"] == f"EPSG:{epsg}"
        and _is_text(projection["operation"], OPERATION, 300)
        and (accuracy is None or _is_number(accuracy, 0, math.inf))
        and _is_text(projection["proj_version"], PROJ_VERSION, 40)
    ):
        raise ValueError(f"{where} projection holds a value outside its schema")


def _check_qa(qa: object, traces: list[dict[str, Any]], epsg: int) -> None:
    if not isinstance(qa, list) or len(qa) != len(traces):
        raise ValueError("QA must hold one object per protocol trace")
    for index, (item, trace) in enumerate(zip(qa, traces, strict=True), 1):
        where = f"QA for trace {index}"
        record = _fields(item, QA_FIELDS, where)
        if not (
            record["format"] == QA_FORMAT
            and all(_is_int(record[key], 0, MAX_INPUT_SAMPLES) for key in QA_COUNTS)
            and all(record[key] == trace[field] for key, field in QA_DIGESTS.items())
            and record["limitations"] == TRACE_LIMITATIONS
        ):
            raise ValueError(f"{where} holds a value outside its aggregate schema")
        _check_projection(record["projection"], trace["coordinates"], epsg, where)
        if trace["qa_sha256"] != digest(record):
            raise ValueError(f"{where} disagrees with its protocol digest")
        _check_balance(record, where)


def _check_balance(record: Mapping[str, Any], where: str) -> None:
    """Apply the mobility QA model, so counts no import could produce are refused.

    The model's own errors may quote input values, so they are replaced. Its JSON
    form must reproduce the record exactly: a value it had to coerce is refused.
    """
    try:
        raw = canonical(record)
        valid = canonical(read_record(MobilityQa, raw).model_dump(mode="json")) == raw
    except (ValueError, TypeError, RecursionError):
        valid = False
    if not valid:
        raise ValueError(f"{where} sample counts do not balance or are not in their exact form")


def _check_method(method: object, design: Design, traces: int, zones: int) -> None:
    item = _fields(method, METHOD_KEYS, "Method")
    settings = design.settings
    families, strata = item["holm_families"], item["strata"]
    if not (
        all(_is_text(item[key], PROSE, 400) for key in METHOD_TEXT)
        and isinstance(families, list)
        and len(families) <= 4
        and all(_is_text(family, PROSE, 400) for family in families)
        and item["statuses"] == STATUSES
        and item["baseline"] == settings.policies[0]
        and isinstance(strata, list)
        and all(
            isinstance(row, dict)
            and set(row) == STRATUM_KEYS
            and _is_int(row["n_blocks"], 0, traces)
            and isinstance(row["stratum"], str)
            for row in strata
        )
        and len(strata) == len(settings.weights)
        and {row["stratum"]: row["weight"] for row in strata} == settings.weights
        and _is_int(item["n_blocks"], 0, traces)
        and item["n_traces"] == traces
        and _is_int(item["n_zones"], 0, zones + 1)
        and type(item["complete_blocks"]) is bool
        and item["minimum_blocks"] == MINIMUM_BLOCKS
        and item["confidence"] == CONFIDENCE
        and item["repetitions"] == settings.repetitions
        and item["seed"] == settings.resampling_seed
        and item["effect_columns"] == list(EFFECT_COLUMNS)
        and item["trace_mean_columns"] == list(TRACE_MEAN_COLUMNS)
        and item["extra_columns"] == []
    ):
        raise ValueError("Method holds a value outside its schema")


def _labels(
    design: Design, zones: frozenset[str], sites: frozenset[str]
) -> dict[str, frozenset[object]]:
    """Declared values for every table label column."""
    settings = design.settings
    return {
        "policy": frozenset(settings.policies),
        "variant": frozenset(settings.variants),
        "age_ms": frozenset(settings.ages_ms),
        "task_class": frozenset(demand.name for demand in design.classes),
        "block_id": frozenset(context.block_id for context in settings.contexts),
        "stratum": frozenset({"", *settings.weights}),
        "zone_id": zones | {OUTSIDE, ""},
        "ingress": sites | {""},
    }


def _check_rows(
    name: str, rows: object, traces: int, labels: Mapping[str, frozenset[object]]
) -> None:
    columns = TABLES[name]
    names = {column.name for column in columns}
    if not isinstance(rows, list):
        raise ValueError(f"Report {name} must be a list of rows")
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != names:
            raise ValueError(f"{name}[{index}] has missing or unrecognised columns")
        for column in columns:
            value, allowed = row[column.name], labels.get(column.name)
            if not column.check(value, traces) or (allowed is not None and value not in allowed):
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
    design, traces, zones, sites = _check_protocol(report["protocol"], report)
    _check_qa(report["qa"], traces, report["protocol"]["epsg"])
    if report["baseline"] != design.settings.policies[0]:
        raise ValueError("Baseline must be the first declared policy")
    if report["limitations"] != STUDY_LIMITATIONS:
        raise ValueError("Limitations must be the standard urban study text")
    _check_method(report["method"], design, len(traces), len(zones))
    labels = _labels(design, zones, sites)
    for name in TABLES:
        _check_rows(name, report[name], len(traces), labels)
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


def _crate(
    report: Mapping[str, Any],
    members: Mapping[str, bytes],
    publication_date: str,
    license_text: str,
) -> bytes:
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
            "datePublished": publication_date,
            "license": license_text,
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
    # verify_package bounds the whole archive, headers and directory included.
    if target.getbuffer().nbytes > MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds 220 MB")
    return target.getvalue()


def _publication(publication_date: str | None, license_text: str | None) -> dict[str, str]:
    """Leave working copies unlicensed. Both statements come from the exporting researcher."""
    if publication_date is None and license_text is None:
        return {}
    if not isinstance(publication_date, str) or not isinstance(license_text, str):
        raise ValueError("Provide both a publication date and a license for an RO-Crate")
    try:
        if date.fromisoformat(publication_date).isoformat() != publication_date:
            raise ValueError
    except ValueError:
        raise ValueError("Publication date must be a valid YYYY-MM-DD date") from None
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,;()+_-]{0,239}", license_text)
        or license_text != license_text.strip()
    ):
        raise ValueError("Use a short license identifier or plain terms (1–240 characters)")
    return {"publication_date": publication_date, "license_text": license_text}


def export_package(
    report: dict[str, Any],
    *,
    parquet: bool = False,
    publication_date: str | None = None,
    license_text: str | None = None,
) -> bytes:
    """Return a deterministic ZIP for a checked report; raise ``ValueError`` otherwise."""
    publication = _publication(publication_date, license_text)
    checked = _check_report(report)
    data: dict[str, bytes] = {f"{name}.csv": _csv(name, checked[name]) for name in TABLES}
    identity = {**_identity(checked), **publication}
    if parquet:
        data.update({f"{name}.parquet": _parquet(name, checked[name]) for name in TABLES})
        import pyarrow

        identity["pyarrow_version"] = pyarrow.__version__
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
        "traffictwin": identity,
        "resources": [
            _resource(path, raw, MEDIA[path.rsplit(".", 1)[1]])
            for path, raw in sorted(data.items())
        ],
    }
    data["datapackage.json"] = _json(package)
    if publication:
        data["ro-crate-metadata.json"] = _crate(
            checked, data, publication["publication_date"], publication["license_text"]
        )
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
            if set(names) - {"ro-crate-metadata.json"} not in (
                BASE_MEMBERS,
                BASE_MEMBERS | PARQUET_MEMBERS,
            ):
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


def _verified(raw: bytes) -> tuple[dict[str, Any], dict[str, bytes], bool]:
    """Return the rebuilt report, the members and the Parquet flag of a valid package."""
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
    if parquet:
        try:
            import pyarrow
        except ImportError:
            raise ValueError("Parquet verification needs the pyarrow package") from None
        if identity.get("pyarrow_version") != pyarrow.__version__:
            raise ValueError(
                "For byte-exact verification use the PyArrow version in datapackage.json"
            )
    if (
        export_package(
            report,
            parquet=parquet,
            publication_date=identity.get("publication_date"),
            license_text=identity.get("license_text"),
        )
        != raw
    ):
        raise ValueError("Package differs from its canonical encoding")
    return report, members, parquet


def load_verified_report(raw: bytes) -> dict[str, Any]:
    """Return the report rebuilt from a package that passes ``verify_package``.

    The report is returned only after both digests, every schema check and the
    byte-exact re-export succeed, so it is the one report whose canonical package
    is exactly ``raw`` and whose ``report_sha256`` the package declares. Raises
    ``ValueError`` on any package ``verify_package`` refuses.
    """
    return _verified(raw)[0]


def verify_package(raw: bytes) -> dict[str, Any]:
    """Check a package fully in memory; return its identity or raise ``ValueError``."""
    report, members, parquet = _verified(raw)
    return {
        "valid": True,
        "report_sha256": report["report_sha256"],
        "protocol_sha256": report["protocol"]["protocol_sha256"],
        "evidence": EVIDENCE,
        "mobility_source_class": report["mobility_source_class"],
        "parquet": parquet,
        "ro_crate": "ro-crate-metadata.json" in members,
        "rows": {name: len(report[name]) for name in TABLES},
        "members": sorted(members),
    }
