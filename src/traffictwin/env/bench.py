"""Compare policies on identical workloads with matched seeds.

Every policy set sees exactly the same vehicles and tasks for a given seed, so
the comparison is paired. The interval is a paired percentile bootstrap of the
mean difference and the test is a two-sided paired sign-flip test, the same
methods the Studio matched-seed study uses.
"""

from __future__ import annotations

import importlib
import itertools
import math
import random
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from traffictwin.env.model import EVIDENCE_LABEL, LIMITATIONS, MODEL_VERSION, Scenario
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES
from traffictwin.env.simulator import RunResult, percentile, simulate

MINIMUM_PAIRS = 3
NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
EXACT_SIGN_FLIP_MAX_PAIRS = 16
HIGHER_IS_BETTER = {"on_time_rate": True}
LOWER_IS_BETTER = ("drop_rate", "mean_latency_ms", "p95_latency_ms", "unit_seconds")
METRICS = ("on_time_rate", *LOWER_IS_BETTER)


@dataclass(frozen=True)
class PolicySet:
    """One named combination of a vehicle policy, a placement and a scaling rule.

    Each slot takes a baseline name, ``module:Class`` for your own code, or the
    class itself.
    """

    name: str
    vehicle: str | Callable[[], Any] = "always-offload"
    placement: str | Callable[[], Any] = "ingress"
    scaling: str | Callable[[], Any] = "fixed"

    def __post_init__(self) -> None:
        if not NAME_PATTERN.fullmatch(self.name):
            raise ValueError(
                f"cannot read policy set name {self.name!r}; use letters, digits, '.', '_' and "
                "'-', starting with a letter or digit, and write name=vehicle/placement/scaling"
            )

    def labels(self) -> tuple[str, str, str]:
        """Return the three policy names as they appear in reports."""

        return tuple(  # type: ignore[return-value]
            spec if isinstance(spec, str) else str(getattr(spec, "name", spec))
            for spec in (self.vehicle, self.placement, self.scaling)
        )

    @classmethod
    def parse(cls, text: str) -> PolicySet:
        """Read ``name=vehicle/placement/scaling``. Missing parts keep their defaults.

        A single baseline name with no ``=`` is used as both the name and the vehicle policy.
        """

        name, separator, spec = text.partition("=")
        parts = [part.strip() for part in (spec if separator else name).split("/")]
        if len(parts) > 3 or not all(parts):
            raise ValueError(f"cannot read policy set {text!r}; use name=vehicle/placement/scaling")
        parts += ["ingress", "fixed"][len(parts) - 1 :]
        return cls(name.strip(), parts[0], parts[1], parts[2])


def _build(
    kind: str, spec: str | Callable[[], Any], registry: Mapping[str, Callable[[], Any]]
) -> Any:  # noqa: ANN401
    if not isinstance(spec, str):
        instance = spec()
        if not isinstance(getattr(instance, "name", None), str):
            raise ValueError(f"your {kind} needs a string attribute called name")
        return instance
    if spec in registry:
        return registry[spec]()
    module_name, separator, attribute = spec.partition(":")
    if not separator:
        known = ", ".join(sorted(registry))
        raise ValueError(
            f"unknown {kind} {spec!r}. Use one of: {known}; or module:Class for your own code"
        )
    instance = getattr(importlib.import_module(module_name), attribute)()
    if not isinstance(getattr(instance, "name", None), str):
        raise ValueError(f"{spec} needs a string attribute called name")
    return instance


def run_policy_set(scenario: Scenario, policy_set: PolicySet, seed: int) -> RunResult:
    """Run one policy set once. Policies are built fresh for every run."""

    return simulate(
        scenario,
        seed=seed,
        vehicle_policy=_build("vehicle policy", policy_set.vehicle, VEHICLE_POLICIES),
        placement=_build("placement", policy_set.placement, PLACEMENTS),
        scaling=_build("scaling", policy_set.scaling, SCALINGS),
    )


def bootstrap_interval(
    differences: Sequence[float], *, confidence: float, repetitions: int, seed: int
) -> tuple[float, float]:
    """Paired percentile bootstrap interval for the mean difference."""

    rng = random.Random(seed)  # noqa: S311 - scientific resampling
    count = len(differences)
    means = [
        sum(differences[rng.randrange(count)] for _ in range(count)) / count
        for _ in range(repetitions)
    ]
    alpha = 1.0 - confidence
    return percentile(means, alpha / 2.0), percentile(means, 1.0 - alpha / 2.0)


def sign_flip_p_value(differences: Sequence[float], *, repetitions: int, seed: int) -> float:
    """Two-sided paired sign-flip test on the mean. Exact up to sixteen pairs."""

    count = len(differences)
    observed = abs(sum(differences) / count)
    tolerance = max(1e-15, observed * 1e-12)
    if count <= EXACT_SIGN_FLIP_MAX_PAIRS:
        extreme = sum(
            abs(sum(sign * value for sign, value in zip(signs, differences, strict=True)) / count)
            >= observed - tolerance
            for signs in itertools.product((-1.0, 1.0), repeat=count)
        )
        return float(extreme / 2**count)
    rng = random.Random(seed + 1)  # noqa: S311 - scientific randomisation
    extreme = sum(
        abs(sum((1.0 if rng.getrandbits(1) else -1.0) * value for value in differences) / count)
        >= observed - tolerance
        for _ in range(repetitions)
    )
    return (extreme + 1) / (repetitions + 1)


def _paired(
    baseline: Sequence[float | None],
    candidate: Sequence[float | None],
    *,
    confidence: float,
    repetitions: int,
    seed: int,
) -> dict[str, Any]:
    pairs = [(a, b) for a, b in zip(baseline, candidate, strict=True)]
    if any(a is None or b is None for a, b in pairs):
        return {"status": "unavailable", "reason": "a run completed no tasks"}
    differences = [float(b) - float(a) for a, b in pairs]  # type: ignore[arg-type]
    record: dict[str, Any] = {
        "status": "available",
        "pairs": len(differences),
        "mean_difference": math.fsum(differences) / len(differences),
    }
    if len(differences) < MINIMUM_PAIRS:
        record["status"] = "too_few_seeds"
        record["reason"] = f"an interval needs at least {MINIMUM_PAIRS} seeds"
        return record
    lower, upper = bootstrap_interval(
        differences, confidence=confidence, repetitions=repetitions, seed=seed
    )
    record["interval"] = [lower, upper]
    record["p_value"] = sign_flip_p_value(differences, repetitions=repetitions, seed=seed)
    return record


def run_benchmark(
    scenario: Scenario,
    policy_sets: Sequence[PolicySet],
    seeds: Sequence[int],
    *,
    confidence: float = 0.95,
    repetitions: int = 10_000,
    resampling_seed: int = 20_260_720,
    on_run: Callable[[PolicySet, int, RunResult], None] | None = None,
) -> dict[str, Any]:
    """Run every policy set on every seed and compare each one with the first.

    ``on_run`` receives every finished run, for example to write it to disk.
    """

    names = [item.name for item in policy_sets]
    if not policy_sets or len(names) != len({name.lower() for name in names}):
        raise ValueError(
            "give at least one policy set, each with a different name (upper and lower case "
            "letters count as the same)"
        )
    if not seeds or len(seeds) != len(set(seeds)) or min(seeds) < 0:
        raise ValueError("give at least one seed; seeds must be different and not negative")
    if not 0.8 <= confidence <= 0.99 or repetitions < 1000:
        raise ValueError("confidence must be 0.80 to 0.99 and repetitions at least 1000")
    runs: dict[str, list[Mapping[str, float | None]]] = {}
    for item in policy_sets:
        runs[item.name] = []
        for seed in seeds:
            result = run_policy_set(scenario, item, seed)
            runs[item.name].append(result.summary)
            if on_run is not None:
                on_run(item, seed, result)
    tasks = [runs[names[0]][index]["tasks"] for index in range(len(seeds))]
    for name in names:
        if [run["tasks"] for run in runs[name]] != tasks:
            raise RuntimeError("policy sets did not see identical workloads")
    baseline = names[0]
    rows: list[dict[str, Any]] = []
    for item in policy_sets:
        means: dict[str, float | None] = {}
        for metric in (*METRICS, "offload_share", "forward_share"):
            values = [run[metric] for run in runs[item.name]]
            known = [value for value in values if value is not None]
            means[metric] = math.fsum(known) / len(known) if len(known) == len(values) else None
        rows.append(
            {
                "name": item.name,
                "vehicle": item.labels()[0],
                "placement": item.labels()[1],
                "scaling": item.labels()[2],
                "mean": means,
                "per_seed": [dict(run) for run in runs[item.name]],
                "versus_baseline": None
                if item.name == baseline
                else {
                    metric: _paired(
                        [run[metric] for run in runs[baseline]],
                        [run[metric] for run in runs[item.name]],
                        confidence=confidence,
                        repetitions=repetitions,
                        seed=resampling_seed,
                    )
                    for metric in METRICS
                },
            }
        )
    return {
        "schema": "traffictwin.env.benchmark.v1",
        "model_version": MODEL_VERSION,
        "evidence": EVIDENCE_LABEL,
        "limitations": LIMITATIONS,
        "scenario": {
            "name": scenario.name,
            "description": scenario.description,
            "fingerprint": scenario.fingerprint(),
            "duration_s": scenario.duration_s,
            "vehicles": len(scenario.mobility.vehicles),
            "rsus": len(scenario.rsus),
            "mobility_source": scenario.mobility.source,
        },
        "seeds": list(seeds),
        "tasks_per_seed": tasks,
        "baseline": baseline,
        "method": {
            "pairing": "same scenario and seed give the same vehicles and tasks",
            "seeds": "a seed sets the workload and the random draws of any random policy",
            "estimand": "mean paired difference, policy set minus baseline",
            "interval": "paired percentile bootstrap of the mean",
            "test": "two-sided paired sign-flip test of the mean",
            "confidence": confidence,
            "repetitions": repetitions,
            "resampling_seed": resampling_seed,
            "multiple_comparisons": "not adjusted",
        },
        "policy_sets": rows,
    }


def _number(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None or math.isnan(value) else f"{value:.{digits}f}"


def benchmark_markdown(report: Mapping[str, Any]) -> str:
    """Render one benchmark as a short Markdown report."""

    scenario = report["scenario"]
    lines = [
        f"# TrafficTwin benchmark: {scenario['name']}",
        "",
        f"**{report['evidence']}.** {report['limitations']}",
        "",
        f"- Scenario: {scenario['description']}",
        f"- Seeds: {', '.join(str(seed) for seed in report['seeds'])}"
        f" ({len(report['seeds'])} matched runs for each policy set)",
        f"- Baseline: `{report['baseline']}`",
        "",
        "| Policy set | Vehicle / placement / scaling | On time | Dropped | Mean ms | P95 ms "
        "| Unit-seconds |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["policy_sets"]:
        mean = row["mean"]
        lines.append(
            f"| `{row['name']}` | {row['vehicle']} / {row['placement']} / {row['scaling']} "
            f"| {_number(mean['on_time_rate'])} | {_number(mean['drop_rate'])} "
            f"| {_number(mean['mean_latency_ms'], 1)} | {_number(mean['p95_latency_ms'], 1)} "
            f"| {_number(mean['unit_seconds'], 0)} |"
        )
    level = round(report["method"]["confidence"] * 100)
    lines += [
        "",
        f"## On-time rate against `{report['baseline']}`",
        "",
        f"| Policy set | Mean difference | {level}% interval | p-value |",
        "| --- | ---: | --- | ---: |",
    ]
    for row in report["policy_sets"]:
        paired = (row["versus_baseline"] or {}).get("on_time_rate")
        if paired is None:
            continue
        interval = paired.get("interval")
        shown = f"{interval[0]:+.3f} to {interval[1]:+.3f}" if interval else paired["reason"]
        difference = paired.get("mean_difference")
        lines.append(
            f"| `{row['name']}` | {'n/a' if difference is None else f'{difference:+.3f}'} "
            f"| {shown} | {_number(paired.get('p_value'))} |"
        )
    lines += [
        "",
        "Differences are the policy set minus the baseline on the same seeds. The intervals "
        "are not adjusted for the number of policy sets. Seeds vary the workload and the draws "
        "of random policies, not the street layout or the vehicle paths.",
        "",
    ]
    return "\n".join(lines)
