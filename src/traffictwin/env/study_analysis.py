"""Paired trace estimates, changes from fresh observations and robustness summaries."""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations, product
from statistics import fmean
from typing import Any

from traffictwin.env.study_plan import StudyPlan
from traffictwin.env.study_stats import holm, summarize_pairs

Row = dict[str, Any]
Matrix = list[list[float | None]]
CLASSES = ("T1", "T2", "T3")


def _value(row: Row, metric: str) -> float | None:
    if metric in CLASSES:
        return row["classes"][metric]["on_time_rate"]  # type: ignore[no-any-return]
    if metric in ("outage_window", "recovery"):
        group = row["window" if metric == "outage_window" else metric]
        return group["on_time_rate"] if group is not None else None
    value: float | None = row[metric]
    return value


def _minus(left: Matrix, right: Matrix) -> Matrix:
    return [
        [None if a is None or b is None else a - b for a, b in zip(x, y, strict=True)]
        for x, y in zip(left, right, strict=True)
    ]


def _mean(values: Matrix) -> float | None:
    if any(None in row for row in values):
        return None
    return fmean(fmean(v for v in row if v is not None) for row in values)


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


def _robustness(
    scores: dict[str, float | None], reference: dict[str, float | None], baseline: str
) -> Row:
    """Compare the order of every pair. A tie on just one side scores zero."""
    result: Row = {"scores": scores, "ranking": [], "rank_agreement": None, "sign_agreement": None}
    if None in scores.values():
        return result
    current = {k: v for k, v in scores.items() if v is not None}
    result["ranking"] = [
        " = ".join(key for key, value in current.items() if value == score)
        for score in sorted(set(current.values()), reverse=True)
    ]
    if None in reference.values():
        return result
    ref = {k: v for k, v in reference.items() if v is not None}
    pairs = []
    for a, b in combinations(current, 2):
        now = _sign(current[a] - current[b])
        before = _sign(ref[a] - ref[b])
        pairs.append(1 if now == before else now * before)
    result["rank_agreement"] = fmean(pairs)
    result["sign_agreement"] = fmean(
        _sign(current[k] - current[baseline]) == _sign(ref[k] - ref[baseline])
        for k in current
        if k != baseline
    )
    return result


def _directions(outage: bool, age: int, policy: str, means: dict[str, float | None]) -> Row:
    """Count descriptive signs of one primary contrast across link variants, in plan order."""
    signs = {k: None if v is None else _sign(v) for k, v in means.items()}
    reference = next(iter(signs))
    first = signs[reference]
    return {
        "outage": outage,
        "age_ms": age,
        "policy": policy,
        "reference": reference,
        "signs": signs,
        "agree": None if first is None else sum(sign == first for sign in signs.values()),
        "available": sum(sign is not None for sign in signs.values()),
        "total": len(signs),
    }


def _direction(row: Row) -> int:
    """Only resolve a direction when both pointwise and family checks support it."""
    interval = row["interval"]
    p = row["holm_p_value"]
    if not interval or p is None or p > 0.05:
        return 0
    return 1 if interval[0] > 0 else -1 if interval[1] < 0 else 0


def _crossing(points: Sequence[Row]) -> Row:
    observed: list[list[int]] = []
    supported: list[list[int]] = []
    previous = None
    resolved = None
    missing = []
    for point in points:
        if point["mean"] is None:
            missing.append(point["age_ms"])
            continue
        if point["mean"] != 0:
            if previous is not None and _sign(previous["mean"]) != _sign(point["mean"]):
                observed.append([previous["age_ms"], point["age_ms"]])
            previous = point
        if _direction(point):
            if resolved is not None and _direction(resolved) != _direction(point):
                supported.append([resolved["age_ms"], point["age_ms"]])
            resolved = point
    if len(points) < 2:
        status = "One age only"
    elif supported:
        status = "Reversal supported at the indicated endpoints"
    elif points[0]["family"] == "exploratory":
        status = "Exploratory sign change" if observed else "Exploratory comparison"
    elif observed:
        status = "Observed sign change, evidence inconclusive"
    elif any(p["mean"] is None for p in points):
        status = "Missing comparisons"
    elif all(_direction(p) != 0 for p in points):
        status = "No reversal in the tested range"
    else:
        status = "No observed reversal, evidence inconclusive"
    if missing:
        status += " · some ages unavailable"
    return {
        "brackets": observed,
        "supported_brackets": supported,
        "status": status,
        "missing_ages_ms": missing,
    }


def analyse(plan: StudyPlan, runs: Sequence[Row]) -> Row:
    """Use identical (trace, seed) keys for every within-study subtraction."""
    lookup = {
        (r["variant"], r["outage"], r["age_ms"], r["policy"], r["trace"], r["seed"]): r
        for r in runs
    }
    traces = len({row["trace"] for row in runs})
    if not traces or len(lookup) != len(runs) or len(runs) != traces * plan.runs_per_trace():
        raise ValueError("study requires a complete grid of unique runs")
    baseline = plan.policies[0]
    metrics = ["on_time_rate", "macro_on_time_rate", *CLASSES]
    if plan.outages:
        metrics.extend(("outage_window", "recovery"))
    primary_family: list[Row] = []
    contrasts: list[Row] = []
    conditions: list[Row] = []
    outage_effects: list[Row] = []
    reference: dict[tuple[bool, int], dict[str, float | None]] = {}
    primary_rows: dict[tuple[str, bool, str], list[Row]] = {}
    variant_means: dict[tuple[bool, int, str], dict[str, float | None]] = {}

    def values(variant: str, outage: bool, age: int, policy: str, metric: str) -> Matrix:
        return [
            [
                _value(lookup[(variant, outage, age, policy, i + 1, s)], metric)
                for s in plan.seeds(i)
            ]
            for i in range(traces)
        ]

    def stats(data: Matrix, *, primary: bool = False, equivalence: bool = False) -> Row:
        result = summarize_pairs(
            data,
            repetitions=plan.repetitions,
            seed=plan.resampling_seed,
            margin=plan.margin if equivalence else None,
        )
        result["holm_p_value"] = None
        result["family"] = "primary" if primary else "exploratory"
        if primary:
            primary_family.append(result)
        return result

    states = (False, True) if plan.outages else (False,)
    for variant, outage in product(plan.variants, states):
        fresh: dict[tuple[str, str], Matrix] = {}
        for age in plan.ages_ms:
            cell = {"variant": variant, "outage": outage, "age_ms": age}
            scores: dict[str, float | None] = {}
            for metric in metrics:
                base = values(variant, outage, age, baseline, metric)
                primary = metric == plan.primary and variant == plan.variants[0] and not outage
                for policy in plan.policies:
                    raw = (
                        base if policy == baseline else values(variant, outage, age, policy, metric)
                    )
                    if metric == plan.primary:
                        scores[policy] = _mean(raw)
                    if outage and metric in {plan.primary, "outage_window", "recovery"}:
                        available = values(variant, False, age, policy, metric)
                        outage_effects.append(
                            {
                                **cell,
                                "policy": policy,
                                "metric": metric,
                                **stats(_minus(raw, available)),
                            }
                        )
                    if policy == baseline:
                        continue
                    delta = _minus(raw, base)
                    effect = stats(delta, primary=primary, equivalence=metric == plan.primary)
                    key = (policy, metric)
                    if age == 0:
                        fresh[key] = delta
                    change = stats(_minus(delta, fresh[key]), primary=primary) if age else None
                    effect.update(cell, policy=policy, metric=metric, interaction=change)
                    contrasts.append(effect)
                    if metric == plan.primary:
                        primary_rows.setdefault((variant, outage, policy), []).append(effect)
                        variant_means.setdefault((outage, age, policy), {})[variant] = effect[
                            "mean"
                        ]
            first = reference.setdefault((outage, age), scores)
            conditions.append({**cell, **_robustness(scores, first, baseline)})
    adjusted = holm([item["p_value"] for item in primary_family])
    for item, p in zip(primary_family, adjusted, strict=True):
        item["holm_p_value"] = p
    crossovers = [
        {"variant": variant, "outage": outage, "policy": policy, **_crossing(points)}
        for (variant, outage, policy), points in primary_rows.items()
    ]
    return {
        "contrasts": contrasts,
        "robustness": conditions,
        "directions": [
            _directions(outage, age, policy, means)
            for (outage, age, policy), means in variant_means.items()
        ],
        "crossovers": crossovers,
        "outage_effects": outage_effects,
        "primary_tests": len(primary_family),
    }
