"""Disclosure-risk inventory for a ``traffictwin.urban.report.v1`` before it is shared.

``disclosure_review`` reads a report and counts what in it could point at a vehicle,
a place or a moment: sparse rows, exact dates, clock-time bins, coordinates, labels
and vehicle counts. It never changes the report and never repeats a label, coordinate,
time, identifier, free text or row value; the only report content it echoes is the
public ``report_sha256`` after checking it against the report body. The result is a
risk inventory to support a human decision, not a disclosure-control decision.
"""

from __future__ import annotations

import re
from typing import Any, Final

from traffictwin.env.model import EVIDENCE_LABEL
from traffictwin.env.study_plan import digest

__all__ = ["REVIEW_FORMAT", "disclosure_review"]

REVIEW_FORMAT: Final = "traffictwin.urban.disclosure_review.v1"
REPORT_FORMAT: Final = "traffictwin.urban.report.v1"
SOURCE_CLASSES: Final = ("observed", "simulated", "synthetic")
MIN_THRESHOLD: Final = 2
MAX_THRESHOLD: Final = 1000
MAX_ROWS: Final = 1_000_000
MAX_COUNT: Final = 2**53
SHA256: Final = re.compile(r"[0-9a-f]{64}")

WARNINGS: Final = {
    "single_vehicle": (
        "At least one trace holds a single vehicle. Every count, cell and run total then "
        "describes the movements and timing of that one vehicle."
    ),
    "sparse": (
        "Some rows have a positive count below the threshold. Small nonzero counts are the "
        "main disclosure risk; zero rows also reveal where and when no vehicle was present."
    ),
    "locations": (
        "The report includes exact site coordinates and zone or grid geometry. A cell with "
        "offered tasks places at least one vehicle in that zone during that bin."
    ),
    "clock": (
        "The report includes recorded dates and clock-time bin starts in UTC and local time. "
        "With the locations these can show when a vehicle was where."
    ),
    "difference": (
        "Run totals, task-class totals and cells overlap, and repeated or overlapping "
        "releases (other bins, zones, dates, policies or reruns) can be subtracted to "
        "isolate small counts that no single table shows. Review all releases together."
    ),
    "observed": (
        "The mobility source class is observed, so counts derive from recorded movements "
        "of real vehicles."
    ),
}
LIMITATIONS: Final = (
    "A risk inventory of one report, not a de-identification, a disclosure-control decision "
    "or approval to share. Task counts are simulated workload, not counts of people or "
    "vehicles, yet tasks arise only where a vehicle was, so a positive count reveals "
    "presence. Thresholds apply to offered tasks and to vehicles in the import QA; on-time "
    "and drop counts within a row derive from the same tasks and are not checked "
    "separately. The review cannot see other releases, outside data, the private trace or "
    "who will receive the report. The report is not changed."
)
NEXT_STEPS: Final = (
    "Coarsen the design rather than editing exported tables, which breaks verification: "
    "use a wider bin_s, larger grid cells or fewer zones, then freeze and run again.",
    "In any derived table you share, suppress or merge rows below the threshold and check "
    "that totals cannot recover them.",
    "Leave out exact site coordinates, dates and the fleet label where the audience does "
    "not need them.",
    "Keep a list of every release made from the same traces and review them together.",
    "Run this review on the new report, compare report_sha256 and check the counts fell.",
    "For observed mobility, ask the data owner or your disclosure-control contact before sharing.",
)


def _list(value: object, where: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise ValueError(f"Report {where} must be a list of at most {MAX_ROWS} rows")
    if not all(isinstance(row, dict) for row in value):
        raise ValueError(f"Report {where} must hold only objects")
    return value


def _object(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"Report {where} must be an object")
    return value


def _counts(rows: list[dict[str, Any]], field: str, where: str) -> list[int]:
    values = [row.get(field) for row in rows]
    for value in values:
        if type(value) is not int or not 0 <= value <= MAX_COUNT:
            raise ValueError(f"Report {where}.{field} must hold non-negative whole numbers")
    return values  # type: ignore[return-value]


def _check(scope: str, unit: str, counts: list[int], threshold: int) -> dict[str, Any]:
    positive = [count for count in counts if count > 0]
    return {
        "scope": scope,
        "unit": unit,
        "rows": len(counts),
        "empty": len(counts) - len(positive),
        "below_threshold": sum(count < threshold for count in positive),
        "min_positive": min(positive) if positive else None,
    }


def _features(value: object, where: str) -> list[dict[str, Any]]:
    return _list(_object(value, where).get("features"), f"{where}.features")


def _labels(report: dict[str, Any], protocol: dict[str, list[dict[str, Any]]]) -> int:
    """Distinct non-empty label strings per field, counted and never returned."""
    tables = ("runs", "cells", "class_counts", "trace_means", "effects")
    sources: list[tuple[list[dict[str, Any]], tuple[str, ...]]] = [
        *(
            (report[name], ("policy", "variant", "zone_id", "ingress", "task_class"))
            for name in tables
        ),
        (report["trace_means"], ("block_id", "stratum")),
        (protocol["traces"], ("fleet_population",)),
        (protocol["contexts"], ("block_id", "day_type", "period")),
        ([f.get("properties") or {} for f in protocol["sites"]], ("site_id", "zone_id")),
        ([f.get("properties") or {} for f in protocol["zones"]], ("zone_id",)),
    ]
    seen = {
        (field, value)
        for rows, fields in sources
        for row in rows
        for field in fields
        if isinstance(value := row.get(field), str) and value
    }
    return len(seen)


def disclosure_review(report: dict[str, Any], *, min_offers: int = 5) -> dict[str, Any]:
    """Count disclosure risks in a v1 urban report without repeating any of its content.

    ``min_offers`` is the smallest positive count treated as not sparse, a whole number
    from 2 to 1000. Invalid input raises ``ValueError`` with a message free of values.
    """
    if type(min_offers) is not int or not MIN_THRESHOLD <= min_offers <= MAX_THRESHOLD:
        raise ValueError(
            f"min_offers must be a whole number from {MIN_THRESHOLD} to {MAX_THRESHOLD}"
        )
    report = _object(report, "document")
    if report.get("format") != REPORT_FORMAT:
        raise ValueError(f"Expected a {REPORT_FORMAT} document")
    if report.get("evidence") != EVIDENCE_LABEL:
        raise ValueError(f"Urban study results are always {EVIDENCE_LABEL}")
    source = report.get("mobility_source_class")
    if not isinstance(source, str) or source not in SOURCE_CLASSES:
        raise ValueError("Mobility source class must be observed, simulated or synthetic")
    sealed = report.get("report_sha256")
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    try:
        expected = digest(body)
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("Report holds a value that is not finite JSON") from None
    if not isinstance(sealed, str) or not SHA256.fullmatch(sealed) or sealed != expected:
        raise ValueError("Report digest does not match its content")

    for name in ("runs", "cells", "class_counts", "trace_means", "effects", "qa"):
        _list(report.get(name), name)
    raw = _object(report.get("protocol"), "protocol")
    settings = _object(_object(raw.get("design"), "protocol.design").get("settings"), "settings")
    protocol = {
        "traces": _list(raw.get("traces"), "protocol.traces"),
        "contexts": _list(settings.get("contexts"), "settings.contexts"),
        "sites": _features(raw.get("sites_geojson"), "protocol.sites_geojson"),
        "zones": _features(report.get("zones_geojson"), "zones_geojson"),
    }
    for name in ("sites", "zones"):
        if not all(isinstance(f.get("properties"), dict | None) for f in protocol[name]):
            raise ValueError(f"Report {name} features need object properties")

    vehicles = _counts(report["qa"], "vehicles", "qa")
    checks = [
        _check("runs", "offered_tasks", _counts(report["runs"], "offered", "runs"), min_offers),
        _check("cells", "offered_tasks", _counts(report["cells"], "offered", "cells"), min_offers),
        _check(
            "task_classes",
            "offered_tasks",
            _counts(report["class_counts"], "offered", "class_counts"),
            min_offers,
        ),
        _check("traces", "vehicles", vehicles, min_offers),
    ]
    clock = ("bin_start_utc", "bin_start_local")
    exposures = {
        "exact_dates": sum(1 for c in protocol["contexts"] if c.get("recorded_date"))
        + sum(1 for t in protocol["traces"] if t.get("start_utc")),
        "clock_time_bins": sum(1 for c in report["cells"] if any(c.get(k) for k in clock)),
        "exact_locations": len(protocol["sites"])
        + len(protocol["zones"])
        + (1 if isinstance(settings.get("grid"), dict) else 0),
        "identifiers_labels": _labels(report, protocol),
        "vehicle_counts": len(vehicles),
    }
    raised = {
        "single_vehicle": 1 in vehicles,
        "sparse": any(row["below_threshold"] for row in checks),
        "locations": exposures["exact_locations"] > 0,
        "clock": exposures["exact_dates"] + exposures["clock_time_bins"] > 0,
        "difference": True,
        "observed": source == "observed",
    }
    return {
        "format": REVIEW_FORMAT,
        "report_sha256": sealed,
        "min_offers": min_offers,
        "evidence": EVIDENCE_LABEL,
        "mobility_source_class": source,
        "checks": checks,
        "exposures": exposures,
        "warnings": [text for key, text in WARNINGS.items() if raised[key]],
        "limitations": LIMITATIONS,
        "next_steps": list(NEXT_STEPS),
    }
