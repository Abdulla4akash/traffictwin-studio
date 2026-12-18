"""Independently recompute point estimates for a TrafficTwin urban siting v2 ZIP.

A standalone Python 3.11+ standard-library verifier with no TrafficTwin imports.
It reads a local v2 aggregate siting ZIP in memory via ``zipfile`` without
extracting anything to disk, recomputes plan- and group-level weighted and
stratum point estimates and trace means using ONLY ``cells.csv`` and
``protocol.json``, and compares them against ``effects.csv`` and
``trace_means.csv``.

Usage::

    python examples/reanalyse_siting.py siting.zip

What is recomputed from ``protocol.json`` and ``cells.csv``:

1. Verify that ``cells.csv`` covers the complete grid of plans, traces, seeds,
   policies, conditions, zones and time bins declared in ``protocol.json``, has
   no repeated keys, satisfies ``offered_local + offered_v2i == offered`` per
   cell row, and has identical offered origin counts per
   ``(trace, seed, policy, age_ms, variant, outage, zone_id, bin_start_us)``
   across every candidate plan and the reference plan before computing rates.
2. For each scope (``overall``, each declared ``zone``, and each declared
   ``(group_set, group)``), candidate plan, policy, condition, trace and seed,
   compute ``on_time / offered`` (candidate) minus ``on_time / offered``
   (reference) on the matched workload. If either offered count is zero, the
   paired difference is missing (never zero).
3. Trace mean: equal-weight mean of paired seed differences (missing if any
   seed difference is missing).
4. Block-stratum mean: equal-weight mean of trace means in that block and
   stratum.
5. Stratum mean: equal-weight mean of block-stratum means, one vote per block.
6. Weighted estimate: ``sum(weight[stratum] * stratum mean) / sum(weights)``.

This script verifies point estimates only, not package integrity (checksums or
digests) or uncertainty (confidence intervals or p-values). Results remain
simulated and exploratory. Errors report validated aggregate labels only, never
private contents, file paths or raw input rows.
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
from pathlib import Path
from typing import Any

MAX_ZIP_BYTES = 220_000_000
MAX_JSON_BYTES = 16_000_000
MAX_MEMBERS = 64
MAX_ROWS = 2_000_000
MAX_TRACES = 10_000
MAX_COUNT = 2**53
MAX_AGE_MS = 10**9
MAX_BIN_START_US = 10**15
SEED_BOUND = 2**63
TOLERANCE = 1e-9

PROTOCOL_FORMAT = "traffictwin.urban.protocol.v2"
NEEDED = ("protocol.json", "cells.csv", "trace_means.csv", "effects.csv")
UTF8_BOM = b"\xef\xbb\xbf"

VALID_SCOPES = frozenset({"overall", "zone", "group"})
VALID_STATUSES = frozenset({"available", "too_few_blocks", "incomplete_blocks", "zero_denominator"})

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


class MismatchError(ValueError):
    """The package is well formed but its published tables disagree with recomputation."""


@dataclass(frozen=True)
class ProtocolDesign:
    """Validated siting protocol structure needed for independent recomputation."""

    reference: str
    plans: tuple[str, ...]
    candidates: tuple[str, ...]
    traces: tuple[tuple[str, str], ...]
    weights: dict[str, float]
    policies: tuple[str, ...]
    zones: tuple[str, ...]
    support: dict[tuple[str, int], frozenset[tuple[str, int]]]
    groups: dict[tuple[str, str], tuple[str, ...]]
    expected_ages: frozenset[int] | None
    expected_variants: frozenset[str] | None
    expected_outages: frozenset[bool] | None
    seeds_per_trace: int | None
    complete_blocks: bool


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


def read_table(raw: bytes, name: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Parse a UTF-8 CSV without BOM, requiring unique header names and needed columns."""
    if raw.startswith(UTF8_BOM):
        raise ValueError(f"{name} must not start with a UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
        lines = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        raise ValueError(f"{name} is not valid UTF-8 CSV") from None
    if not lines or len(lines[0]) != len(set(lines[0])):
        raise ValueError(f"{name} needs a header with unique column names")
    header = lines[0]
    if missing := sorted(set(columns) - set(header)):
        raise ValueError(f"{name} lacks required columns {missing}")
    if len(lines) - 1 > MAX_ROWS:
        raise ValueError(f"{name} has more than {MAX_ROWS} rows")
    rows: list[dict[str, str]] = []
    for number, line in enumerate(lines[1:], 1):
        if len(line) != len(header):
            raise ValueError(f"{name} row {number} has the wrong number of fields")
        rows.append(dict(zip(header, line, strict=True)))
    return rows


# Protocol parsing ----------------------------------------------------------------


def _parse_settings(
    settings: object,
) -> tuple[
    tuple[tuple[str, str], ...],
    dict[str, float],
    tuple[str, ...],
    frozenset[int] | None,
    frozenset[str] | None,
    frozenset[bool] | None,
    int | None,
    bool,
]:
    if not isinstance(settings, dict):
        raise ValueError("protocol.json plans[0].protocol.design.settings must be an object")
    contexts = settings.get("contexts")
    weights_raw = settings.get("weights")
    policies_raw = settings.get("policies")
    if not isinstance(contexts, list) or not 1 <= len(contexts) <= MAX_TRACES:
        raise ValueError(f"protocol.json must list 1 to {MAX_TRACES} trace contexts")
    traces: list[tuple[str, str]] = []
    strata_blocks: dict[str, set[str]] = defaultdict(set)
    all_blocks: set[str] = set()
    for index, context in enumerate(contexts, 1):
        if not isinstance(context, dict):
            raise ValueError(f"Context of trace {index} must be an object")
        day_type = _check_json_label(context.get("day_type"), f"context {index}.day_type")
        period = _check_json_label(context.get("period"), f"context {index}.period")
        block_id = _check_json_label(context.get("block_id"), f"context {index}.block_id")
        stratum = f"{day_type}/{period}"
        traces.append((stratum, block_id))
        strata_blocks[stratum].add(block_id)
        all_blocks.add(block_id)

    observed_strata = {stratum for stratum, _ in traces}
    if not isinstance(weights_raw, dict) or set(weights_raw) != observed_strata:
        raise ValueError("Stratum weights must cover exactly the observed strata")
    weights: dict[str, float] = {}
    for stratum, value in weights_raw.items():
        if type(value) not in (int, float) or not 0 < value <= 1:
            raise ValueError("Stratum weights must be finite numbers in (0, 1]")
        weights[stratum] = float(value)
    if abs(math.fsum(weights.values()) - 1.0) > TOLERANCE:
        raise ValueError("Stratum weights must sum to 1")

    if not isinstance(policies_raw, list) or not policies_raw:
        raise ValueError("protocol.json must list at least one policy")
    policies = tuple(
        _check_json_label(item, f"policies[{idx}]") for idx, item in enumerate(policies_raw)
    )
    if len(policies) != len(set(policies)):
        raise ValueError("protocol.json policies must be unique")

    expected_ages: frozenset[int] | None = None
    if "ages_ms" in settings:
        ages_raw = settings["ages_ms"]
        if not isinstance(ages_raw, list) or not ages_raw:
            raise ValueError("settings.ages_ms must be a non-empty list")
        ages = [_check_json_int(v, "settings.ages_ms", 0, MAX_AGE_MS) for v in ages_raw]
        if len(ages) != len(set(ages)):
            raise ValueError("settings.ages_ms must not repeat values")
        expected_ages = frozenset(ages)

    expected_variants: frozenset[str] | None = None
    if "variants" in settings:
        variants_raw = settings["variants"]
        if not isinstance(variants_raw, list) or not variants_raw:
            raise ValueError("settings.variants must be a non-empty list")
        variants = [_check_json_label(v, "settings.variants") for v in variants_raw]
        if len(variants) != len(set(variants)):
            raise ValueError("settings.variants must not repeat values")
        expected_variants = frozenset(variants)

    expected_outages: frozenset[bool] | None = None
    if "outages" in settings:
        outages_raw = settings["outages"]
        if not isinstance(outages_raw, list):
            raise ValueError("settings.outages must be a list")
        expected_outages = frozenset({False, True} if outages_raw else {False})

    seeds_per_trace: int | None = None
    if "seeds_per_trace" in settings:
        seeds_per_trace = _check_json_int(
            settings["seeds_per_trace"], "settings.seeds_per_trace", 1, 10_000
        )

    complete_blocks = all(blocks == all_blocks for blocks in strata_blocks.values())
    return (
        tuple(traces),
        weights,
        policies,
        expected_ages,
        expected_variants,
        expected_outages,
        seeds_per_trace,
        complete_blocks,
    )


def _parse_support(
    support_raw: object,
    plans: tuple[str, ...],
    reference: str,
    n_traces: int,
) -> tuple[tuple[str, ...], dict[tuple[str, int], frozenset[tuple[str, int]]]]:
    if not isinstance(support_raw, list) or not support_raw:
        raise ValueError("protocol.json support must be a non-empty list")
    plan_set = set(plans)
    layout_mut: dict[tuple[str, int], set[tuple[str, int]]] = defaultdict(set)
    seen: set[tuple[str, int, str, int]] = set()
    all_zones: set[str] = set()
    for index, item in enumerate(support_raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"protocol.json support[{index}] must be an object")
        plan = _check_json_label(item.get("plan"), f"support[{index}].plan")
        if plan not in plan_set:
            raise ValueError(f"support[{index}].plan names an undeclared plan")
        trace = _check_json_int(item.get("trace"), f"support[{index}].trace", 1, n_traces)
        zone_id = _check_json_label(item.get("zone_id"), f"support[{index}].zone_id")
        bin_start_us = _check_json_int(
            item.get("bin_start_us"), f"support[{index}].bin_start_us", 0, MAX_BIN_START_US
        )
        key = (plan, trace, zone_id, bin_start_us)
        if key in seen:
            raise ValueError(f"support[{index}] repeats a plan, trace, zone and bin")
        seen.add(key)
        layout_mut[(plan, trace)].add((zone_id, bin_start_us))
        all_zones.add(zone_id)

    expected_pairs = {(plan, trace) for plan in plans for trace in range(1, n_traces + 1)}
    if set(layout_mut) != expected_pairs:
        raise ValueError("protocol.json support must cover every declared plan and trace")

    zones = tuple(sorted(all_zones))
    zone_set = set(zones)
    layout: dict[tuple[str, int], frozenset[tuple[str, int]]] = {}
    for trace in range(1, n_traces + 1):
        ref_bins = frozenset(layout_mut[(reference, trace)])
        for plan in plans:
            plan_bins = frozenset(layout_mut[(plan, trace)])
            if {z for z, _ in plan_bins} != zone_set:
                raise ValueError(
                    f"protocol.json support for plan {plan} trace {trace} "
                    "does not cover every declared zone"
                )
            if plan_bins != ref_bins:
                raise ValueError(
                    f"protocol.json support for plan {plan} trace {trace} "
                    "differs from the reference zone and bin layout"
                )
            layout[(plan, trace)] = plan_bins
    return zones, layout


def _parse_groups(
    groups_raw: object, zones: tuple[str, ...]
) -> dict[tuple[str, str], tuple[str, ...]]:
    if not isinstance(groups_raw, list):
        raise ValueError("protocol.json groups must be a list")
    zone_set = set(zones)
    seen: set[tuple[str, str]] = set()
    by_set: dict[str, set[str]] = defaultdict(set)
    members: dict[tuple[str, str], set[str]] = defaultdict(set)
    for index, item in enumerate(groups_raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"protocol.json groups[{index}] must be an object")
        zone_id = _check_json_label(item.get("zone_id"), f"groups[{index}].zone_id")
        group_set = _check_json_label(item.get("group_set"), f"groups[{index}].group_set")
        group = _check_json_label(item.get("group"), f"groups[{index}].group")
        if zone_id not in zone_set:
            raise ValueError(f"groups[{index}] references an undeclared zone")
        if (zone_id, group_set) in seen:
            raise ValueError(f"groups[{index}] repeats a zone within group_set {group_set}")
        seen.add((zone_id, group_set))
        by_set[group_set].add(zone_id)
        members[(group_set, group)].add(zone_id)
    for group_set, covered in sorted(by_set.items()):
        if covered != zone_set:
            raise ValueError(
                f"protocol.json group_set {group_set} must cover every zone "
                "including outside exactly once"
            )
    return {key: tuple(sorted(values)) for key, values in sorted(members.items())}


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
    plans_raw = protocol.get("plans")
    if not isinstance(plans_raw, list) or not 2 <= len(plans_raw) <= 4:
        raise ValueError("protocol.json must list 2 to 4 ordered plans")
    plan_names: list[str] = []
    for index, entry in enumerate(plans_raw):
        if not isinstance(entry, dict) or not isinstance(entry.get("protocol"), dict):
            raise ValueError(f"protocol.json plans[{index}] must hold plan and protocol")
        plan_names.append(_check_json_label(entry.get("plan"), f"plans[{index}].plan"))
    if len(plan_names) != len(set(plan_names)):
        raise ValueError("protocol.json plan names must be unique")
    if plan_names[0] != reference:
        raise ValueError("protocol.json reference must match the first plan")
    plans = tuple(plan_names)

    first_protocol = plans_raw[0]["protocol"]
    design_obj = first_protocol.get("design")
    if not isinstance(design_obj, dict):
        raise ValueError("protocol.json plans[0].protocol.design must be an object")
    (
        traces,
        weights,
        policies,
        expected_ages,
        expected_variants,
        expected_outages,
        seeds_per_trace,
        complete_blocks,
    ) = _parse_settings(design_obj.get("settings"))

    zones, support = _parse_support(protocol.get("support"), plans, reference, len(traces))
    groups = _parse_groups(protocol.get("groups"), zones)
    return ProtocolDesign(
        reference=reference,
        plans=plans,
        candidates=plans[1:],
        traces=traces,
        weights=weights,
        policies=policies,
        zones=zones,
        support=support,
        groups=groups,
        expected_ages=expected_ages,
        expected_variants=expected_variants,
        expected_outages=expected_outages,
        seeds_per_trace=seeds_per_trace,
        complete_blocks=complete_blocks,
    )


# Reading and checking cells.csv --------------------------------------------------


def read_cells(
    raw: bytes, design: ProtocolDesign
) -> tuple[Counts, dict[str, Counts], dict[int, list[int]], list[Condition]]:
    """Parse cells.csv, check key completeness and matched origin counts, and aggregate."""
    rows = read_table(raw, "cells.csv", CELL_COLUMNS)
    if not rows:
        raise ValueError("cells.csv must contain at least one row")

    plan_set = set(design.plans)
    policy_set = set(design.policies)
    n_traces = len(design.traces)

    overall: Counts = {}
    zones: dict[str, Counts] = {zone: {} for zone in design.zones}
    seen_cells: set[tuple[PlanRunKey, str, int, str]] = set()
    run_bins: dict[PlanRunKey, set[tuple[str, int]]] = defaultdict(set)
    origin_offered: dict[tuple[str, BaseRunKey, str, int], int] = defaultdict(int)

    for number, row in enumerate(rows, 1):
        where = f"cells.csv row {number}"
        plan = _parse_label(row["plan"], f"{where}.plan")
        if plan not in plan_set:
            raise ValueError(f"{where}.plan names an undeclared plan")
        trace = _parse_int(row["trace"], f"{where}.trace", 1, n_traces)
        seed = _parse_int(row["seed"], f"{where}.seed", -SEED_BOUND, SEED_BOUND - 1)
        policy = _parse_label(row["policy"], f"{where}.policy")
        if policy not in policy_set:
            raise ValueError(f"{where}.policy names an undeclared policy")
        age_ms = _parse_int(row["age_ms"], f"{where}.age_ms", 0, MAX_AGE_MS)
        variant = _parse_label(row["variant"], f"{where}.variant")
        outage = _parse_bool(row["outage"], f"{where}.outage")
        zone_id = _parse_label(row["zone_id"], f"{where}.zone_id")
        ingress = _parse_label(row["ingress"], f"{where}.ingress", empty=True)
        bin_start_us = _parse_int(row["bin_start_us"], f"{where}.bin_start_us", 0, MAX_BIN_START_US)

        if (zone_id, bin_start_us) not in design.support[(plan, trace)]:
            raise ValueError(f"{where} has an unexpected zone or bin for plan {plan} trace {trace}")

        base_key: BaseRunKey = (trace, seed, policy, age_ms, variant, outage)
        run_key: PlanRunKey = (plan, *base_key)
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
        origin_offered[(plan, base_key, zone_id, bin_start_us)] += offered

        prev_all = overall.get(run_key, (0, 0))
        overall[run_key] = (prev_all[0] + offered, prev_all[1] + on_time)
        prev_zone = zones[zone_id].get(run_key, (0, 0))
        zones[zone_id][run_key] = (prev_zone[0] + offered, prev_zone[1] + on_time)

    # Check completeness of plans, traces, policies, seeds and conditions.
    observed_plans = {key[0] for key in overall}
    if observed_plans != plan_set:
        raise ValueError("cells.csv does not cover every declared plan")

    seeds_by_trace: dict[int, set[int]] = defaultdict(set)
    observed_policies: set[str] = set()
    observed_conditions: set[Condition] = set()
    for _, trace, seed, policy, age_ms, variant, outage in overall:
        seeds_by_trace[trace].add(seed)
        observed_policies.add(policy)
        observed_conditions.add((age_ms, variant, outage))

    if set(seeds_by_trace) != set(range(1, n_traces + 1)):
        raise ValueError("cells.csv does not cover every declared trace")
    if observed_policies != policy_set:
        raise ValueError("cells.csv does not cover every declared policy")

    if design.seeds_per_trace is not None:
        for trace, seed_set in sorted(seeds_by_trace.items()):
            if len(seed_set) != design.seeds_per_trace:
                raise ValueError(
                    f"cells.csv trace {trace} seed count disagrees with protocol settings"
                )
    if design.expected_ages is not None and {c[0] for c in observed_conditions} != (
        design.expected_ages
    ):
        raise ValueError("cells.csv age_ms values disagree with protocol settings")
    if design.expected_variants is not None and {c[1] for c in observed_conditions} != (
        design.expected_variants
    ):
        raise ValueError("cells.csv variant values disagree with protocol settings")
    if design.expected_outages is not None and {c[2] for c in observed_conditions} != (
        design.expected_outages
    ):
        raise ValueError("cells.csv outage values disagree with protocol settings")
    if (
        design.expected_ages is not None
        and design.expected_variants is not None
        and design.expected_outages is not None
    ):
        expected_cond_count = (
            len(design.expected_ages) * len(design.expected_variants) * len(design.expected_outages)
        )
        if len(observed_conditions) != expected_cond_count:
            raise ValueError("cells.csv does not cover the complete condition grid")

    conditions = sorted(observed_conditions)
    seeds = {trace: sorted(values) for trace, values in sorted(seeds_by_trace.items())}
    expected_runs = (
        len(design.plans)
        * len(design.policies)
        * len(conditions)
        * sum(len(values) for values in seeds.values())
    )
    if len(overall) != expected_runs:
        raise ValueError("cells.csv is not a complete plan, trace, seed, policy and condition grid")

    # Check zone and bin completeness for every run.
    for run_key, bins in run_bins.items():
        plan, trace = run_key[0], run_key[1]
        if bins != design.support[(plan, trace)]:
            raise ValueError(
                f"cells.csv run for plan {plan} trace {trace} is missing expected zone or bin rows"
            )

    # Check identical offered origin counts across plans before computing rates.
    for trace in range(1, n_traces + 1):
        expected_origin_bins = sorted(design.support[(design.reference, trace)])
        for seed in seeds[trace]:
            for policy in design.policies:
                for cond in conditions:
                    base_key = (trace, seed, policy, *cond)
                    for zone_id, bin_start_us in expected_origin_bins:
                        ref_offered = origin_offered[
                            (design.reference, base_key, zone_id, bin_start_us)
                        ]
                        for cand in design.candidates:
                            cand_offered = origin_offered[(cand, base_key, zone_id, bin_start_us)]
                            if cand_offered != ref_offered:
                                raise ValueError(
                                    f"Offered origin counts differ between plan {cand} and "
                                    f"reference {design.reference} for trace {trace} "
                                    f"policy {policy} zone {zone_id} bin {bin_start_us}"
                                )

    return overall, zones, seeds, conditions


# Recomputing point estimates -----------------------------------------------------


def _mean(values: list[float | None]) -> float | None:
    """Equal-weight mean that stays missing if any input is missing."""
    if not values or any(value is None for value in values):
        return None
    return math.fsum(v for v in values if v is not None) / len(values)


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
    design: ProtocolDesign,
    overall: Counts,
    zones: dict[str, Counts],
    seeds: dict[int, list[int]],
    conditions: list[Condition],
) -> tuple[dict[TraceKey, float | None], dict[EffectKey, tuple[float | None, int]]]:
    """Independently recompute all v2 trace means and effect point estimates."""
    all_run_keys = list(overall)
    every_block = sorted({block for _, block in design.traces})
    weight_sum = math.fsum(design.weights.values())

    scopes: list[tuple[str, str, str, str, Counts]] = [("overall", "", "", "", overall)]
    scopes.extend(("zone", z, "", "", zones[z]) for z in design.zones)
    scopes.extend(
        ("group", "", gs, grp, _group_counts(zones, member_zones, all_run_keys))
        for (gs, grp), member_zones in sorted(design.groups.items())
    )

    trace_rows: dict[TraceKey, float | None] = {}
    effect_rows: dict[EffectKey, tuple[float | None, int]] = {}

    for scope, zone_id, group_set, group, data in scopes:
        for cand in design.candidates:
            for policy in design.policies:
                for cond in conditions:
                    by_cell: dict[str, dict[str, list[float | None]]] = defaultdict(
                        lambda: defaultdict(list)
                    )
                    for trace, (stratum, block) in enumerate(design.traces, 1):
                        diffs: list[float | None] = []
                        for seed in seeds[trace]:
                            cand_off, cand_on = data[(cand, trace, seed, policy, *cond)]
                            ref_off, ref_on = data[(design.reference, trace, seed, policy, *cond)]
                            if cand_off == 0 or ref_off == 0:
                                diffs.append(None)
                            else:
                                diffs.append(cand_on / cand_off - ref_on / ref_off)
                        t_mean = _mean(diffs)
                        trace_rows[
                            (
                                scope,
                                zone_id,
                                group_set,
                                group,
                                stratum,
                                trace,
                                block,
                                cand,
                                design.reference,
                                policy,
                                *cond,
                            )
                        ] = t_mean
                        by_cell[stratum][block].append(t_mean)

                    strata_means: dict[str, float | None] = {}
                    for stratum, blocks in by_cell.items():
                        s_mean = _mean([_mean(values) for values in blocks.values()])
                        strata_means[stratum] = s_mean
                        effect_rows[
                            (
                                scope,
                                zone_id,
                                group_set,
                                group,
                                stratum,
                                cand,
                                design.reference,
                                policy,
                                *cond,
                            )
                        ] = (s_mean, len(blocks))

                    weighted: float | None = None
                    if all(v is not None for v in strata_means.values()):
                        weighted = (
                            math.fsum(
                                design.weights[s] * v
                                for s, v in strata_means.items()
                                if v is not None
                            )
                            / weight_sum
                        )
                    effect_rows[
                        (
                            scope,
                            zone_id,
                            group_set,
                            group,
                            "",
                            cand,
                            design.reference,
                            policy,
                            *cond,
                        )
                    ] = (weighted, len(every_block))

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

    _compare_keys("trace_means.csv", set(expected), set(published), problems)
    for key in sorted(set(expected) & set(published), key=repr):
        if not _same(expected[key], published[key]):
            problems.append(f"trace_means.csv: mean differs for {key}")


def check_effects(
    raw: bytes,
    expected: dict[EffectKey, tuple[float | None, int]],
    complete_blocks: bool,
    problems: list[str],
) -> None:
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

    _compare_keys("effects.csv", set(expected), set(published), problems)
    for key in sorted(set(expected) & set(published), key=repr):
        value, n_units = expected[key]
        shown, shown_units, status = published[key]
        stratum = key[4]
        if not _same(value, shown):
            problems.append(f"effects.csv: mean differs for {key}")
        if n_units != shown_units:
            problems.append(f"effects.csv: n_units {shown_units} should be {n_units} for {key}")
        if (value is None) != (status == "zero_denominator"):
            problems.append(f"effects.csv: status {status} disagrees with estimate for {key}")
        if value is not None:
            expect_incomplete = stratum == "" and not complete_blocks
            if (status == "incomplete_blocks") != expect_incomplete:
                problems.append(
                    f"effects.csv: status {status} disagrees with block completeness for {key}"
                )


# Entry points --------------------------------------------------------------------


def reanalyse(raw: bytes) -> dict[str, int]:
    """Recompute and verify all point estimates in a v2 urban siting ZIP.

    Returns counts ``{"plans", "effects", "trace_means", "unavailable"}``.
    Raises ``MismatchError`` on numerical/structural table disagreements and
    ``ValueError`` on malformed or incomplete inputs.
    """
    members = read_members(raw)
    design = read_protocol(members["protocol.json"])
    overall, zones, seeds, conditions = read_cells(members["cells.csv"], design)
    trace_rows, effect_rows = recompute(design, overall, zones, seeds, conditions)
    problems: list[str] = []
    check_trace_means(members["trace_means.csv"], trace_rows, len(design.traces), problems)
    check_effects(members["effects.csv"], effect_rows, design.complete_blocks, problems)
    if problems:
        shown = "\n  ".join(problems[:10])
        raise MismatchError(
            f"{len(problems)} disagreement(s) with the published tables:\n  {shown}"
        )
    return {
        "plans": len(design.candidates),
        "effects": len(effect_rows),
        "trace_means": len(trace_rows),
        "unavailable": sum(value is None for value, _ in effect_rows.values()),
    }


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
    print(
        f"PASS: {result['effects']} effect rows and {result['trace_means']} trace means "
        f"across {result['plans']} candidate plan(s) match recomputed point estimates "
        f"({result['unavailable']} unavailable due to zero denominator). "
        "Verifies point estimates only, not package integrity or uncertainty; "
        "results remain simulated and exploratory."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
