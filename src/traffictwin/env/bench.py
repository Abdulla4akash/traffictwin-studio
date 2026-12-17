"""Compare policies on identical workloads with matched seeds.

Every policy set sees exactly the same vehicles and tasks for a given seed, so
the comparison is paired. The interval is a paired percentile bootstrap of the
mean difference and the test is a two-sided paired sign-flip test, the same
methods the Studio matched-seed study uses.
"""

from __future__ import annotations

import importlib
import inspect
import itertools
import math
import random
import re
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from traffictwin.env.analysis import MINIMUM_PAIRS, AnalysisOptions, _result_card
from traffictwin.env.model import EVIDENCE_LABEL, MODEL_VERSION, Outage, Scenario
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES
from traffictwin.env.simulator import RunResult, TaskOutcome, percentile, simulate

NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
EXACT_SIGN_FLIP_MAX_PAIRS = 16
HIGHER_IS_BETTER = {"on_time_rate": True}
LOWER_IS_BETTER = ("drop_rate", "mean_latency_ms", "p95_latency_ms", "unit_seconds")
METRICS = ("on_time_rate", *LOWER_IS_BETTER)


PolicySpec = str | Callable[..., Any]

OUTAGE_SEMANTICS: dict[str, str] = {
    "kind": "scheduled admission blackout, not a permanent RSU failure",
    "interval": "half-open [start_us, end_us) in simulation microseconds",
    "admission": "a task that reaches its execution unit inside that unit's window is rejected "
    "once with drop_reason rsu_unavailable and is not redirected",
    "drain": "queued and running work continues; compute units stay active and counted",
    "continues": "coverage, upload, placement and forwarding",
}
OUTAGE_DENOMINATORS: dict[str, str] = {
    "outage_window": "offered tasks created inside the union of all outage windows at any unit, "
    "by creation time, not by the time a task reaches a unit",
    "recovery": "offered tasks created at or after recovery_start_us, when the last window ends",
    "on_time": "tasks among those offered that completed within their deadline",
    "on_time_rate": "on_time / offered; null when offered is 0",
}


def outage_union(outages: Sequence[Outage]) -> list[tuple[int, int]]:
    """Merge the windows of every unit into sorted, disjoint half-open intervals."""

    merged: list[tuple[int, int]] = []
    for start, end in sorted((item.start_us, item.end_us) for item in outages):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _share(outcomes: Sequence[TaskOutcome]) -> dict[str, int | float | None]:
    on_time = sum(item.on_time for item in outcomes)
    offered = len(outcomes)
    return {
        "offered": offered,
        "on_time": on_time,
        "on_time_rate": on_time / offered if offered else None,
    }


def outage_counts(result: RunResult, union: Sequence[tuple[int, int]]) -> dict[str, Any]:
    """Count rsu_unavailable drops and the outage-window and recovery denominators of one run.

    ``union`` must come from :func:`outage_union` and be non-empty. Each task is
    located with a binary search, so the work is O(tasks x log windows).
    """

    starts = [start for start, _ in union]
    recovery_us = union[-1][1]
    inside: list[TaskOutcome] = []
    after: list[TaskOutcome] = []
    for outcome in result.outcomes:
        created = outcome.task.arrival_us
        index = bisect_right(starts, created) - 1
        if index >= 0 and created < union[index][1]:
            inside.append(outcome)
        if created >= recovery_us:
            after.append(outcome)
    return {
        "seed": result.seed,
        "rsu_unavailable_drops": sum(o.drop_reason == "rsu_unavailable" for o in result.outcomes),
        "outage_window": _share(inside),
        "recovery": _share(after),
    }


def _label(spec: PolicySpec) -> str:
    if isinstance(spec, str):
        return spec
    name = getattr(spec, "name", None)
    if isinstance(name, str) and name:
        return name
    module = getattr(spec, "__module__", None) or type(spec).__module__
    qualified = getattr(spec, "__qualname__", type(spec).__qualname__)
    return f"{module}:{qualified}"


@dataclass(frozen=True)
class PolicySet:
    """One named combination of a vehicle policy, a placement and a scaling rule.

    Each slot takes a baseline name, ``module:Class`` for your own code, or the
    class itself, a zero-argument factory, or a stateless function matching
    decide(view), place(request) or units(time_us, state). A callable accepting
    zero arguments is always treated as a factory for backwards compatibility.
    """

    name: str
    vehicle: PolicySpec = "always-offload"
    placement: PolicySpec = "ingress"
    scaling: PolicySpec = "fixed"

    def __post_init__(self) -> None:
        if not NAME_PATTERN.fullmatch(self.name):
            raise ValueError(
                f"cannot read policy set name {self.name!r}; use letters, digits, '.', '_' and "
                "'-', starting with a letter or digit, and write name=vehicle/placement/scaling"
            )

    def labels(self) -> tuple[str, str, str]:
        """Return the three policy names as they appear in reports."""

        return _label(self.vehicle), _label(self.placement), _label(self.scaling)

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


def _build(kind: str, spec: PolicySpec, registry: Mapping[str, Callable[[], Any]]) -> Any:  # noqa: ANN401
    if isinstance(spec, str):
        if spec in registry:
            return registry[spec]()
        module_name, separator, attribute = spec.partition(":")
        if not separator:
            known = ", ".join(sorted(registry))
            raise ValueError(
                f"unknown {kind} {spec!r}. Use one of: {known}; or module:Class for your own code"
            )
        spec = getattr(importlib.import_module(module_name), attribute)
    if not callable(spec):
        raise ValueError(f"{kind} must be a callable or a policy name")
    if not inspect.isclass(spec):
        try:
            signature = inspect.signature(spec)
        except (TypeError, ValueError):
            pass  # Preserve opaque zero-argument factories.
        else:
            try:
                signature.bind()
            except TypeError:
                method = {"vehicle policy": "decide", "placement": "place", "scaling": "units"}[
                    kind
                ]
                try:
                    signature.bind(*([None] * (2 if method == "units" else 1)))
                except TypeError as exc:
                    raise ValueError(f"invalid {kind} callable signature: {exc}") from exc
                return SimpleNamespace(name=_label(spec), reset=_noop_reset, **{method: spec})
    instance = spec()
    if not isinstance(getattr(instance, "name", None), str):
        raise ValueError(f"your {kind} needs a string attribute called name")
    return instance


def _noop_reset(scenario: Scenario, seed: int) -> None:
    """Plain functions carry no per-run state."""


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
        math.fsum(differences[rng.randrange(count)] for _ in range(count)) / count
        for _ in range(repetitions)
    ]
    alpha = 1.0 - confidence
    return percentile(means, alpha / 2.0), percentile(means, 1.0 - alpha / 2.0)


def sign_flip_p_value(differences: Sequence[float], *, repetitions: int, seed: int) -> float:
    """Two-sided paired sign-flip test on the mean. Exact up to sixteen pairs."""

    count = len(differences)
    observed = abs(math.fsum(differences) / count)
    tolerance = max(1e-15, observed * 1e-12)
    if count <= EXACT_SIGN_FLIP_MAX_PAIRS:
        extreme = sum(
            abs(
                math.fsum(sign * value for sign, value in zip(signs, differences, strict=True))
                / count
            )
            >= observed - tolerance
            for signs in itertools.product((-1.0, 1.0), repeat=count)
        )
        return float(extreme / 2**count)
    rng = random.Random(seed + 1)  # noqa: S311 - scientific randomisation
    extreme = sum(
        abs(
            math.fsum((1.0 if rng.getrandbits(1) else -1.0) * value for value in differences)
            / count
        )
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
    rank_metric: str | None = None,
    equivalence_margin: float | None = None,
    power_effect: float | None = None,
    target_power: float = 0.8,
    on_run: Callable[[PolicySet, int, RunResult], None] | None = None,
    include_mobility_digest: bool = False,
) -> dict[str, Any]:
    """Run every policy set on every seed and compare each one with the first.

    ``on_run`` receives every finished run, for example to write it to disk.
    Set ``include_mobility_digest`` to match the parsed trace to the mobility
    fingerprint in a SUMO preparation record.
    Set rank_metric to attach a versioned result_card. Optional symmetric
    equivalence margin and minimum detectable effect use that metric's units.
    """
    policy_sets = tuple(policy_sets)
    seeds = tuple(seeds)
    names = [item.name for item in policy_sets]
    if not policy_sets or len(names) != len({name.lower() for name in names}):
        raise ValueError(
            "give at least one policy set, each with a different name (upper and lower case "
            "letters count as the same)"
        )
    if (
        not seeds
        or any(type(seed) is not int or seed < 0 for seed in seeds)
        or len(seeds) != len(set(seeds))
    ):
        raise ValueError("give at least one seed; seeds must be different and not negative")
    if (
        not isinstance(confidence, (int, float))
        or not 0.8 <= confidence <= 0.99
        or type(repetitions) is not int
        or not 1000 <= repetitions <= 100_000
    ):
        raise ValueError("confidence must be 0.80 to 0.99 and repetitions 1000 to 100000")
    if type(resampling_seed) is not int or not 0 <= resampling_seed <= 2**63 - 2:
        raise ValueError("resampling_seed must be an integer from 0 to 2**63 - 2")
    options = AnalysisOptions(rank_metric, equivalence_margin, power_effect, target_power)
    options.validate(METRICS, len(names), len(seeds))
    runs: dict[str, list[Mapping[str, float | None]]] = {}
    union = outage_union(scenario.outages)
    outage_rows: dict[str, list[dict[str, Any]]] = {}
    for item in policy_sets:
        runs[item.name] = []
        outage_rows[item.name] = []
        for seed in seeds:
            result = run_policy_set(scenario, item, seed)
            runs[item.name].append(dict(result.summary))
            if union:
                outage_rows[item.name].append(outage_counts(result, union))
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
                "per_seed": runs[item.name],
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
    report: dict[str, Any] = {
        "schema": "traffictwin.env.benchmark.v1",
        "model_version": MODEL_VERSION,
        "evidence": EVIDENCE_LABEL,
        "limitations": scenario.limitations,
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
    if union:
        # Only scenarios with outages gain these fields, so other reports keep their bytes.
        for row in rows:
            row["outage_per_seed"] = outage_rows[row["name"]]
        report["outages"] = {
            **OUTAGE_SEMANTICS,
            "windows": [item.model_dump(mode="json") for item in scenario.outages],
            "union_us": [list(span) for span in union],
            "recovery_start_us": union[-1][1],
            "denominators": OUTAGE_DENOMINATORS,
        }
    # The result card covers every field of the report except the card itself.
    if include_mobility_digest:
        report["scenario"]["mobility_sha256"] = scenario.mobility.fingerprint()
    if rank_metric is not None:
        report["result_card"] = _result_card(
            report, options, higher=rank_metric in HIGHER_IS_BETTER
        )
    return report


def _number(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None or math.isnan(value) else f"{value:.{digits}f}"


def _ratio(share: Mapping[str, Any]) -> tuple[str, str]:
    return f"{share['on_time']} / {share['offered']}", _number(share["on_time_rate"])


def _outage_markdown(report: Mapping[str, Any], outages: Mapping[str, Any]) -> list[str]:
    windows = ", ".join(
        f"`{item['rsu_id']}` [{item['start_us']}, {item['end_us']})" for item in outages["windows"]
    )
    union = ", ".join(f"[{start}, {end})" for start, end in outages["union_us"])
    denominators = outages["denominators"]
    lines = [
        "## Scheduled outages",
        "",
        f"Each window is a {outages['kind']}, {outages['interval']}. During a window "
        f"{outages['admission']}. {outages['drain'].capitalize()}. "
        f"{outages['continues'].capitalize()} continue.",
        "",
        f"- Windows: {windows}",
        f"- Union of all windows: {union}",
        f"- Recovery starts at {outages['recovery_start_us']} us",
        "",
        "| Policy set | Seed | rsu_unavailable drops | Outage window on time / offered | Rate "
        "| Recovery on time / offered | Rate |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["policy_sets"]:
        for counts in row["outage_per_seed"]:
            window, window_rate = _ratio(counts["outage_window"])
            recovery, recovery_rate = _ratio(counts["recovery"])
            lines.append(
                f"| `{row['name']}` | {counts['seed']} | {counts['rsu_unavailable_drops']} "
                f"| {window} | {window_rate} | {recovery} | {recovery_rate} |"
            )
    lines += [
        "",
        f"Outage window denominator: {denominators['outage_window']}. Recovery denominator: "
        f"{denominators['recovery']}. A rate is n/a when no task was offered.",
        "",
    ]
    return lines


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
    if outages := report.get("outages"):
        lines.extend(_outage_markdown(report, outages))
    if card := report.get("result_card"):
        lines.extend(
            [
                f"## Ranking by {card['metric']} ({card['direction']} is better)",
                "",
                f"Each matched seed has equal weight. Complete seeds: {card['complete_seeds']} "
                f"of {card['requested_seeds']}.",
                "",
            ]
        )
        if not card["ranking"]:
            lines.append("Ranking unavailable because observations are missing.")
        for item in card["ranking"]:
            lines.append(f"- Rank {item['rank']} · {item['name']} · {_number(item['mean'], 5)}")
        for name, details in card.get("versus_baseline", {}).items():
            if details["status"] != "available":
                lines.append(f"- {name} vs baseline · {details['status'].replace('_', ' ')}")
                continue
            if bounds := details.get("equivalence"):
                decision = "demonstrated" if bounds["demonstrated"] else "inconclusive"
                lines.append(
                    f"- {name} · equivalence {decision} at margin ±{card['equivalence_margin']}"
                )
            if plan := details.get("power"):
                size = plan["required_pairs"] or f"over {card['maximum_planned_pairs']}"
                lines.append(
                    f"- {name} · estimate {size} seed pairs for {card['target_power']:.1%} power"
                )
        for method in ("comparison_method", "equivalence_method", "power_method"):
            if method in card:
                lines.extend(["", card[method]])
        lines.append("")
    return "\n".join(lines)
