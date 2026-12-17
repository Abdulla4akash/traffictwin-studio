"""Optional matched-seed benchmark analysis, independent of Studio's application imports."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from dataclasses import dataclass
from statistics import NormalDist, stdev
from typing import Any

from traffictwin import __version__

MINIMUM_PAIRS = 3
MAX_PLANNED_PAIRS = 100_000
ALPHA = 0.05


@dataclass(frozen=True)
class AnalysisOptions:
    metric: str | None
    equivalence_margin: float | None
    power_effect: float | None
    target_power: float

    def validate(self, metrics: tuple[str, ...], policies: int, seeds: int) -> None:
        if self.metric is not None:
            if self.metric not in metrics:
                raise ValueError(f"rank_metric must be one of {metrics}")
            if seeds > 1000:
                raise ValueError("result cards support at most 1000 matched seeds")
        if type(self.target_power) not in (int, float) or not 0.5 <= self.target_power <= 0.999:
            raise ValueError("target_power must be between 0.5 and 0.999")
        if self.power_effect is None and self.target_power != 0.8:
            raise ValueError("target_power requires power_effect")
        for key, value in (
            ("equivalence_margin", self.equivalence_margin),
            ("power_effect", self.power_effect),
        ):
            if value is None:
                continue
            if self.metric is None or policies < 2:
                raise ValueError(f"{key} requires rank_metric and at least two policy sets")
            if type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
                raise ValueError(f"{key} must be finite and positive")
            if self.metric.endswith("_rate") and value > 1:
                raise ValueError(f"{key} cannot exceed 1 for rates")


def _digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _t_critical(df: int) -> float:
    """Upper 5% Student t quantile for integer df, without SciPy.

    With t = sqrt(df) tan(theta), the central mass is proportional to the
    integral of cos(theta) ** (df - 1). Integrate by parts in steps of two,
    normalising each integral by its value at pi/2.
    """
    low, high = 0.0, 8.0
    for _ in range(55):
        t = (low + high) / 2
        angle = math.atan(t / math.sqrt(df))
        sine, cosine = math.sin(angle), math.cos(angle)
        if df % 2:
            mass = 2 * angle / math.pi
            term = 2 * sine * cosine / math.pi
            start = 2
        else:
            mass = sine
            term = sine * cosine**2 / 2
            start = 3
        for exponent in range(start, df, 2):
            mass += term
            term *= cosine**2 * exponent / (exponent + 1)
        if mass < 1 - 2 * ALPHA:
            low = t
        else:
            high = t
    return high


def _plan(effect: float, sd: float, target: float) -> dict[str, Any]:
    """Studio's two-sided paired normal approximation and bounded integer search."""
    normal = NormalDist()
    critical = normal.inv_cdf(1 - ALPHA / 2)

    def power(n: int) -> float:
        shift = math.sqrt(n) * (effect / sd)
        return normal.cdf(-critical - shift) + normal.cdf(shift - critical)

    low, high = MINIMUM_PAIRS, MAX_PLANNED_PAIRS
    if power(high) < target:
        return {"status": "exceeds_limit", "required_pairs": None}
    while low < high:
        mid = (low + high) // 2
        if power(mid) >= target:
            high = mid
        else:
            low = mid + 1
    return {"status": "available", "required_pairs": low}


def _comparison(
    deltas: list[float], total: int, options: AnalysisOptions, critical: float
) -> dict[str, Any]:
    n = len(deltas)
    result: dict[str, Any] = {"pairs": n, "missing_pairs": total - n}
    if n != total:
        return {**result, "status": "missing_data"}
    mean = math.fsum(deltas) / n
    result["mean_difference"] = mean
    if n < MINIMUM_PAIRS:
        return {**result, "status": "too_few_seeds"}
    sd = stdev(deltas)
    result["paired_sd"] = sd
    if not sd:
        return {**result, "status": "zero_variance"}
    result["status"] = "available"
    if options.equivalence_margin is not None:
        radius = critical * sd / math.sqrt(n)
        lower, upper = mean - radius, mean + radius
        margin = options.equivalence_margin
        result["equivalence"] = {
            "interval": [lower, upper],
            "demonstrated": lower > -margin and upper < margin,
        }
    if options.power_effect is not None:
        result["power"] = _plan(options.power_effect, sd, options.target_power)
    return result


def _result_card(
    report: dict[str, Any], options: AnalysisOptions, *, higher: bool
) -> dict[str, Any]:
    """Summarise the validated benchmark before attaching the card to its report."""
    metric = options.metric
    if metric is None:
        raise ValueError("result card requires rank_metric")
    rows = report["policy_sets"]
    seeds = report["seeds"]
    n = len(seeds)
    values = {row["name"]: [run[metric] for run in row["per_seed"]] for row in rows}
    missing = {
        name: [seed for seed, value in zip(seeds, series, strict=True) if value is None]
        for name, series in values.items()
    }
    complete = sum(
        all(value is not None for value in group) for group in zip(*values.values(), strict=True)
    )
    ranking = []
    if complete == n:
        means = {row["name"]: row["mean"][metric] for row in rows}
        ordered = sorted(means, key=lambda name: (-means[name] if higher else means[name], name))
        previous = None
        rank = 0
        for position, name in enumerate(ordered, 1):
            if means[name] != previous:
                rank = position
                previous = means[name]
            ranking.append({"name": name, "rank": rank, "mean": means[name]})
    card: dict[str, Any] = {
        "schema": "traffictwin.env.result_card.v1",
        "traffictwin_version": __version__,
        "model_version": report["model_version"],
        "evidence": report["evidence"],
        "limitations": report["limitations"],
        "scenario_sha256": report["scenario"]["fingerprint"],
        "report_without_card_sha256": _digest(report),
        "seeds": seeds.copy(),
        "resampling_seed": report["method"]["resampling_seed"],
        "baseline": report["baseline"],
        "metric": metric,
        "tasks_per_seed": report["tasks_per_seed"].copy(),
        "direction": "higher" if higher else "lower",
        "unit": "matched seed",
        "metric_denominator": {
            "on_time_rate": "all offered tasks",
            "drop_rate": "all offered tasks",
            "mean_latency_ms": "completed tasks only",
            "p95_latency_ms": "completed tasks only",
            "unit_seconds": "scenario duration per run (total unit-seconds)",
        }[metric],
        "requested_seeds": n,
        "complete_seeds": complete,
        "missing_seeds": missing,
        "ranking_method": "Matched seed means, equal weights, exact competition ties.",
        "ranking_status": "available" if ranking else "missing_data",
        "ranking": ranking,
    }
    if options.equivalence_margin is None and options.power_effect is None:
        return card
    card["comparison_method"] = "Policy minus baseline, assumes independent seeds, unadjusted."
    card["minimum_pairs"] = MINIMUM_PAIRS
    card["alpha"] = ALPHA
    critical = 0.0
    if options.equivalence_margin is not None:
        card["equivalence_margin"] = options.equivalence_margin
        card["equivalence_method"] = (
            "Paired t TOST, 90% interval strictly within symmetric bounds. Normal differences."
        )
        if n >= MINIMUM_PAIRS:
            critical = _t_critical(n - 1)
    if options.power_effect is not None:
        card["power_effect"] = options.power_effect
        card["target_power"] = options.target_power
        card["maximum_planned_pairs"] = MAX_PLANNED_PAIRS
        card["power_method"] = "Two-sided normal approximation, pilot paired SD, absolute effect."
    baseline = values[report["baseline"]]
    card["versus_baseline"] = {
        name: _comparison(
            [
                b - a
                for a, b in zip(baseline, series, strict=True)
                if a is not None and b is not None
            ],
            n,
            options,
            critical,
        )
        for name, series in values.items()
        if name != report["baseline"]
    }
    return card
