"""Paired site-plan contrasts and zone groups for urban trace studies (opt-in, v2).

A *site plan* is one roadside layout run under the same frozen urban v1 study
settings. Every plan sees the same task stream for a given trace and seed, so
each candidate plan is compared against the first (reference) plan with the v1
block-aware estimator :func:`traffictwin.urban.inference.blocked_effects`. With
``pairwise=True`` every later plan is compared against every earlier plan once
(``A, B, C`` gives ``B-A``, ``C-A``, ``C-B``); each pair is estimated from the
same raw paired runs, never by subtracting intervals. The
plan takes the estimator's ``policy`` slot; the real placement policy is held
fixed, so one call runs per actual policy and plans never mix across policies.

Zone groups pool zone cells into named groups. ``parse_groups`` reads a CSV with
columns ``zone_id,group_set,group``. Each of at most four group sets assigns
every named zone exactly once; the reserved ``outside`` zone is always its own
group ``outside``. Group rates come from pooled counts, never from averaged
zone rates.

Holm adjustment runs over the weighted (``stratum == ""``) rows, pooled over
policies, conditions and plan pairs, in separate families: overall rows,
zone rows, and one family per group set. Rows without a p-value still count
towards the family size. Stratum rows keep ``holm_p_value = None``.

All results are simulated and exploratory. Outputs carry aggregate labels only;
error messages name row positions, never input values.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from itertools import product
from typing import Any

from traffictwin.env.study_stats import holm
from traffictwin.urban.design import Settings
from traffictwin.urban.inference import (
    CELL_KEYS,
    EFFECT_COLUMNS,
    IDENTIFIER,
    MAX_BIN_START_US,
    RUN_KEYS,
    TRACE_MEAN_COLUMNS,
    RunKey,
    _fields,
    _integer,
    _label,
    blocked_effects,
)
from traffictwin.urban.protocol import MAX_CELLS
from traffictwin.urban.spatial import MAX_ZONES, OUTSIDE

__all__ = [
    "GROUP_COLUMNS",
    "MAX_GROUP_SETS",
    "MAX_PLANS",
    "PLAN_COLUMNS",
    "PLAN_EFFECT_COLUMNS",
    "PLAN_TRACE_MEAN_COLUMNS",
    "parse_groups",
    "plan_effects",
]

GROUP_COLUMNS = ("zone_id", "group_set", "group")
PLAN_COLUMNS = ("plan", "reference", "group_set", "group")
PLAN_EFFECT_COLUMNS = (*EFFECT_COLUMNS, *PLAN_COLUMNS)
PLAN_TRACE_MEAN_COLUMNS = (*TRACE_MEAN_COLUMNS, *PLAN_COLUMNS)
MAX_GROUP_SETS = 4
MIN_PLANS = 2
MAX_PLANS = 4
MAX_GROUP_BYTES = 256_000
SHA256 = re.compile(r"[0-9a-f]{64}")
SCOPES = {"overall": 0, "zone": 1, "group": 2}

# (plan, trace, seed, policy, age_ms, variant, outage)
PlanRunKey = tuple[str, int, int, str, int, str, bool]
# (trace, seed, age_ms, variant, outage, zone_id, bin_start_us)
OriginKey = tuple[int, int, int, str, bool, str, int]


def _sequence(value: object, name: str) -> Sequence[Any]:
    if isinstance(value, str | bytes | bytearray) or not isinstance(value, Sequence):
        raise ValueError(f"{name} must be a sequence")
    return value


def _zone_ids(zone_ids: Sequence[str]) -> list[str]:
    items = list(_sequence(zone_ids, "zone_ids"))
    if not 1 <= len(items) <= MAX_ZONES:
        raise ValueError(f"zone_ids must name 1 to {MAX_ZONES} zones")
    for index, zone in enumerate(items):
        if not isinstance(zone, str) or not IDENTIFIER.fullmatch(zone) or zone == OUTSIDE:
            raise ValueError(f"zone_ids[{index}] must be an identifier other than {OUTSIDE!r}")
    if len(set(items)) != len(items):
        raise ValueError("zone_ids must be unique")
    return items


def parse_groups(raw: bytes | None, zone_ids: Sequence[str]) -> list[dict[str, str]]:
    """Read zone group sets from a strict UTF-8 CSV ``zone_id,group_set,group``.

    ``zone_ids`` are the named zones (``Zones.ids``, without ``outside``). Each
    group set (at most :data:`MAX_GROUP_SETS`) must assign every named zone to
    exactly one group. ``outside`` may not appear in the file; it is added as
    its own group in every set. ``None`` means no groups and returns ``[]``.

    Returns rows with exactly :data:`GROUP_COLUMNS`, sorted by group set, group
    and zone. Raises ``ValueError`` for any malformed or incomplete input.
    """
    zones = _zone_ids(zone_ids)
    if raw is None:
        return []
    if not isinstance(raw, bytes):
        raise ValueError("Zone groups must be bytes or None")
    if len(raw) > MAX_GROUP_BYTES:
        raise ValueError("Zone groups table exceeds 256 kB")
    limit, known = MAX_GROUP_SETS * len(zones), set(zones)
    assigned: dict[str, dict[str, str]] = {}
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        header = next(reader, [])
        if len(header) != len(GROUP_COLUMNS) or set(header) != set(GROUP_COLUMNS):
            raise ValueError("Expected exactly the columns zone_id, group_set, group")
        for line, values in enumerate(reader, 2):
            if line - 1 > limit:
                raise ValueError(f"At most {limit} zone group rows are supported")
            if len(values) != len(header):
                raise ValueError(f"Invalid width at row {line}")
            row = dict(zip(header, values, strict=True))
            if not all(IDENTIFIER.fullmatch(row[column]) for column in GROUP_COLUMNS):
                raise ValueError(f"Use identifiers [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}} at row {line}")
            if row["zone_id"] not in known:
                raise ValueError(f"Row {line} names a zone outside the study zones")
            if row["group"] == OUTSIDE:
                raise ValueError(f"Row {line} uses the reserved group {OUTSIDE!r}")
            members = assigned.setdefault(row["group_set"], {})
            if len(assigned) > MAX_GROUP_SETS:
                raise ValueError(f"At most {MAX_GROUP_SETS} group sets are supported")
            if row["zone_id"] in members:
                raise ValueError(f"Row {line} assigns a zone twice in one group set")
            members[row["zone_id"]] = row["group"]
    except (UnicodeError, csv.Error):
        raise ValueError("Use a UTF-8 CSV with complete rows") from None
    if not assigned:
        raise ValueError("Provide at least one zone group row after the header")
    for members in assigned.values():
        if len(members) != len(zones):
            missing = len(zones) - len(members)
            raise ValueError(f"A group set leaves {missing} zones without a group")
    rows = [
        {"zone_id": zone, "group_set": name, "group": group}
        for name, members in assigned.items()
        for zone, group in [*members.items(), (OUTSIDE, OUTSIDE)]
    ]
    return sorted(rows, key=lambda row: (row["group_set"], row["group"], row["zone_id"]))


def _plans(plans: Sequence[str]) -> list[str]:
    items = list(_sequence(plans, "plans"))
    if not MIN_PLANS <= len(items) <= MAX_PLANS:
        raise ValueError(f"plans must list {MIN_PLANS} to {MAX_PLANS} site plans")
    for index, plan in enumerate(items):
        if not isinstance(plan, str) or not IDENTIFIER.fullmatch(plan):
            raise ValueError(f"plans[{index}] must be an ASCII identifier")
    if len(set(items)) != len(items):
        raise ValueError("plans must be unique")
    return items


def _group_sets(groups: Sequence[dict[str, str]]) -> dict[str, dict[str, str]]:
    sets: dict[str, dict[str, str]] = {}
    for index, row in enumerate(_sequence(groups, "groups")):
        where = f"groups[{index}]"
        if not isinstance(row, Mapping) or set(row) != set(GROUP_COLUMNS):
            raise ValueError(f"{where} must have exactly the keys {list(GROUP_COLUMNS)}")
        zone, name, group = (_label(row, column, where) for column in GROUP_COLUMNS)
        if (zone == OUTSIDE) != (group == OUTSIDE):
            raise ValueError(f"{where} must keep {OUTSIDE!r} as its own group")
        members = sets.setdefault(name, {})
        if len(sets) > MAX_GROUP_SETS:
            raise ValueError(f"groups may hold at most {MAX_GROUP_SETS} group sets")
        if zone in members:
            raise ValueError(f"{where} assigns a zone twice in one group set")
        members[zone] = group
    return sets


def _project(row: object, where: str, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        raise ValueError(f"{where} must be a mapping")
    missing = sorted(keys - set(row))
    if missing:
        raise ValueError(f"{where} is missing the keys {missing}")
    return {key: row[key] for key in keys}


def _expected(settings: Settings, plans: list[str]) -> set[PlanRunKey]:
    outages = (False, True) if settings.outages else (False,)
    expected: set[PlanRunKey] = set()
    for index in range(len(settings.contexts)):
        start = settings.first_seed + index * settings.seeds_per_trace
        for seed, plan, policy, age, variant, outage in product(
            range(start, start + settings.seeds_per_trace),
            plans,
            settings.policies,
            settings.ages_ms,
            settings.variants,
            outages,
        ):
            expected.add((plan, index + 1, seed, policy, age, variant, outage))
    return expected


def _check_runs(
    runs: Sequence[dict[str, Any]], settings: Settings, plans: list[str]
) -> dict[PlanRunKey, dict[str, Any]]:
    traces = len(settings.contexts)
    checked: dict[PlanRunKey, dict[str, Any]] = {}
    tasks: dict[tuple[int, int], str] = {}
    for index, row in enumerate(_sequence(runs, "runs")):
        where = f"runs[{index}]"
        data = _project(row, where, RUN_KEYS | {"plan", "tasks_sha256"})
        plan = _label(data, "plan", where)
        if plan not in plans:
            raise ValueError(f"{where}.plan is not one of the declared plans")
        digest = data.pop("tasks_sha256")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError(f"{where}.tasks_sha256 must be a lowercase SHA-256 hex digest")
        del data["plan"]
        _, key, _, _ = _fields(data, where, RUN_KEYS, traces)
        full: PlanRunKey = (plan, *key)
        if full in checked:
            raise ValueError(f"{where} repeats an earlier plan, trace, seed, policy and condition")
        if tasks.setdefault(key[:2], digest) != digest:
            raise ValueError(f"{where} pairs a different task stream across plans or policies")
        checked[full] = data
    expected = _expected(settings, plans)
    if set(checked) != expected:
        missing, extra = len(expected - set(checked)), len(set(checked) - expected)
        raise ValueError(
            "runs must hold every trace, seed, policy, condition and plan exactly once "
            f"({missing} missing, {extra} unexpected)"
        )
    for full, data in checked.items():
        if data["offered"] != checked[(plans[0], *full[1:])]["offered"]:
            raise ValueError("offered tasks differ across plans for the same trace and seed")
    return checked


def _check_cells(
    cells: Sequence[dict[str, Any]],
    runs: Mapping[PlanRunKey, dict[str, Any]],
    settings: Settings,
    plans: list[str],
) -> dict[PlanRunKey, list[dict[str, Any]]]:
    rows = _sequence(cells, "cells")
    if len(rows) > MAX_CELLS * len(plans):
        raise ValueError("Too many site and zone cells for the declared plans")
    traces = len(settings.contexts)
    by_run: dict[PlanRunKey, list[dict[str, Any]]] = {}
    origin: dict[tuple[str, str], dict[OriginKey, int]] = {}
    for index, row in enumerate(rows):
        where = f"cells[{index}]"
        data = _project(row, where, CELL_KEYS | {"plan"})
        plan = _label(data, "plan", where)
        del data["plan"]
        _, key, offered, _ = _fields(data, where, CELL_KEYS, traces)
        zone = _label(data, "zone_id", where)
        start = _integer(data, "bin_start_us", where, 0, MAX_BIN_START_US)
        _label(data, "ingress", where, empty=True)
        full: PlanRunKey = (plan, *key)
        if full not in runs:
            raise ValueError(f"{where} has no matching run")
        by_run.setdefault(full, []).append(data)
        trace, seed, policy, age, variant, outage = key
        sums = origin.setdefault((plan, policy), {})
        spot: OriginKey = (trace, seed, age, variant, outage, zone, start)
        sums[spot] = sums.get(spot, 0) + offered
    if origin:
        first = origin.get((plans[0], settings.policies[0]), {})
        for plan, policy in product(plans, settings.policies):
            if origin.get((plan, policy), {}) != first:
                raise ValueError(
                    "offered tasks per origin zone and bin differ across plans or policies"
                )
    return by_run


def _relabel(
    row: dict[str, Any], policy: str, reference: str, group_set: str = ""
) -> dict[str, Any]:
    plan = row["policy"]
    out = {**row, "policy": policy, "plan": plan, "reference": reference}
    out.update(group_set="", group="")
    if group_set and row["scope"] == "zone":
        out.update(scope="group", zone_id="", group_set=group_set, group=row["zone_id"])
    return out


def _suffix(data: Sequence[dict[str, Any]], plans: list[str], start: int) -> list[dict[str, Any]]:
    """Keep rows whose plan (in the ``policy`` slot) is ``plans[start]`` or later."""
    kept = set(plans[start:])
    return [row for row in data if row["policy"] in kept]


def _order(row: Mapping[str, Any], policies: list[str], plans: list[str]) -> tuple[Any, ...]:
    return (
        SCOPES[row["scope"]],
        row["group_set"],
        row["group"],
        row["zone_id"],
        row["age_ms"],
        row["variant"],
        row["outage"],
        policies.index(row["policy"]),
        plans.index(row["plan"]),
        plans.index(row["reference"]),
        row["stratum"],
        row.get("trace", 0),
    )


def plan_effects(
    runs: Sequence[dict[str, Any]],
    cells: Sequence[dict[str, Any]],
    *,
    plans: Sequence[str],
    groups: Sequence[dict[str, str]],
    settings: Settings,
    pairwise: bool = False,
) -> dict[str, Any]:
    """Estimate paired on-time effects of each candidate site plan against ``plans[0]``.

    ``runs`` and ``cells`` are flattened urban v1 report rows from every plan,
    each with an added ``plan``; runs also need ``tasks_sha256``. Other extra
    columns are ignored. Every trace, seed, policy, condition and plan implied
    by ``settings`` must appear exactly once. Plans must share the task stream
    (``tasks_sha256``) and ``offered`` per run, and cells must offer the same
    tasks per origin zone and bin across plans and policies (ingress ignored).
    ``groups`` are rows from :func:`parse_groups` (``[]`` for none) and must
    cover exactly the zones present in ``cells``.

    ``pairwise=True`` instead contrasts every later plan with every earlier
    plan once (``plan`` minus ``reference``), each from the same raw paired
    runs restricted to the reference and later plans. The default ``False``
    keeps the single-reference output unchanged.

    Returns ``effects`` (columns :data:`PLAN_EFFECT_COLUMNS`) and
    ``trace_means`` (columns :data:`PLAN_TRACE_MEAN_COLUMNS`) with scopes
    ``overall``, ``zone`` and ``group``. Raises ``ValueError`` on invalid input.
    """
    if not isinstance(settings, Settings):
        raise ValueError("settings must be urban v1 Settings")
    if not isinstance(pairwise, bool):
        raise ValueError("pairwise must be a bool")
    names = _plans(plans)
    sets = _group_sets(groups)
    checked = _check_runs(runs, settings, names)
    by_run = _check_cells(cells, checked, settings, names)
    zones = {row["zone_id"] for rows in by_run.values() for row in rows}
    if sets and not zones:
        raise ValueError("zone groups need cells")
    for members in sets.values():
        if set(members) != zones:
            raise ValueError("every group set must assign exactly the zones present in cells")
    policies: list[str] = list(settings.policies)
    references = range(len(names) - 1) if pairwise else range(1)
    effects: list[dict[str, Any]] = []
    trace_means: list[dict[str, Any]] = []
    for policy in policies:
        keys = [key for key in checked if key[3] == policy]
        pruns = [{**checked[key], "policy": key[0]} for key in keys]
        pcells = [{**row, "policy": key[0]} for key in keys for row in by_run.get(key, [])]
        variants: list[tuple[str, list[dict[str, Any]]]] = [("", pcells)]
        for name in sorted(sets):
            variants.append((name, _pool(pcells, sets[name])))
        for (name, data), start in product(variants, references):
            reference = names[start]
            result = blocked_effects(
                _suffix(pruns, names, start),
                _suffix(data, names, start),
                contexts=settings.contexts,
                weights=settings.weights,
                baseline=reference,
                repetitions=settings.repetitions,
                seed=settings.resampling_seed,
            )
            for row in result["effects"]:
                if not name or row["scope"] == "zone":
                    effects.append(_relabel(row, policy, reference, name))
            for row in result["trace_means"]:
                if not name or row["scope"] == "zone":
                    trace_means.append(_relabel(row, policy, reference, name))
    effects.sort(key=lambda row: _order(row, policies, names))
    trace_means.sort(key=lambda row: _order(row, policies, names))
    families = [("overall", ""), ("zone", "")] + [("group", name) for name in sorted(sets)]
    for row in effects:
        row["holm_p_value"] = None
    for scope, name in families:
        family = [
            row
            for row in effects
            if row["scope"] == scope and row["group_set"] == name and not row["stratum"]
        ]
        for row, adjusted in zip(family, holm([row["p_value"] for row in family]), strict=True):
            row["holm_p_value"] = adjusted
    return {
        "effects": [{column: row[column] for column in PLAN_EFFECT_COLUMNS} for row in effects],
        "trace_means": [
            {column: row[column] for column in PLAN_TRACE_MEAN_COLUMNS} for row in trace_means
        ],
    }


def _pool(cells: list[dict[str, Any]], members: Mapping[str, str]) -> list[dict[str, Any]]:
    """Sum cell counts per group, run, bin and ingress before any rate is formed."""
    pooled: dict[tuple[RunKey, str, int, str], dict[str, Any]] = {}
    for row in cells:
        run: RunKey = (
            row["trace"],
            row["seed"],
            row["policy"],
            row["age_ms"],
            row["variant"],
            row["outage"],
        )
        group = members[row["zone_id"]]
        key = (run, group, row["bin_start_us"], row["ingress"])
        if key not in pooled:
            pooled[key] = {**row, "zone_id": group, "offered": 0, "on_time": 0}
        pooled[key]["offered"] += row["offered"]
        pooled[key]["on_time"] += row["on_time"]
    return list(pooled.values())
