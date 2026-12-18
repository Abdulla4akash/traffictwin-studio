"""Block- and stratum-aware paired inference for urban trace studies.

This is an opt-in companion to :mod:`traffictwin.env.study`. Each mobility
trace carries a :class:`TraceContext`: the calendar date it was recorded, its
day type and period (together the *stratum*, ``day_type + "/" + period``) and
the *block* it belongs to. A block is the independent statistical unit. One
block may hold several traces and several strata, for example the morning and
evening windows of the same day. A recorded date belongs to exactly one block,
so one day can never count as two independent blocks.

Estimation for one policy-minus-baseline contrast, in one scope, under one
``(age_ms, variant, outage)`` condition:

1. For every trace and seed, the policy run is paired with the baseline run of
   the same trace, seed and condition. The primary metric is the on-time
   fraction ``on_time / offered``. The whole-run scope uses run totals. The zone
   scope sums the zone's cells over time bins and ingress first.
2. A trace mean averages its seed differences with equal weight.
3. A block-stratum mean averages the trace means of that block and stratum.
4. A stratum mean averages its block-stratum means with equal weight per block.
5. The weighted estimate is ``sum(weight[stratum] * stratum mean)`` with the
   declared stratum weights divided by their sum to absorb input rounding.

Uncertainty reuses :func:`traffictwin.env.study_stats.summarize_pairs` with one
row per independent block. A stratum row uses its block means. A weighted row
uses one block score ``sum(weight[stratum] * block-stratum mean)`` per block,
which is only formed when every block covers every stratum; otherwise blocks
would be dependent across strata or unequally represented, so the interval and
p-value are withheld (status ``incomplete_blocks``) and only the point estimate
is reported. Fewer than ``MINIMUM_BLOCKS`` blocks report the mean only.

A zero denominator (no offered tasks for the policy or the baseline in any
paired run) invalidates the trace and every row that depends on it. Nothing is
dropped or imputed.

Holm adjustment runs separately over two families: the weighted (``stratum ==
""``) whole-run rows and the weighted zone rows. Per-stratum rows report
unadjusted values and ``holm_p_value = None``.

Outputs carry aggregate identifiers only: policy, variant, zone, stratum and
block labels. No vehicle identifier, path, location trail, journey timestamp,
recorded date or input row appears in results or error messages.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from traffictwin.env.study_stats import MINIMUM_TRACES, holm, summarize_pairs

__all__ = [
    "EFFECT_COLUMNS",
    "MINIMUM_BLOCKS",
    "TRACE_MEAN_COLUMNS",
    "TraceContext",
    "blocked_effects",
    "validate_design",
]

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
CALENDAR_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MINIMUM_BLOCKS = MINIMUM_TRACES
CONFIDENCE = 0.95
WEIGHT_TOLERANCE = 1e-9
MAX_COUNT = 2**53
MAX_AGE_MS = 10**9
MAX_BIN_START_US = 10**15
MAX_REPETITIONS = 1_000_000
SEED_BOUND = 2**63

RUN_KEYS = frozenset(
    ("trace", "seed", "policy", "age_ms", "variant", "outage", "offered", "on_time")
)
CELL_KEYS = RUN_KEYS | {"zone_id", "bin_start_us", "ingress"}
EFFECT_COLUMNS = (
    "scope",
    "zone_id",
    "stratum",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "mean",
    "n_units",
    "status",
    "lower",
    "upper",
    "p_value",
    "holm_p_value",
)
TRACE_MEAN_COLUMNS = (
    "scope",
    "zone_id",
    "stratum",
    "trace",
    "block_id",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "mean",
)
STATUSES = {
    "available": "Point estimate, interval and p-value across independent blocks.",
    "too_few_blocks": f"Fewer than {MINIMUM_BLOCKS} independent blocks: point estimate only.",
    "incomplete_blocks": (
        "Weighted row whose blocks do not each cover every stratum: point estimate only."
    ),
    "zero_denominator": "A paired run offered no tasks in this scope: no estimate.",
}

# (trace, seed, policy, age_ms, variant, outage)
RunKey = tuple[int, int, str, int, str, bool]
Condition = tuple[int, str, bool]
Totals = dict[RunKey, tuple[int, int]]


class TraceContext(BaseModel):
    """Recording context of one mobility trace, in trace order."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)

    recorded_date: str
    day_type: str
    period: str
    block_id: str

    @field_validator("recorded_date")
    @classmethod
    def _calendar_date(cls, value: str) -> str:
        if not CALENDAR_DATE.fullmatch(value):
            raise ValueError("recorded_date must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError("recorded_date must be a real calendar date") from None
        return value

    @field_validator("day_type", "period", "block_id")
    @classmethod
    def _identifier(cls, value: str) -> str:
        if not IDENTIFIER.fullmatch(value):
            raise ValueError("must be an ASCII identifier [A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
        return value

    @property
    def stratum(self) -> str:
        return f"{self.day_type}/{self.period}"


def _is_real(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _design(
    contexts: Sequence[TraceContext], weights: Mapping[str, float]
) -> tuple[list[TraceContext], dict[str, float]]:
    if isinstance(contexts, str | bytes | bytearray) or not isinstance(contexts, Sequence):
        raise ValueError("contexts must be a sequence of TraceContext")
    items = list(contexts)
    if not items:
        raise ValueError("contexts must describe at least one trace")
    for index, context in enumerate(items):
        if not isinstance(context, TraceContext):
            raise ValueError(f"contexts[{index}] must be a TraceContext")
    if not isinstance(weights, Mapping):
        raise ValueError("weights must map each stratum to its weight")
    if not all(isinstance(key, str) for key in weights):
        raise ValueError("weights keys must be stratum strings day_type/period")
    observed = {context.stratum for context in items}
    missing, undeclared = sorted(observed - set(weights)), sorted(set(weights) - observed)
    if missing or undeclared:
        raise ValueError(
            "weights must declare exactly the observed strata; "
            f"missing {missing}, undeclared {undeclared}"
        )
    checked: dict[str, float] = {}
    for key in sorted(weights):
        value = weights[key]
        if not _is_real(value) or not 0 < value <= 1:
            raise ValueError(f"weight for stratum {key} must be a fraction in (0, 1]")
        checked[key] = float(value)
    if abs(math.fsum(checked.values()) - 1.0) > WEIGHT_TOLERANCE:
        raise ValueError("stratum weights must sum to 1")
    block_of_date: dict[str, str] = {}
    for index, context in enumerate(items):
        if block_of_date.setdefault(context.recorded_date, context.block_id) != context.block_id:
            raise ValueError(
                f"contexts[{index}] puts an already used recorded date in another block; "
                "one day cannot count as two independent blocks"
            )
    return items, checked


def validate_design(contexts: Sequence[TraceContext], weights: Mapping[str, float]) -> None:
    """Raise ``ValueError`` unless contexts and declared stratum weights form a valid design.

    The weights must map exactly the observed strata to finite positive numbers
    that sum to 1 (a sole stratum has weight 1). A recorded date may belong to
    one block only. A block may span several strata.
    """

    _design(contexts, weights)


def _integer(row: Mapping[str, Any], key: str, where: str, low: int, high: int) -> int:
    value = row[key]
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{where}.{key} must be an integer from {low} to {high}")
    return value


def _label(row: Mapping[str, Any], key: str, where: str, *, empty: bool = False) -> str:
    value = row[key]
    if not isinstance(value, str) or not (IDENTIFIER.fullmatch(value) or (empty and not value)):
        raise ValueError(f"{where}.{key} must be an ASCII identifier")
    return value


def _fields(
    row: object, where: str, keys: frozenset[str], traces: int
) -> tuple[Mapping[str, Any], RunKey, int, int]:
    if not isinstance(row, Mapping):
        raise ValueError(f"{where} must be a mapping")
    names = set(row)
    if names != keys:
        missing = sorted(keys - names)
        raise ValueError(
            f"{where} must have exactly the keys {sorted(keys)}; "
            f"missing {missing}, {len(names - keys)} unexpected"
        )
    if type(row["outage"]) is not bool:
        raise ValueError(f"{where}.outage must be a boolean")
    key: RunKey = (
        _integer(row, "trace", where, 1, traces),
        _integer(row, "seed", where, -SEED_BOUND, SEED_BOUND - 1),
        _label(row, "policy", where),
        _integer(row, "age_ms", where, 0, MAX_AGE_MS),
        _label(row, "variant", where),
        row["outage"],
    )
    offered = _integer(row, "offered", where, 0, MAX_COUNT)
    on_time = _integer(row, "on_time", where, 0, offered)
    return row, key, offered, on_time


def _rows(value: object, name: str) -> Sequence[object]:
    if isinstance(value, str | bytes | bytearray) or not isinstance(value, Sequence):
        raise ValueError(f"{name} must be a sequence of mappings")
    return value


def _run_totals(runs: Sequence[object], traces: int) -> Totals:
    totals: Totals = {}
    for index, row in enumerate(_rows(runs, "runs")):
        _, key, offered, on_time = _fields(row, f"runs[{index}]", RUN_KEYS, traces)
        if key in totals:
            raise ValueError(f"runs[{index}] repeats an earlier trace, seed, policy and condition")
        totals[key] = (offered, on_time)
    return totals


def _seeds(totals: Totals) -> dict[int, list[int]]:
    seeds: dict[int, set[int]] = {}
    for key in totals:
        seeds.setdefault(key[0], set()).add(key[1])
    return {trace: sorted(values) for trace, values in seeds.items()}


def _check_grid(totals: Totals, traces: int, baseline: str) -> None:
    seeds = _seeds(totals)
    absent = sorted(set(range(1, traces + 1)) - set(seeds))
    if absent:
        raise ValueError(f"traces {absent} have contexts but no runs")
    policies = {key[2] for key in totals}
    conditions = {key[3:] for key in totals}
    if baseline not in policies:
        raise ValueError("baseline policy has no runs")
    if len(policies) < 2:
        raise ValueError("runs need at least one policy besides the baseline")
    expected = len(policies) * len(conditions) * sum(map(len, seeds.values()))
    if len(totals) != expected:
        raise ValueError(
            "runs must form a complete grid: every trace seed under every policy and "
            f"condition exactly once ({expected - len(totals)} runs missing)"
        )


def _zone_totals(cells: Sequence[object], runs: Totals, traces: int) -> dict[str, Totals]:
    """Sum cells per run and zone after checking they reconcile with the run totals."""
    zones: dict[str, Totals] = {}
    seen: set[tuple[RunKey, str, int, str]] = set()
    layout: dict[RunKey, set[tuple[str, int]]] = {}
    for index, row in enumerate(_rows(cells, "cells")):
        where = f"cells[{index}]"
        mapping, key, offered, on_time = _fields(row, where, CELL_KEYS, traces)
        if key not in runs:
            raise ValueError(f"{where} has no matching run")
        zone = _label(mapping, "zone_id", where)
        start = _integer(mapping, "bin_start_us", where, 0, MAX_BIN_START_US)
        ingress = _label(mapping, "ingress", where, empty=True)
        if (key, zone, start, ingress) in seen:
            raise ValueError(f"{where} repeats an earlier run, zone, bin and ingress")
        seen.add((key, zone, start, ingress))
        layout.setdefault(key, set()).add((zone, start))
        old = zones.setdefault(zone, {}).get(key, (0, 0))
        zones[zone][key] = (old[0] + offered, old[1] + on_time)
    if not zones:
        return {}
    first: dict[int, set[tuple[str, int]]] = {}
    for key, expected in runs.items():
        if key not in layout:
            raise ValueError("every run needs cells; a run has none")
        if layout[key] != first.setdefault(key[0], layout[key]):
            raise ValueError(f"trace {key[0]} runs do not share the same zone and bin layout")
        if any(key not in totals for totals in zones.values()):
            raise ValueError("every run needs explicit rows for every zone")
        summed = (
            sum(totals[key][0] for totals in zones.values()),
            sum(totals[key][1] for totals in zones.values()),
        )
        if summed != expected:
            raise ValueError(f"trace {key[0]} cells do not add up to their run totals")
    return zones


def _options(baseline: str, repetitions: int, seed: int) -> None:
    if not isinstance(baseline, str) or not IDENTIFIER.fullmatch(baseline):
        raise ValueError("baseline must be an ASCII identifier")
    if type(repetitions) is not int or not 1 <= repetitions <= MAX_REPETITIONS:
        raise ValueError(f"repetitions must be an integer from 1 to {MAX_REPETITIONS}")
    if type(seed) is not int or not -SEED_BOUND <= seed < SEED_BOUND:
        raise ValueError("seed must be a 64-bit integer")


class _Study:
    """Fixed design and paired run lookup shared by every contrast."""

    def __init__(
        self,
        contexts: list[TraceContext],
        weights: dict[str, float],
        runs: Totals,
        baseline: str,
        repetitions: int,
        seed: int,
    ) -> None:
        self.contexts = contexts
        self.weights = weights
        self.baseline = baseline
        self.repetitions = repetitions
        self.seed = seed
        self.seeds = _seeds(runs)
        self.policies = sorted({key[2] for key in runs} - {baseline})
        self.conditions: list[Condition] = sorted({key[3:] for key in runs})
        strata: dict[str, dict[str, list[int]]] = {}
        for trace, context in enumerate(contexts, start=1):
            strata.setdefault(context.stratum, {}).setdefault(context.block_id, []).append(trace)
        self.strata = strata
        self.blocks = sorted({context.block_id for context in contexts})
        self.complete = all(set(blocks) == set(self.blocks) for blocks in strata.values())

    def _trace_mean(
        self, totals: Totals, trace: int, policy: str, condition: Condition
    ) -> float | None:
        differences = []
        for seed in self.seeds[trace]:
            offered, on_time = totals[(trace, seed, policy, *condition)]
            base_offered, base_on_time = totals[(trace, seed, self.baseline, *condition)]
            if not offered or not base_offered:
                return None
            differences.append(on_time / offered - base_on_time / base_offered)
        return math.fsum(differences) / len(differences)

    def _summary(self, scores: list[float]) -> dict[str, Any]:
        summary = summarize_pairs(
            [[score] for score in scores],
            repetitions=self.repetitions,
            seed=self.seed,
            confidence=CONFIDENCE,
        )
        if summary["status"] != "available":
            return {"status": "too_few_blocks", "lower": None, "upper": None, "p_value": None}
        lower, upper = summary["interval"]
        return {
            "status": "available",
            "lower": lower,
            "upper": upper,
            "p_value": summary["p_value"],
        }

    def contrast(
        self, totals: Totals, scope: str, zone: str, policy: str, condition: Condition
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return the effect rows (weighted first, then strata) and trace mean rows."""
        age, variant, outage = condition
        label = {"policy": policy, "age_ms": age, "variant": variant, "outage": outage}
        traces: dict[int, float | None] = {}
        means: list[dict[str, Any]] = []
        for trace, context in enumerate(self.contexts, start=1):
            traces[trace] = self._trace_mean(totals, trace, policy, condition)
            means.append(
                {
                    "scope": scope,
                    "zone_id": zone,
                    "stratum": context.stratum,
                    "trace": trace,
                    "block_id": context.block_id,
                    **label,
                    "mean": traces[trace],
                }
            )
        block_means: dict[str, dict[str, float | None]] = {}
        strata: list[dict[str, Any]] = []
        for stratum, blocks in sorted(self.strata.items()):
            per_block: dict[str, float | None] = {}
            for block, members in sorted(blocks.items()):
                values = [traces[trace] for trace in members]
                per_block[block] = (
                    None
                    if None in values
                    else math.fsum(v for v in values if v is not None) / len(values)
                )
            block_means[stratum] = per_block
            scores = [value for value in per_block.values() if value is not None]
            row = {"scope": scope, "zone_id": zone, "stratum": stratum, **label}
            if len(scores) < len(per_block):
                row.update(_invalid(len(per_block)))
            else:
                row.update(mean=math.fsum(scores) / len(scores), n_units=len(scores))
                row.update(self._summary(scores))
            strata.append(row)
        weighted = {"scope": scope, "zone_id": zone, "stratum": "", **label}
        if any(row["mean"] is None for row in strata):
            weighted.update(_invalid(len(self.blocks)))
        else:
            # Divide by the actual sum even within the accepted rounding tolerance.
            # The same denominator must apply to estimates and resampled block scores.
            total = math.fsum(self.weights.values())
            estimate = (
                math.fsum(self.weights[row["stratum"]] * row["mean"] for row in strata) / total
            )
            weighted.update(mean=estimate, n_units=len(self.blocks))
            if self.complete:
                scores = [
                    math.fsum(
                        weight * _known(block_means[stratum][block])
                        for stratum, weight in self.weights.items()
                    )
                    / total
                    for block in self.blocks
                ]
                weighted.update(self._summary(scores))
            else:
                weighted.update(status="incomplete_blocks", lower=None, upper=None, p_value=None)
        return [weighted, *strata], means


def _known(value: float | None) -> float:
    if value is None:
        raise AssertionError("block mean must be available")
    return value


def _invalid(n_units: int) -> dict[str, Any]:
    return {
        "mean": None,
        "n_units": n_units,
        "status": "zero_denominator",
        "lower": None,
        "upper": None,
        "p_value": None,
    }


def _method(study: _Study, zones: int) -> dict[str, Any]:
    return {
        "metric": "on-time fraction on_time / offered",
        "difference": (
            "policy minus baseline on-time fraction, paired by trace and seed within the "
            "same age_ms, variant and outage condition"
        ),
        "zone_metric": "zone counts summed over time bins and ingress before the fraction",
        "unit": "block",
        "weighting": (
            "equal seeds within trace, equal trace means within block and stratum, equal "
            "blocks within stratum, declared weights divided by their sum across strata"
        ),
        "cross_stratum_rule": (
            "weighted intervals use one weighted score per block and require every block to "
            "cover every stratum; otherwise status incomplete_blocks and no interval"
        ),
        "interval_method": "paired percentile bootstrap across independent blocks",
        "test_method": "two-sided sign-flip test across independent blocks",
        "holm_families": [
            "scope overall, stratum '' rows",
            "scope zone, stratum '' rows",
        ],
        "stratum_rows": "unadjusted; holm_p_value is None",
        "statuses": dict(STATUSES),
        "baseline": study.baseline,
        "strata": [
            {"stratum": stratum, "weight": weight, "n_blocks": len(study.strata[stratum])}
            for stratum, weight in study.weights.items()
        ],
        "n_blocks": len(study.blocks),
        "n_traces": len(study.contexts),
        "n_zones": zones,
        "complete_blocks": study.complete,
        "minimum_blocks": MINIMUM_BLOCKS,
        "confidence": CONFIDENCE,
        "repetitions": study.repetitions,
        "seed": study.seed,
        "effect_columns": list(EFFECT_COLUMNS),
        "trace_mean_columns": list(TRACE_MEAN_COLUMNS),
        "extra_columns": [],
    }


def blocked_effects(
    runs: Sequence[dict[str, Any]],
    cells: Sequence[dict[str, Any]],
    *,
    contexts: Sequence[TraceContext],
    weights: Mapping[str, float],
    baseline: str,
    repetitions: int,
    seed: int,
) -> dict[str, Any]:
    """Estimate block-aware paired on-time effects for whole runs and zones.

    ``runs`` hold exactly ``trace`` (1-based index into ``contexts``), ``seed``,
    ``policy``, ``age_ms``, ``variant``, ``outage``, ``offered`` and ``on_time``.
    ``cells`` hold the same keys plus ``zone_id``, ``bin_start_us`` and
    ``ingress`` (an identifier or ``""``), with explicit zero rows, and must add
    up to their run. Empty ``cells`` yields no zone rows. Malformed, incomplete
    or duplicated input raises ``ValueError``.

    Returns ``effects`` (columns :data:`EFFECT_COLUMNS`), ``trace_means``
    (columns :data:`TRACE_MEAN_COLUMNS`) and a ``method`` description.
    """

    ordered, checked = _design(contexts, weights)
    _options(baseline, repetitions, seed)
    totals = _run_totals(runs, len(ordered))
    _check_grid(totals, len(ordered), baseline)
    zones = _zone_totals(cells, totals, len(ordered))
    study = _Study(ordered, checked, totals, baseline, repetitions, seed)
    scopes = [("overall", "", totals)] + [("zone", zone, zones[zone]) for zone in sorted(zones)]
    effects: list[dict[str, Any]] = []
    trace_means: list[dict[str, Any]] = []
    for scope, zone, data in scopes:
        for condition in study.conditions:
            for policy in study.policies:
                rows, means = study.contrast(data, scope, zone, policy, condition)
                effects.extend(rows)
                trace_means.extend(means)
    for scope in ("overall", "zone"):
        family = [row for row in effects if row["scope"] == scope and not row["stratum"]]
        for row, adjusted in zip(family, holm([row["p_value"] for row in family]), strict=True):
            row["holm_p_value"] = adjusted
    for row in effects:
        row.setdefault("holm_p_value", None)
    return {
        "effects": [{column: row[column] for column in EFFECT_COLUMNS} for row in effects],
        "trace_means": trace_means,
        "method": _method(study, len(zones)),
    }
