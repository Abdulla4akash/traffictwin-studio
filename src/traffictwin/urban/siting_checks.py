"""Reconcile the public siting tables using counts only, without trajectory access."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from traffictwin.env.model import MICROSECONDS
from traffictwin.env.study_plan import canonical, digest
from traffictwin.urban.audit import audit_report
from traffictwin.urban.contrasts import MAX_PLANS, MIN_PLANS, parse_groups
from traffictwin.urban.design import Settings
from traffictwin.urban.ledger import SITE_LOAD_KEYS
from traffictwin.urban.protocol import MAX_CELLS
from traffictwin.urban.siting_plan import MAX_PROTOCOL, MAX_RUNS, group_source, metadata
from traffictwin.urban.spatial import OUTSIDE
from traffictwin.urban.study import KEYS
from traffictwin.urban.support import SUPPORT_COLUMNS

Row = dict[str, Any]
Spot = tuple[str, int, str, int]
RUN = ("plan", *KEYS)


def _rows(item: Row, name: str, limit: int) -> list[Row]:
    data = item[name]
    if (
        not isinstance(data, list)
        or len(data) > limit
        or not all(isinstance(r, dict) for r in data)
    ):
        raise ValueError(f"Invalid or oversized {name} table")
    return data


def _same(first: object, second: object, table: str) -> None:
    if canonical(first) != canonical(second):
        raise ValueError(f"The {table} table disagrees with the paired study")


def _integer(n: object) -> bool:
    return type(n) is int and 0 <= n <= 2**53


def _seconds(value: object) -> int:
    if (
        type(value) not in (float, int)
        or not isinstance(value, (float, int))
        or not 0 <= value <= 1e12
    ):
        raise ValueError("Times must be finite nonnegative seconds")
    micros = round(value * MICROSECONDS)
    if micros / MICROSECONDS != value:
        raise ValueError("Times must have microsecond precision")
    return micros


def _exposures(protocol: Row, settings: Settings, zones: Sequence[str]) -> dict[Spot, Row]:
    """Exposure is common across layouts. Only the covered part can differ."""
    names = [p["plan"] for p in protocol["plans"]]
    members = set(zones) | {OUTSIDE}
    starts = range(0, settings.duration_s * MICROSECONDS, settings.bin_s * MICROSECONDS)
    n = len(settings.contexts)
    data = _rows(protocol, "support", MAX_CELLS)
    if len(data) != len(names) * n * len(members) * len(starts):
        raise ValueError("Incomplete support table")
    lookup: dict[Spot, Row] = {}
    spans: dict[tuple[int, str, int], tuple[int, int]] = {}
    totals: Counter[int] = Counter()
    for row in data:
        plan, index, zone, offset = (row[k] for k in ("plan", "trace", "zone_id", "bin_start_us"))
        spot = (plan, index, zone, offset)
        if (
            set(row) != {"plan", "trace", *SUPPORT_COLUMNS}
            or spot in lookup
            or plan not in names
            or zone not in members
            or type(index) is not int
            or not 1 <= index <= n
            or type(offset) is not int
            or offset not in starts
        ):
            raise ValueError("Invalid support key or columns")
        duration = _seconds(row["span_s"])
        covered = _seconds(row["covered_s"])
        count = row["spans"]
        if (
            not _integer(count)
            or count > 300_000
            or covered > duration
            or duration > count * settings.bin_s * MICROSECONDS
            or duration < count
            or row["low_support"] is not (count < protocol["min_spans"])
            or type(row["expected_tasks"]) not in (int, float)
            or row["expected_tasks"] != row["span_s"] * settings.rate
        ):
            raise ValueError("Inconsistent support or coverage counts")
        if spans.setdefault((index, zone, offset), (duration, count)) != (duration, count):
            raise ValueError("Zone exposure changed between plans")
        lookup[spot] = row
        if plan == names[0]:
            totals[index] += duration
    repetitions = protocol["run_count"] // (n * len(names))
    expected = [totals[i] / MICROSECONDS * settings.rate for i in range(1, n + 1)]
    if (
        min(expected) <= 0
        or max(expected) > 40_000
        or math.ceil(math.fsum(expected) * repetitions) * len(names) != protocol["expected_tasks"]
    ):
        raise ValueError("Support does not account for the frozen task budget")
    return lookup


def _key(row: Row) -> tuple[Any, ...]:
    return tuple(row[k] for k in RUN)


def _load_rows(report: Row, settings: Settings) -> dict[tuple[Any, ...], Counter[str]]:
    """Admission and completion are creation cohorts. Utilisation is by wall clock."""
    units = {
        (entry["plan"], site["rsu_id"]): site["units"]
        for entry in report["protocol"]["plans"]
        for site in entry["protocol"]["design"]["sites"]
    }
    expected = {
        _key({"plan": study["plan"], **row})
        for study in report["studies"]
        for row in study["report"]["runs"]
    }
    starts = range(0, settings.duration_s * MICROSECONDS, settings.bin_s * MICROSECONDS)
    required = len(expected) // len(report["studies"]) * len(units) * len(starts)
    records = _rows(report, "site_load", MAX_CELLS)
    if len(records) != required:
        raise ValueError("Incomplete site load table")
    sums: dict[tuple[Any, ...], Counter[str]] = defaultdict(Counter)
    seen = set()
    count_fields = SITE_LOAD_KEYS[2:9]
    for row in records:
        run = _key(row)
        start = row["bin_start_us"]
        site = (row["plan"], row["site_id"])
        key = (*run, start, row["site_id"])
        if (
            set(row) != {*RUN, *SITE_LOAD_KEYS}
            or type(row["outage"]) is not bool
            or any(type(row[k]) is not int for k in ("trace", "seed", "age_ms", "bin_start_us"))
            or run not in expected
            or start not in starts
            or site not in units
            or key in seen
        ):
            raise ValueError("Unknown or repeated site load entry")
        seen.add(key)
        busy = _seconds(row["busy_unit_s"])
        capacity = units[site] * settings.bin_s * MICROSECONDS
        if (
            any(not _integer(row[k]) for k in count_fields)
            or row["arrivals"]
            != row["admitted"] + row["rejected_queue_full"] + row["rejected_unavailable"]
            or row["forwarded_in"] > row["arrivals"]
            or row["on_time"] > row["compute_completed"]
            or row["compute_completed"] != row["admitted"]
            or busy > capacity
            or type(row["utilisation"]) not in (int, float)
            or row["utilisation"] != busy / capacity
        ):
            raise ValueError("Inconsistent service counts, capacity or utilisation")
        sums[(*run, start)].update({k: row[k] for k in count_fields})
    return sums


def _service(report: Row, settings: Settings, exposure: dict[Spot, Row]) -> None:
    load = _load_rows(report, settings)
    expected: list[Row] = []
    bins = range(0, settings.duration_s * MICROSECONDS, settings.bin_s * MICROSECONDS)
    for item in report["studies"]:
        plan = item["plan"]
        counts: dict[tuple[Any, ...], Counter[str]] = defaultdict(Counter)
        for cell in item["report"]["cells"]:
            start = cell["bin_start_us"]
            support = exposure[(plan, cell["trace"], cell["zone_id"], start)]
            local = not cell["ingress"]
            if cell["offered"] and (
                (local and support["covered_s"] == support["span_s"])
                or (not local and not support["covered_s"])
            ):
                raise ValueError("A task decision is incompatible with nominal coverage")
            totals = counts[(*_key({"plan": plan, **cell}), start)]
            if local:
                if cell["dropped"]:
                    raise ValueError("Local tasks cannot be rejected by a roadside site")
                totals["local"] += cell["offered"]
                totals["local_on_time"] += cell["on_time"]
            else:
                totals["arrivals"] += cell["offered"] - cell["dropped_channel_busy"]
                totals["channel_busy"] += cell["dropped_channel_busy"]
                totals["rejected_queue_full"] += cell["dropped_queue_full"]
                totals["rejected_unavailable"] += cell["dropped_rsu_unavailable"]
                totals["on_time"] += cell["on_time"]
        for row in item["report"]["runs"]:
            label = {"plan": plan, **{field: row[field] for field in KEYS}}
            total: Counter[str] = Counter()
            for start in bins:
                key = (*_key(label), start)
                cohort = counts[key]
                # The fixed-capacity simulator drains the event queue even after
                # the recording ends, so there are no unresolved uploads here.
                for field in ("arrivals", "rejected_queue_full", "rejected_unavailable", "on_time"):
                    if load[key][field] != cohort[field]:
                        raise ValueError(f"Site load {field} differs from its origin cells")
                total.update(cohort)
            expected.append(
                {
                    **label,
                    "offered_local": total["local"],
                    "offered_v2i": row["offered"] - total["local"],
                    "local_on_time": total["local_on_time"],
                    "channel_busy": total["channel_busy"],
                    "in_flight": 0,
                }
            )
    _same(_rows(report, "service", MAX_RUNS), expected, "service")


def check_tables(report: Row) -> Settings:
    """Reconcile a closed v2 protocol with verified v1 reports and the service ledger."""
    lock = report["protocol"]
    if len(canonical(lock)) > MAX_PROTOCOL:
        raise ValueError("Siting protocol exceeds the size limit")
    studies = _rows(report, "studies", MAX_PLANS)
    if len(studies) < MIN_PLANS:
        raise ValueError("Site plan comparisons need at least two studies")
    plans: list[Row] = []
    n_cells = 0
    for item in studies:
        if set(item) != {"plan", "report"}:
            raise ValueError("A study must contain one public label and one aggregate report")
        summary = item["report"]
        n_cells += len(_rows(summary, "cells", MAX_CELLS))
        if n_cells > MAX_CELLS:
            raise ValueError("Too many site plan cells")
        _rows(summary, "runs", MAX_RUNS)
        plans.append({"plan": item["plan"], "protocol": summary["protocol"]})
    first = studies[0]["report"]
    zones = [f["properties"]["zone_id"] for f in first["zones_geojson"]["features"]]
    groups = parse_groups(group_source(_rows(lock, "groups", 4 * 257)), zones)
    body, settings = metadata(plans, lock["min_spans"], groups, zones)
    body["support"] = lock["support"]
    _same(lock, {**body, "protocol_sha256": digest(body)}, "protocol")
    if report["mobility_source_class"] != lock["mobility_source_class"]:
        raise ValueError("Siting report and protocol disagree on the fleet source")
    for item in studies:
        summary = item["report"]
        audit_report(summary)
        _same(summary["qa"], first["qa"], "mobility QA")
        _same(summary["zones_geojson"], first["zones_geojson"], "zones")
    _service(report, settings, _exposures(lock, settings, zones))
    return settings
