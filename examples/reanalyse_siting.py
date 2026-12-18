"""Independently recompute point estimates for a TrafficTwin urban siting v2 ZIP.

A standalone Python 3.11+ standard-library verifier with no TrafficTwin imports.
It reads a local v2 aggregate siting ZIP in memory via ``zipfile`` without
extracting anything to disk, recomputes plan- and group-level weighted and
stratum point estimates and trace means using ONLY ``cells.csv`` and
``protocol.json``, and compares them against ``effects.csv`` and
``trace_means.csv``.

Usage::

    python examples/reanalyse_siting.py siting.zip

What is checked and recomputed from ``protocol.json`` and ``cells.csv``:

1. ``protocol.json`` declares 2 to 4 plans with case-insensitively distinct
   names, the reference first, and identical frozen settings, traces and
   zones for every plan (only the site table may differ). Settings must
   declare every grid: contexts, weights, policies, ages, variants, outages,
   ``first_seed``, ``seeds_per_trace``, ``duration_s`` and ``bin_s``. Support
   must cover every plan, trace, zone (including ``outside``) and time bin
   exactly once. Each of at most four group sets assigns every zone exactly
   once, and ``outside`` is always its own group ``outside``.
2. ``cells.csv`` covers exactly the run grid implied by the settings (trace
   ``i`` uses seeds ``first_seed + (i - 1) * seeds_per_trace`` onwards), every
   zone and bin per run, no repeated keys, ``offered_local + offered_v2i ==
   offered`` per row, and identical offered counts per origin
   ``(trace, seed, age_ms, variant, outage, zone_id, bin_start_us)`` across
   every plan and policy before any rate is computed.
3. For each scope (``overall``, each zone, and each ``(group_set, group)``),
   comparison, policy, condition, trace and seed, compute ``on_time /
   offered`` (plan) minus ``on_time / offered`` (reference) on the matched
   workload. If either offered count is zero, the paired difference is missing
   (never zero). By default the comparisons are each candidate minus the
   reference (the first plan). Only when ``protocol.json`` sets ``"pairwise":
   true`` (the field must be omitted otherwise) are the comparisons every later
   plan minus every earlier plan, in declared order: plans ``A, B, C`` give
   ``B-A``, ``C-A`` and ``C-B``, each published with ``plan`` the later and
   ``reference`` the earlier plan. Every comparison must appear exactly once per
   scope, policy and condition; missing, undeclared or repeated comparisons fail.
4. Trace mean: equal-weight mean of paired seed differences (missing if any
   seed difference is missing).
5. Block-stratum mean: equal-weight mean of trace means in that block and
   stratum.
6. Stratum mean: equal-weight mean of block-stratum means, one vote per block.
7. Weighted estimate: ``sum(weight[stratum] * stratum mean) / sum(weights)``.
8. ``n_units`` and ``status``: ``zero_denominator`` when the estimate is
   missing; a weighted row is ``incomplete_blocks`` unless every block covers
   every stratum; otherwise ``available`` with at least three blocks and
   ``too_few_blocks`` below that.

This script verifies point estimates, counts and their provenance only, not
package integrity (checksums or digests) or uncertainty (confidence intervals
or p-values, which are never read). Results remain simulated and exploratory.
Errors report validated aggregate labels only, never private contents, file
paths or raw input rows.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import sys
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Any

MAX_ZIP_BYTES = 220_000_000
MAX_JSON_BYTES = 16_000_000
MAX_MEMBERS = 64
MAX_ROWS = 2_000_000
# Bounds of the frozen TrafficTwin urban settings and siting protocol.
MAX_TRACES = 40
MAX_SEEDS_PER_TRACE = 40
MAX_SEED = 1_000_000
MAX_POLICIES = 4
MAX_AGES = 10
MAX_AGE_MS = 2000
MAX_VARIANTS = 4
MAX_OUTAGES = 32
MAX_DURATION_S = 3600
MAX_RUNS = 4096
MAX_SUPPORT_ROWS = 150_000
MAX_ZONES = 257
MAX_GROUP_SETS = 4
MIN_PLANS = 2
MAX_PLANS = 4
MINIMUM_BLOCKS = 3
MAX_COUNT = 2**53
MICROSECONDS = 1_000_000
TOLERANCE = 1e-9

PROTOCOL_FORMAT = "traffictwin.urban.protocol.v2"
SETTINGS_FORMAT = "traffictwin.urban.settings.v1"
OUTSIDE = "outside"
NEEDED = ("protocol.json", "cells.csv", "trace_means.csv", "effects.csv")
UTF8_BOM = b"\xef\xbb\xbf"

VALID_SCOPES = frozenset({"overall", "zone", "group"})
VALID_STATUSES = frozenset({"available", "too_few_blocks", "incomplete_blocks", "zero_denominator"})
# Keys that may differ between plans: everything else in a plan protocol is frozen.
PLAN_SPECIFIC = frozenset({"sites_geojson", "protocol_sha256"})

INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,18})")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
STRATUM = re.compile(rf"{LABEL.pattern}/{LABEL.pattern}")

CELL_COLUMNS = (
    "plan",
    "trace",
    "seed",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "zone_id",
    "ingress",
    "bin_start_us",
    "offered",
    "on_time",
    "offered_local",
    "offered_v2i",
)
TRACE_MEAN_COLUMNS = (
    "scope",
    "zone_id",
    "group_set",
    "group",
    "stratum",
    "trace",
    "block_id",
    "plan",
    "reference",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "mean",
)
EFFECT_COLUMNS = (
    "scope",
    "zone_id",
    "group_set",
    "group",
    "stratum",
    "plan",
    "reference",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "mean",
    "n_units",
    "status",
)

# (age_ms, variant, outage)
Condition = tuple[int, str, bool]
# (trace, seed, policy, age_ms, variant, outage)
BaseRunKey = tuple[int, int, str, int, str, bool]
# (plan, trace, seed, policy, age_ms, variant, outage)
PlanRunKey = tuple[str, int, int, str, int, str, bool]
# (offered, on_time) per plan run
Counts = dict[PlanRunKey, tuple[int, int]]
# (scope, zone_id, group_set, group, stratum, trace, block_id, plan, reference, policy,
#  age_ms, variant, outage)
TraceKey = tuple[str, str, str, str, str, int, str, str, str, str, int, str, bool]
# (scope, zone_id, group_set, group, stratum, plan, reference, policy, age_ms, variant, outage)
EffectKey = tuple[str, str, str, str, str, str, str, str, int, str, bool]
# (mean, n_units, status) of one effect row
Expected = tuple[float | None, int, str]


class MismatchError(ValueError):
    """The package is well formed but its published tables disagree with recomputation."""


@dataclass(frozen=True)
class ProtocolDesign:
    """Validated siting protocol structure needed for independent recomputation."""

    reference: str
    plans: tuple[str, ...]
    candidates: tuple[str, ...]
    traces: tuple[tuple[str, str], ...]  # (stratum, block_id) per trace, in order
    weights: dict[str, float]
    policies: tuple[str, ...]
    conditions: tuple[Condition, ...]
    seeds: dict[int, tuple[int, ...]]
    zones: tuple[str, ...]
    layout: frozenset[tuple[str, int]]  # every (zone_id, bin_start_us) of every run
    groups: dict[tuple[str, str], tuple[str, ...]]
    blocks_per_stratum: dict[str, int]
    n_blocks: int
    complete_blocks: bool
    pairwise: bool = False

    def comparisons(self) -> tuple[tuple[str, str], ...]:
        """Ordered ``(plan, reference)`` pairs whose ``plan - reference`` difference is published.

        Default: every candidate against the reference. Pairwise: every later plan against
        every earlier plan, so ``A, B, C`` gives ``(B, A), (C, A), (C, B)``.
        """
        if not self.pairwise:
            return tuple((candidate, self.reference) for candidate in self.candidates)
        return tuple(
            (self.plans[later], self.plans[earlier])
            for later in range(1, len(self.plans))
            for earlier in range(later)
        )

    def runs(self) -> set[PlanRunKey]:
        """Every (plan, trace, seed, policy, condition) run the settings imply."""
        return {
            (plan, trace, seed, policy, *condition)
            for plan in self.plans
            for trace, seeds in self.seeds.items()
            for seed in seeds
            for policy in self.policies
            for condition in self.conditions
        }


# Archive and CSV reading ---------------------------------------------------------


def _read_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    with archive.open(info, "r") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Package member {info.filename} exceeds size limit")
    return data


def read_members(raw: bytes) -> dict[str, bytes]:
    """Read required members from a local ZIP in memory with strict bounds."""
    if not isinstance(raw, bytes) or len(raw) > MAX_ZIP_BYTES:
        raise ValueError("Package must be bytes of at most 220 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) > MAX_MEMBERS or len(names) != len(set(names)):
                raise ValueError("Package has too many or repeated member names")
            if missing := sorted(set(NEEDED) - set(names)):
                raise ValueError(f"Package lacks required members {missing}")
            wanted = [info for info in infos if info.filename in NEEDED]
            if sum(info.file_size for info in wanted) > MAX_ZIP_BYTES:
                raise ValueError("Package tables exceed 220 MB")
            members: dict[str, bytes] = {}
            total_bytes = 0
            for info in wanted:
                limit = MAX_JSON_BYTES if info.filename == "protocol.json" else MAX_ZIP_BYTES
                data = _read_bounded(archive, info, limit)
                total_bytes += len(data)
                if total_bytes > MAX_ZIP_BYTES:
                    raise ValueError("Package tables exceed 220 MB")
                members[info.filename] = data
            return members
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        EOFError,
        RuntimeError,
        NotImplementedError,
        zlib.error,
    ):
        raise ValueError("Package is not a readable ZIP archive") from None


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("protocol.json repeats a key")
        result[key] = value
    return result


def _reject_constant(_: str) -> float:
    raise ValueError("protocol.json holds a non-finite number")


def _parse_int(text: str, where: str, low: int, high: int) -> int:
    if not INTEGER.fullmatch(text):
        raise ValueError(f"{where} must be an integer from {low} to {high}")
    value = int(text)
    if not low <= value <= high:
        raise ValueError(f"{where} must be an integer from {low} to {high}")
    return value


def _parse_fraction(text: str, where: str) -> float | None:
    if text == "":
        return None
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and -1.0 <= value <= 1.0):
        raise ValueError(f"{where} must be blank or a finite number in [-1, 1]")
    return value


def _parse_label(text: str, where: str, *, empty: bool = False) -> str:
    if empty and text == "":
        return text
    if not LABEL.fullmatch(text):
        raise ValueError(f"{where} must be a valid identifier")
    return text


def _parse_stratum(text: str, where: str, *, empty: bool = False) -> str:
    if empty and text == "":
        return text
    if not STRATUM.fullmatch(text):
        raise ValueError(f"{where} must be a day_type/period stratum")
    return text


def _parse_bool(text: str, where: str) -> bool:
    if text == "true":
        return True
    if text == "false":
        return False
    raise ValueError(f"{where} must be lowercase true or false")


def _check_json_int(value: object, where: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{where} must be an integer from {low} to {high}")
    return value


def _check_json_label(value: object, where: str) -> str:
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise ValueError(f"{where} must be a valid identifier")
    return value


def _check_json_list(value: object, where: str, low: int, high: int) -> list[Any]:
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise ValueError(f"{where} must be a list of {low} to {high} items")
    return value


def _distinct(values: list[Any], where: str) -> tuple[Any, ...]:
    if len(values) != len(set(values)):
        raise ValueError(f"{where} must not repeat values")
    return tuple(values)


def read_table(raw: bytes, name: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Parse a UTF-8 CSV without BOM, requiring unique header names and needed columns."""
    if raw.startswith(UTF8_BOM):
        raise ValueError(f"{name} must not start with a UTF-8 BOM")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
        header = next(reader, [])
        if len(header) != len(set(header)) or not header:
            raise ValueError(f"{name} needs a header with unique column names")
        if missing := sorted(set(columns) - set(header)):
            raise ValueError(f"{name} lacks required columns {missing}")
        rows: list[dict[str, str]] = []
        # Stop at the row cap while reading, so blank or tiny lines cannot exhaust memory.
        for number, line in enumerate(reader, 1):
            if number > MAX_ROWS:
                raise ValueError(f"{name} has more than {MAX_ROWS} rows")
            if len(line) != len(header):
                raise ValueError(f"{name} row {number} has the wrong number of fields")
            rows.append(dict(zip(header, line, strict=True)))
    except (UnicodeDecodeError, csv.Error):
        raise ValueError(f"{name} is not valid UTF-8 CSV") from None
    return rows


# Protocol parsing ----------------------------------------------------------------


@dataclass(frozen=True)
class _Settings:
    traces: tuple[tuple[str, str], ...]
    weights: dict[str, float]
    policies: tuple[str, ...]
    conditions: tuple[Condition, ...]
    seeds: dict[int, tuple[int, ...]]
    bins: tuple[int, ...]


def _parse_contexts(contexts: object) -> tuple[tuple[str, str], ...]:
    traces: list[tuple[str, str]] = []
    block_of_date: dict[str, str] = {}
    for index, context in enumerate(
        _check_json_list(contexts, "settings.contexts", 1, MAX_TRACES), 1
    ):
        if not isinstance(context, dict):
            raise ValueError(f"Context of trace {index} must be an object")
        day_type = _check_json_label(context.get("day_type"), f"context {index}.day_type")
        period = _check_json_label(context.get("period"), f"context {index}.period")
        block_id = _check_json_label(context.get("block_id"), f"context {index}.block_id")
        recorded = context.get("recorded_date")
        if not isinstance(recorded, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}", recorded
        ):
            raise ValueError(f"context {index}.recorded_date must be YYYY-MM-DD")
        if block_of_date.setdefault(recorded, block_id) != block_id:
            raise ValueError(f"context {index} puts an already used recorded date in another block")
        traces.append((f"{day_type}/{period}", block_id))
    return tuple(traces)


def _parse_settings(settings: object) -> _Settings:
    if not isinstance(settings, dict):
        raise ValueError("protocol.json plans[0].protocol.design.settings must be an object")
    if settings.get("format") != SETTINGS_FORMAT:
        raise ValueError(f"protocol.json settings format must be {SETTINGS_FORMAT}")
    traces = _parse_contexts(settings.get("contexts"))

    weights_raw = settings.get("weights")
    if not isinstance(weights_raw, dict) or set(weights_raw) != {s for s, _ in traces}:
        raise ValueError("Stratum weights must cover exactly the observed strata")
    weights: dict[str, float] = {}
    for stratum, value in sorted(weights_raw.items()):
        if type(value) not in (int, float) or not 0 < value <= 1:
            raise ValueError("Stratum weights must be finite numbers in (0, 1]")
        weights[stratum] = float(value)
    if abs(math.fsum(weights.values()) - 1.0) > TOLERANCE:
        raise ValueError("Stratum weights must sum to 1")

    policies = _distinct(
        [
            _check_json_label(item, "settings.policies")
            for item in _check_json_list(
                settings.get("policies"), "settings.policies", 2, MAX_POLICIES
            )
        ],
        "settings.policies",
    )
    ages = _distinct(
        [
            _check_json_int(item, "settings.ages_ms", 0, MAX_AGE_MS)
            for item in _check_json_list(settings.get("ages_ms"), "settings.ages_ms", 1, MAX_AGES)
        ],
        "settings.ages_ms",
    )
    variants = _distinct(
        [
            _check_json_label(item, "settings.variants")
            for item in _check_json_list(
                settings.get("variants"), "settings.variants", 1, MAX_VARIANTS
            )
        ],
        "settings.variants",
    )
    # Any declared outage schedule adds an outage run next to the run without outages.
    outages = (
        (False, True)
        if _check_json_list(settings.get("outages"), "settings.outages", 0, MAX_OUTAGES)
        else (False,)
    )
    conditions = tuple(sorted(product(ages, variants, outages)))

    first_seed = _check_json_int(settings.get("first_seed"), "settings.first_seed", 0, MAX_SEED)
    per_trace = _check_json_int(
        settings.get("seeds_per_trace"), "settings.seeds_per_trace", 1, MAX_SEEDS_PER_TRACE
    )
    seeds = {
        trace: tuple(range(first_seed + (trace - 1) * per_trace, first_seed + trace * per_trace))
        for trace in range(1, len(traces) + 1)
    }

    duration_s = _check_json_int(
        settings.get("duration_s"), "settings.duration_s", 10, MAX_DURATION_S
    )
    bin_s = _check_json_int(settings.get("bin_s"), "settings.bin_s", 1, MAX_DURATION_S)
    if duration_s % bin_s:
        raise ValueError("settings.duration_s must be a whole number of bins")
    bins = tuple(range(0, duration_s * MICROSECONDS, bin_s * MICROSECONDS))
    return _Settings(traces, weights, policies, conditions, seeds, bins)


def _parse_support(
    support_raw: object, plans: tuple[str, ...], n_traces: int, bins: tuple[int, ...]
) -> tuple[str, ...]:
    """Return the zones after requiring one support row per plan, trace, zone and bin."""
    rows = _check_json_list(support_raw, "protocol.json support", 1, MAX_SUPPORT_ROWS)
    plan_set, bin_set = set(plans), set(bins)
    seen: set[tuple[str, int, str, int]] = set()
    for index, item in enumerate(rows, 1):
        if not isinstance(item, dict):
            raise ValueError(f"protocol.json support[{index}] must be an object")
        plan = _check_json_label(item.get("plan"), f"support[{index}].plan")
        trace = _check_json_int(item.get("trace"), f"support[{index}].trace", 1, n_traces)
        zone_id = _check_json_label(item.get("zone_id"), f"support[{index}].zone_id")
        start = item.get("bin_start_us")
        if plan not in plan_set or type(start) is not int or start not in bin_set:
            raise ValueError(f"support[{index}] names an undeclared plan or time bin")
        key = (plan, trace, zone_id, start)
        if key in seen:
            raise ValueError(f"support[{index}] repeats a plan, trace, zone and bin")
        seen.add(key)
    zones = tuple(sorted({key[2] for key in seen}))
    if OUTSIDE not in zones or len(zones) > MAX_ZONES:
        raise ValueError(
            f"protocol.json support must list the {OUTSIDE} zone and at most {MAX_ZONES} zones"
        )
    # Unique keys drawn from these domains form the full grid exactly when the counts agree.
    if len(seen) != len(plans) * n_traces * len(zones) * len(bins):
        raise ValueError("protocol.json support must cover every plan, trace, zone and time bin")
    return zones


def _parse_groups(
    groups_raw: object, zones: tuple[str, ...]
) -> dict[tuple[str, str], tuple[str, ...]]:
    rows = _check_json_list(groups_raw, "protocol.json groups", 0, MAX_GROUP_SETS * len(zones))
    zone_set = set(zones)
    sets: dict[str, dict[str, str]] = {}
    for index, item in enumerate(rows, 1):
        if not isinstance(item, dict) or set(item) != {"zone_id", "group_set", "group"}:
            raise ValueError(f"protocol.json groups[{index}] must hold zone_id, group_set, group")
        zone_id = _check_json_label(item["zone_id"], f"groups[{index}].zone_id")
        group_set = _check_json_label(item["group_set"], f"groups[{index}].group_set")
        group = _check_json_label(item["group"], f"groups[{index}].group")
        if zone_id not in zone_set:
            raise ValueError(f"groups[{index}] references an undeclared zone")
        if (zone_id == OUTSIDE) != (group == OUTSIDE):
            raise ValueError(f"groups[{index}] must keep {OUTSIDE} as its own group {OUTSIDE}")
        members = sets.setdefault(group_set, {})
        if len(sets) > MAX_GROUP_SETS:
            raise ValueError(f"protocol.json groups may hold at most {MAX_GROUP_SETS} group sets")
        if zone_id in members:
            raise ValueError(f"groups[{index}] repeats a zone within group_set {group_set}")
        members[zone_id] = group
    by_group: dict[tuple[str, str], list[str]] = defaultdict(list)
    for group_set, members in sorted(sets.items()):
        if set(members) != zone_set:
            raise ValueError(
                f"protocol.json group_set {group_set} must cover every zone "
                "including outside exactly once"
            )
        for zone_id, group in members.items():
            by_group[(group_set, group)].append(zone_id)
    return {key: tuple(sorted(values)) for key, values in sorted(by_group.items())}


def _frozen_part(entry: object, index: int) -> tuple[str, str, dict[str, Any]]:
    """Return the plan name, its canonical frozen protocol text and its design."""
    if not isinstance(entry, dict) or set(entry) != {"plan", "protocol"}:
        raise ValueError(f"protocol.json plans[{index}] must hold exactly plan and protocol")
    name = _check_json_label(entry["plan"], f"plans[{index}].plan")
    protocol, design = entry["protocol"], None
    if isinstance(protocol, dict):
        design = protocol.get("design")
    if not isinstance(protocol, dict) or not isinstance(design, dict):
        raise ValueError(f"protocol.json plans[{index}].protocol.design must be an object")
    frozen = {key: value for key, value in protocol.items() if key not in PLAN_SPECIFIC}
    frozen["design"] = {key: value for key, value in design.items() if key != "sites"}
    try:
        text = json.dumps(frozen, sort_keys=True, allow_nan=False)
    except (ValueError, RecursionError):
        raise ValueError(f"protocol.json plans[{index}].protocol cannot be compared") from None
    return name, text, design


def read_protocol(raw: bytes) -> ProtocolDesign:
    """Parse and validate a frozen v2 siting protocol.json."""
    if raw.startswith(UTF8_BOM):
        raise ValueError("protocol.json must not start with a UTF-8 BOM")
    try:
        protocol = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("protocol.json must be valid unique-key UTF-8 JSON") from None
    if not isinstance(protocol, dict):
        raise ValueError("protocol.json must be a JSON object")
    if protocol.get("format") != PROTOCOL_FORMAT:
        raise ValueError(f"protocol.json format must be {PROTOCOL_FORMAT}")
    reference = _check_json_label(protocol.get("reference"), "protocol.reference")
    # Canonical protocols omit the field unless pairwise comparisons were declared.
    pairwise = protocol.get("pairwise", False)
    if pairwise is not True and "pairwise" in protocol:
        raise ValueError(
            "protocol.pairwise must be true when present; omit it for reference comparisons"
        )
    entries = _check_json_list(protocol.get("plans"), "protocol.json plans", MIN_PLANS, MAX_PLANS)
    parts = [_frozen_part(entry, index) for index, entry in enumerate(entries)]
    plans = tuple(name for name, _, _ in parts)
    if len({name.casefold() for name in plans}) != len(plans):
        raise ValueError("protocol.json plan names must be unique ignoring case")
    if plans[0] != reference:
        raise ValueError("protocol.json reference must match the first plan")
    if any(text != parts[0][1] for _, text, _ in parts[1:]):
        raise ValueError(
            "protocol.json candidate plans must share the reference settings, traces and "
            "zones; only the site table may differ"
        )

    settings = _parse_settings(parts[0][2].get("settings"))
    n_runs = len(plans) * len(settings.policies) * len(settings.conditions)
    n_runs *= sum(len(seeds) for seeds in settings.seeds.values())
    if n_runs > MAX_RUNS:
        raise ValueError(f"protocol.json settings imply more than {MAX_RUNS} runs")
    zones = _parse_support(protocol.get("support"), plans, len(settings.traces), settings.bins)
    groups = _parse_groups(protocol.get("groups"), zones)

    strata: dict[str, set[str]] = defaultdict(set)
    for stratum, block in settings.traces:
        strata[stratum].add(block)
    every_block = {block for _, block in settings.traces}
    return ProtocolDesign(
        reference=reference,
        plans=plans,
        candidates=plans[1:],
        traces=settings.traces,
        weights=settings.weights,
        policies=settings.policies,
        conditions=settings.conditions,
        seeds=settings.seeds,
        zones=zones,
        layout=frozenset(product(zones, settings.bins)),
        groups=groups,
        blocks_per_stratum={stratum: len(blocks) for stratum, blocks in strata.items()},
        n_blocks=len(every_block),
        complete_blocks=all(blocks == every_block for blocks in strata.values()),
        pairwise=pairwise is True,
    )


# Reading and checking cells.csv --------------------------------------------------


def read_cells(raw: bytes, design: ProtocolDesign) -> tuple[Counts, dict[str, Counts]]:
    """Parse cells.csv, check the declared grid and matched origin counts, and aggregate."""
    rows = read_table(raw, "cells.csv", CELL_COLUMNS)
    expected_runs = design.runs()
    max_seed = MAX_SEED + MAX_TRACES * MAX_SEEDS_PER_TRACE

    overall: Counts = {}
    zones: dict[str, Counts] = {zone: {} for zone in design.zones}
    seen_cells: set[tuple[PlanRunKey, str, int, str]] = set()
    run_bins: dict[PlanRunKey, set[tuple[str, int]]] = defaultdict(set)
    # (plan, policy) -> (trace, seed, age_ms, variant, outage, zone_id, bin_start_us) -> offered
    origin: dict[tuple[str, str], dict[tuple[int, int, int, str, bool, str, int], int]] = {
        (plan, policy): defaultdict(int) for plan in design.plans for policy in design.policies
    }

    for number, row in enumerate(rows, 1):
        where = f"cells.csv row {number}"
        plan = _parse_label(row["plan"], f"{where}.plan")
        trace = _parse_int(row["trace"], f"{where}.trace", 1, len(design.traces))
        seed = _parse_int(row["seed"], f"{where}.seed", 0, max_seed)
        policy = _parse_label(row["policy"], f"{where}.policy")
        age_ms = _parse_int(row["age_ms"], f"{where}.age_ms", 0, MAX_AGE_MS)
        variant = _parse_label(row["variant"], f"{where}.variant")
        outage = _parse_bool(row["outage"], f"{where}.outage")
        zone_id = _parse_label(row["zone_id"], f"{where}.zone_id")
        ingress = _parse_label(row["ingress"], f"{where}.ingress", empty=True)
        bin_start_us = _parse_int(row["bin_start_us"], f"{where}.bin_start_us", 0, 10**15)

        run_key: PlanRunKey = (plan, trace, seed, policy, age_ms, variant, outage)
        if run_key not in expected_runs:
            raise ValueError(
                f"{where} names a plan, seed, policy or condition outside the declared grid"
            )
        if (zone_id, bin_start_us) not in design.layout:
            raise ValueError(f"{where} has an undeclared zone or time bin")
        cell_key = (run_key, zone_id, bin_start_us, ingress)
        if cell_key in seen_cells:
            raise ValueError(f"{where} repeats a cell key")
        seen_cells.add(cell_key)

        offered = _parse_int(row["offered"], f"{where}.offered", 0, MAX_COUNT)
        on_time = _parse_int(row["on_time"], f"{where}.on_time", 0, offered)
        offered_local = _parse_int(row["offered_local"], f"{where}.offered_local", 0, offered)
        offered_v2i = _parse_int(row["offered_v2i"], f"{where}.offered_v2i", 0, offered)
        if offered_local + offered_v2i != offered:
            raise ValueError(f"{where} offered_local + offered_v2i does not equal offered")

        run_bins[run_key].add((zone_id, bin_start_us))
        spot = (trace, seed, age_ms, variant, outage, zone_id, bin_start_us)
        origin[(plan, policy)][spot] += offered
        prev_all = overall.get(run_key, (0, 0))
        overall[run_key] = (prev_all[0] + offered, prev_all[1] + on_time)
        prev_zone = zones[zone_id].get(run_key, (0, 0))
        zones[zone_id][run_key] = (prev_zone[0] + offered, prev_zone[1] + on_time)

    if set(overall) != expected_runs:
        raise ValueError(
            f"cells.csv lacks {len(expected_runs - set(overall))} declared plan, trace, seed, "
            "policy and condition run(s)"
        )
    for run_key, bins in run_bins.items():
        if bins != design.layout:
            raise ValueError(
                f"cells.csv run for plan {run_key[0]} trace {run_key[1]} "
                "is missing expected zone or bin rows"
            )
    # The denominators must be the same matched workload before any rate is formed.
    first = (design.reference, design.policies[0])
    for (plan, policy), counts in origin.items():
        if counts != origin[first]:
            raise ValueError(
                f"Offered origin counts differ between plan {plan} policy {policy} and "
                f"reference {first[0]} policy {first[1]} for the same zone and bin"
            )
    return overall, zones


# Recomputing point estimates -----------------------------------------------------


def _mean(values: list[float | None]) -> float | None:
    """Equal-weight mean that stays missing if any input is missing."""
    if not values or any(value is None for value in values):
        return None
    return math.fsum(v for v in values if v is not None) / len(values)


def _status(mean: float | None, n_blocks: int, complete: bool) -> str:
    """Status the product publishes for a point estimate over ``n_blocks`` blocks."""
    if mean is None:
        return "zero_denominator"
    if not complete:
        return "incomplete_blocks"
    return "available" if n_blocks >= MINIMUM_BLOCKS else "too_few_blocks"


def _group_counts(
    zones: dict[str, Counts], member_zones: tuple[str, ...], run_keys: list[PlanRunKey]
) -> Counts:
    result: Counts = {}
    for run_key in run_keys:
        offered = sum(zones[z][run_key][0] for z in member_zones)
        on_time = sum(zones[z][run_key][1] for z in member_zones)
        result[run_key] = (offered, on_time)
    return result


def recompute(
    design: ProtocolDesign, overall: Counts, zones: dict[str, Counts]
) -> tuple[dict[TraceKey, float | None], dict[EffectKey, Expected]]:
    """Independently recompute all v2 trace means, effect point estimates and statuses."""
    comparisons = design.comparisons()
    # Published tables cannot hold more than MAX_ROWS rows, so refuse larger grids up front.
    per_trace = (1 + len(design.zones) + len(design.groups)) * len(comparisons)
    per_trace *= len(design.policies) * len(design.conditions)
    if per_trace * max(len(design.traces), len(design.weights) + 1) > MAX_ROWS:
        raise ValueError(f"protocol.json implies tables of more than {MAX_ROWS} rows")

    all_run_keys = list(overall)
    weight_sum = math.fsum(design.weights.values())

    scopes: list[tuple[str, str, str, str, Counts]] = [("overall", "", "", "", overall)]
    scopes.extend(("zone", z, "", "", zones[z]) for z in design.zones)
    scopes.extend(
        ("group", "", gs, grp, _group_counts(zones, member_zones, all_run_keys))
        for (gs, grp), member_zones in sorted(design.groups.items())
    )

    trace_rows: dict[TraceKey, float | None] = {}
    effect_rows: dict[EffectKey, Expected] = {}
    for (scope, zone_id, group_set, group, data), (cand, ref), policy, cond in product(
        scopes, comparisons, design.policies, design.conditions
    ):
        label = (cand, ref, policy, *cond)
        by_cell: dict[str, dict[str, list[float | None]]] = defaultdict(lambda: defaultdict(list))
        for trace, (stratum, block) in enumerate(design.traces, 1):
            diffs: list[float | None] = []
            for seed in design.seeds[trace]:
                cand_off, cand_on = data[(cand, trace, seed, policy, *cond)]
                ref_off, ref_on = data[(ref, trace, seed, policy, *cond)]
                if cand_off == 0 or ref_off == 0:
                    diffs.append(None)
                else:
                    diffs.append(cand_on / cand_off - ref_on / ref_off)
            t_mean = _mean(diffs)
            trace_rows[(scope, zone_id, group_set, group, stratum, trace, block, *label)] = t_mean
            by_cell[stratum][block].append(t_mean)

        strata_means: dict[str, float | None] = {}
        for stratum, blocks in by_cell.items():
            s_mean = _mean([_mean(values) for values in blocks.values()])
            strata_means[stratum] = s_mean
            effect_rows[(scope, zone_id, group_set, group, stratum, *label)] = (
                s_mean,
                len(blocks),
                _status(s_mean, len(blocks), True),
            )

        weighted: float | None = None
        if all(v is not None for v in strata_means.values()):
            weighted = (
                math.fsum(design.weights[s] * v for s, v in strata_means.items() if v is not None)
                / weight_sum
            )
        effect_rows[(scope, zone_id, group_set, group, "", *label)] = (
            weighted,
            design.n_blocks,
            _status(weighted, design.n_blocks, design.complete_blocks),
        )
    return trace_rows, effect_rows


# Comparing against published CSVs ------------------------------------------------


def _same(expected: float | None, published: float | None) -> bool:
    if expected is None or published is None:
        return expected is published
    return abs(expected - published) <= TOLERANCE


def _parse_scope_fields(row: dict[str, str], where: str) -> tuple[str, str, str, str]:
    scope = row["scope"]
    if scope not in VALID_SCOPES:
        raise ValueError(f"{where}.scope must be overall, zone or group")
    zone_id = _parse_label(row["zone_id"], f"{where}.zone_id", empty=True)
    group_set = _parse_label(row["group_set"], f"{where}.group_set", empty=True)
    group = _parse_label(row["group"], f"{where}.group", empty=True)
    if scope == "overall" and (zone_id or group_set or group):
        raise ValueError(f"{where} overall scope must leave zone_id, group_set and group blank")
    if scope == "zone" and (not zone_id or group_set or group):
        raise ValueError(f"{where} zone scope requires zone_id and blank group_set/group")
    if scope == "group" and (zone_id or not group_set or not group):
        raise ValueError(f"{where} group scope requires group_set and group and blank zone_id")
    return scope, zone_id, group_set, group


def _compare_keys(name: str, expected: set[Any], published: set[Any], problems: list[str]) -> None:
    for key in sorted(expected - published, key=repr):
        problems.append(f"{name}: expected row {key} is missing")
    for key in sorted(published - expected, key=repr):
        problems.append(f"{name}: unexpected row {key}")


def _compare_pairs(
    name: str, expected: set[tuple[str, str]], published: set[tuple[str, str]], problems: list[str]
) -> None:
    """Name whole missing or undeclared ``plan - reference`` comparisons before row detail."""
    for plan, reference in sorted(expected - published):
        problems.append(f"{name}: comparison {plan} minus {reference} is missing")
    for plan, reference in sorted(published - expected):
        problems.append(f"{name}: comparison {plan} minus {reference} is not declared")


def check_trace_means(
    raw: bytes,
    expected: dict[TraceKey, float | None],
    n_traces: int,
    problems: list[str],
) -> None:
    published: dict[TraceKey, float | None] = {}
    for number, row in enumerate(read_table(raw, "trace_means.csv", TRACE_MEAN_COLUMNS), 1):
        where = f"trace_means.csv row {number}"
        scope, zone_id, group_set, group = _parse_scope_fields(row, where)
        key: TraceKey = (
            scope,
            zone_id,
            group_set,
            group,
            _parse_stratum(row["stratum"], f"{where}.stratum"),
            _parse_int(row["trace"], f"{where}.trace", 1, n_traces),
            _parse_label(row["block_id"], f"{where}.block_id"),
            _parse_label(row["plan"], f"{where}.plan"),
            _parse_label(row["reference"], f"{where}.reference"),
            _parse_label(row["policy"], f"{where}.policy"),
            _parse_int(row["age_ms"], f"{where}.age_ms", 0, MAX_AGE_MS),
            _parse_label(row["variant"], f"{where}.variant"),
            _parse_bool(row["outage"], f"{where}.outage"),
        )
        if key in published:
            raise ValueError(f"{where} repeats a row")
        published[key] = _parse_fraction(row["mean"], f"{where}.mean")

    _compare_pairs(
        "trace_means.csv",
        {(key[7], key[8]) for key in expected},
        {(key[7], key[8]) for key in published},
        problems,
    )
    _compare_keys("trace_means.csv", set(expected), set(published), problems)
    for key in sorted(set(expected) & set(published), key=repr):
        if not _same(expected[key], published[key]):
            problems.append(f"trace_means.csv: mean differs for {key}")


def check_effects(raw: bytes, expected: dict[EffectKey, Expected], problems: list[str]) -> None:
    published: dict[EffectKey, tuple[float | None, int, str]] = {}
    for number, row in enumerate(read_table(raw, "effects.csv", EFFECT_COLUMNS), 1):
        where = f"effects.csv row {number}"
        scope, zone_id, group_set, group = _parse_scope_fields(row, where)
        status = row["status"]
        if status not in VALID_STATUSES:
            raise ValueError(f"{where}.status is not a recognised estimate status")
        key: EffectKey = (
            scope,
            zone_id,
            group_set,
            group,
            _parse_stratum(row["stratum"], f"{where}.stratum", empty=True),
            _parse_label(row["plan"], f"{where}.plan"),
            _parse_label(row["reference"], f"{where}.reference"),
            _parse_label(row["policy"], f"{where}.policy"),
            _parse_int(row["age_ms"], f"{where}.age_ms", 0, MAX_AGE_MS),
            _parse_label(row["variant"], f"{where}.variant"),
            _parse_bool(row["outage"], f"{where}.outage"),
        )
        if key in published:
            raise ValueError(f"{where} repeats a row")
        published[key] = (
            _parse_fraction(row["mean"], f"{where}.mean"),
            _parse_int(row["n_units"], f"{where}.n_units", 0, 10**6),
            status,
        )

    _compare_pairs(
        "effects.csv",
        {(key[5], key[6]) for key in expected},
        {(key[5], key[6]) for key in published},
        problems,
    )
    _compare_keys("effects.csv", set(expected), set(published), problems)
    for key in sorted(set(expected) & set(published), key=repr):
        value, n_units, status = expected[key]
        shown, shown_units, shown_status = published[key]
        if not _same(value, shown):
            problems.append(f"effects.csv: mean differs for {key}")
        if n_units != shown_units:
            problems.append(f"effects.csv: n_units {shown_units} should be {n_units} for {key}")
        if status != shown_status:
            problems.append(f"effects.csv: status {shown_status} should be {status} for {key}")


# Entry points --------------------------------------------------------------------


def reanalyse(raw: bytes) -> dict[str, int]:
    """Recompute and verify all point estimates in a v2 urban siting ZIP.

    Returns counts ``{"plans", "effects", "trace_means", "unavailable"}``, plus
    ``"comparisons"`` only for a pairwise protocol. Raises ``MismatchError`` on
    numerical/structural table disagreements and ``ValueError`` on malformed or
    incomplete inputs.
    """
    members = read_members(raw)
    design = read_protocol(members["protocol.json"])
    overall, zones = read_cells(members["cells.csv"], design)
    trace_rows, effect_rows = recompute(design, overall, zones)
    problems: list[str] = []
    check_trace_means(members["trace_means.csv"], trace_rows, len(design.traces), problems)
    check_effects(members["effects.csv"], effect_rows, problems)
    if problems:
        shown = "\n  ".join(problems[:10])
        raise MismatchError(
            f"{len(problems)} disagreement(s) with the published tables:\n  {shown}"
        )
    result = {
        "plans": len(design.candidates),
        "effects": len(effect_rows),
        "trace_means": len(trace_rows),
        "unavailable": sum(value is None for value, _, _ in effect_rows.values()),
    }
    if design.pairwise:
        result["comparisons"] = len(design.comparisons())
    return result


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("FAIL: usage: python examples/reanalyse_siting.py siting.zip", file=sys.stderr)
        return 1
    try:
        path = Path(argv[0])
        if not path.is_file():
            raise ValueError("Package path must name a readable local file")
        if path.stat().st_size > MAX_ZIP_BYTES:
            raise ValueError("Package must be at most 220 MB")
        result = reanalyse(path.read_bytes())
    except ValueError as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    except OSError:
        print("FAIL: Package file could not be read", file=sys.stderr)
        return 1
    pairs = f" in {result['comparisons']} pairwise comparison(s)" if "comparisons" in result else ""
    print(
        f"PASS: {result['effects']} effect rows and {result['trace_means']} trace means "
        f"across {result['plans']} candidate plan(s){pairs} match recomputed point estimates "
        f"({result['unavailable']} unavailable due to zero denominator). "
        "Verifies point estimates only, not package integrity or uncertainty; "
        "results remain simulated and exploratory."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
