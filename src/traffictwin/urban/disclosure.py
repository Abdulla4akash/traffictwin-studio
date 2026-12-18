"""Disclosure-risk inventory for a ``traffictwin.urban.report.v1`` before it is shared.

``disclosure_review`` reads a report and counts what in it could point at a vehicle,
a place or a moment: sparse rows, exact dates, clock-time bins, coordinates, labels
and vehicle counts. It never changes the report and never repeats a label, coordinate,
time, identifier, free text or row value; the only report content it echoes is the
public ``report_sha256`` after checking it against the report body. The result is a
risk inventory to support a human decision, not a disclosure-control decision.

``siting_disclosure`` does the same for a ``traffictwin.urban.report.v2`` site plan
comparison: one v1 review per plan, in plan order and without plan labels, each with
extra rows for the v2 support spans, site arrivals and local and V2I offers.
"""

from __future__ import annotations

import re
from typing import Any, Final

from traffictwin.env.model import EVIDENCE_LABEL
from traffictwin.env.study_plan import digest

__all__ = ["REVIEW_FORMAT", "SITING_REVIEW_FORMAT", "disclosure_review", "siting_disclosure"]

REVIEW_FORMAT: Final = "traffictwin.urban.disclosure_review.v1"
REPORT_FORMAT: Final = "traffictwin.urban.report.v1"
SITING_REVIEW_FORMAT: Final = "traffictwin.urban.siting_disclosure.v1"
SITING_FORMAT: Final = "traffictwin.urban.report.v2"
MIN_PLANS: Final = 2
MAX_PLANS: Final = 4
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


def _threshold(min_offers: object) -> None:
    if type(min_offers) is not int or not MIN_THRESHOLD <= min_offers <= MAX_THRESHOLD:
        raise ValueError(
            f"min_offers must be a whole number from {MIN_THRESHOLD} to {MAX_THRESHOLD}"
        )


def _sealed(report: object, expected_format: str) -> tuple[dict[str, Any], str, str]:
    """Check format, evidence, source class and digest; return report, source and digest."""
    report = _object(report, "document")
    if report.get("format") != expected_format:
        raise ValueError(f"Expected a {expected_format} document")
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
    return report, source, sealed


def disclosure_review(report: dict[str, Any], *, min_offers: int = 5) -> dict[str, Any]:
    """Count disclosure risks in a v1 urban report without repeating any of its content.

    ``min_offers`` is the smallest positive count treated as not sparse, a whole number
    from 2 to 1000. Invalid input raises ``ValueError`` with a message free of values.
    """
    _threshold(min_offers)
    report, source, sealed = _sealed(report, REPORT_FORMAT)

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


# Site plan (v2) comparisons ---------------------------------------------------------

SITING_WARNINGS: Final = {
    "sparse": (
        "At least one site plan has a positive span, arrival or offered count below the "
        "threshold. See the checks in each review."
    ),
    "plans": (
        "Every plan reuses the same traces and the same simulated task arrivals, so the plans "
        "share their underlying presence. Comparing or subtracting tables across plans, or "
        "local and V2I offers within a run, can isolate small counts that no single table shows."
    ),
    "support": (
        "Support rows count vehicle presence spans per trace, zone and bin. low_support only "
        "marks thin support; rows at or above min_spans can still describe a few vehicles."
    ),
}
SITING_LIMITATIONS: Final = (
    "A risk inventory of one site plan comparison, not a de-identification, a "
    "disclosure-control decision or approval to share. Counts are presence spans and "
    "simulated tasks, not people or vehicles: one vehicle can contribute several spans and "
    "many tasks, so a count cannot be read as a number of people. Reviews follow the "
    "declared plan order and omit plan and site labels. Each review is the unchanged v1 "
    "review of that plan's sealed report with extra rows for v2 support spans, site load "
    "arrivals and local and V2I offers; thresholds apply to those counts only. The review "
    "cannot see other releases, outside data, the private traces or who will receive the "
    "report. The report is not changed."
)
SITING_CHECKS: Final = (
    ("support", "spans", "presence_spans"),
    ("site_load", "arrivals", "arriving_tasks"),
    ("service", "offered_local", "offered_local_tasks"),
    ("service", "offered_v2i", "offered_v2i_tasks"),
)


def _plan_rows(rows: list[dict[str, Any]], plans: list[str], where: str) -> list[list[Any]]:
    """Split rows by their plan label, refusing labels the report did not declare."""
    index = {plan: position for position, plan in enumerate(plans)}
    grouped: list[list[Any]] = [[] for _ in plans]
    for row in rows:
        plan = row.get("plan")
        if not isinstance(plan, str) or plan not in index:
            raise ValueError(f"Report {where} rows must name a declared site plan")
        grouped[index[plan]].append(row)
    return grouped


def _plans(report: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """Plan labels (kept private) and v1 reports, checked against the protocol order."""
    studies = _list(report.get("studies"), "studies")
    declared = _list(_object(report.get("protocol"), "protocol").get("plans"), "protocol.plans")
    labels: list[str] = []
    reports: list[dict[str, Any]] = []
    for study in studies:
        plan = study.get("plan")
        if set(study) != {"plan", "report"} or not isinstance(plan, str) or not plan:
            raise ValueError("Report studies need exactly a plan label and a report")
        labels.append(plan)
        reports.append(_object(study["report"], "study report"))
    if not MIN_PLANS <= len(labels) <= MAX_PLANS or len(set(labels)) != len(labels):
        raise ValueError(f"Report studies must hold {MIN_PLANS} to {MAX_PLANS} distinct site plans")
    if [row.get("plan") for row in declared] != labels:
        raise ValueError("Report studies must follow the protocol plans in order")
    return labels, reports


def _with_v2(review: dict[str, Any], extra: list[dict[str, Any]]) -> dict[str, Any]:
    """Append v2 rows to a v1 review and raise its sparse warning if they need it."""
    sparse = WARNINGS["sparse"] in review["warnings"] or any(
        row["below_threshold"] for row in extra
    )
    warnings = [
        text
        for key, text in WARNINGS.items()
        if text in review["warnings"] or (key == "sparse" and sparse)
    ]
    return {**review, "checks": [*review["checks"], *extra], "warnings": warnings}


def siting_disclosure(report: dict[str, Any], *, min_offers: int = 5) -> dict[str, Any]:
    """Count disclosure risks in a v2 site plan report without repeating its content.

    Returns one review per plan in plan order, each shaped like ``disclosure_review``
    of that plan's v1 report with extra ``checks`` rows for its support spans, site load
    arrivals and local and V2I offers. Plan labels are never returned; the only report
    content echoed is the sealed v2 digest and each plan's sealed v1 digest. ``min_offers``
    is a whole number from 2 to 1000. Invalid input raises ``ValueError`` with a message
    free of report values.
    """
    _threshold(min_offers)
    report, source, sealed = _sealed(report, SITING_FORMAT)
    labels, studies = _plans(report)
    protocol = _object(report.get("protocol"), "protocol")
    tables = {
        "support": _plan_rows(
            _list(protocol.get("support"), "protocol.support"), labels, "support"
        ),
        "site_load": _plan_rows(_list(report.get("site_load"), "site_load"), labels, "site_load"),
        "service": _plan_rows(_list(report.get("service"), "service"), labels, "service"),
    }
    reviews = []
    for position, study in enumerate(studies):
        try:
            review = disclosure_review(study, min_offers=min_offers)
        except ValueError as error:
            raise ValueError(f"Site plan {position + 1} report: {error}") from None
        if review["mobility_source_class"] != source:
            raise ValueError("Every site plan must share the report mobility source class")
        extra = [
            _check(scope, unit, _counts(tables[scope][position], field, scope), min_offers)
            for scope, field, unit in SITING_CHECKS
        ]
        reviews.append(_with_v2(review, extra))
    raised = {
        "sparse": any(row["below_threshold"] for r in reviews for row in r["checks"]),
        "plans": True,
        "support": any(tables["support"]),
    }
    return {
        "format": SITING_REVIEW_FORMAT,
        "report_sha256": sealed,
        "min_offers": min_offers,
        "evidence": EVIDENCE_LABEL,
        "mobility_source_class": source,
        "warnings": [text for key, text in SITING_WARNINGS.items() if raised[key]],
        "limitations": SITING_LIMITATIONS,
        "reviews": reviews,
    }
