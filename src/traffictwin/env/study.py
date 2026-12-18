"""Run the same bounded placement comparison across independent traffic traces."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Sequence
from itertools import product
from statistics import fmean
from typing import Any

from traffictwin.env.bench import PolicySet, run_policy_set
from traffictwin.env.holdout import TrainingManifest, check_holdout
from traffictwin.env.model import EVIDENCE_LABEL, Link, MobilityTrace, Scenario, TaskClass
from traffictwin.env.scenarios import DEFAULT_TASK_CLASSES, scenario_from_mobility
from traffictwin.env.simulator import PlacementRequest, TaskOutcome, generate_tasks
from traffictwin.env.study_analysis import analyse
from traffictwin.env.study_plan import (
    FrozenStudy,
    PlacementTable,
    StudyPlan,
    _lock,
    canonical,
    digest,
    freeze_study,
    materialise,
    read_record,
    study_windows,
)
from traffictwin.env.study_report import study_markdown

__all__ = ["FrozenStudy", "StudyPlan", "freeze_study", "run_study", "study_markdown"]


def _counts(outcomes: Sequence[TaskOutcome]) -> dict[str, Any]:
    offered = len(outcomes)
    on_time = sum(item.on_time for item in outcomes)
    return {
        "offered": offered,
        "on_time": on_time,
        "on_time_rate": on_time / offered if offered else None,
        "dropped": sum(item.drop_reason is not None for item in outcomes),
    }


def _task_digest(outcomes: Sequence[TaskOutcome]) -> str:
    """Bind immutable arrivals and task inputs, excluding policy-dependent outcomes."""
    h = hashlib.sha256()
    for item in outcomes:
        task = item.task
        h.update(
            canonical(
                (
                    task.index,
                    task.task_id,
                    task.vehicle_id,
                    task.task_class,
                    task.arrival_us,
                    task.deadline_us,
                    task.cycles,
                    task.size_bytes,
                    task.ingress,
                )
            )
        )
        h.update(b"\n")
    return h.hexdigest()


def _measure(
    outcomes: Sequence[TaskOutcome], scenario: Scenario, plan: StudyPlan
) -> dict[str, Any]:
    workload = scenario.workload
    assert workload is not None
    classes = {
        group.name: _counts([o for o in outcomes if o.task.task_class == group.name])
        for group in workload.classes
    }
    if sum(group["offered"] for group in classes.values()) != len(outcomes):
        raise ValueError("task classes do not cover the entire workload")
    class_rates = [c["on_time_rate"] for c in classes.values()]
    ages = [o.observation_age_us for o in outcomes if o.observation_age_us is not None]
    drops = Counter(o.drop_reason for o in outcomes if o.drop_reason)
    window = recovery = None
    if plan.outages:
        # Use the same arrival cohorts in the no-outage comparator. Actual rejections
        # are counted separately since upload and forwarding can cross a boundary.
        last = max(o.end_us for o in plan.outages)
        window = _counts(
            [
                o
                for o in outcomes
                if any(w.start_us <= o.task.arrival_us < w.end_us for w in plan.outages)
            ]
        )
        recovery = _counts([o for o in outcomes if o.task.arrival_us >= last])
    return {
        **_counts(outcomes),
        "classes": classes,
        "macro_on_time_rate": None if None in class_rates else fmean(class_rates),
        "window": window,
        "recovery": recovery,
        "drop_reasons": dict(sorted(drops.items())),
        "outage_drops": drops["rsu_unavailable"],
        "observations": len(ages),
        "mean_age_us": fmean(ages) if ages else None,
        "max_age_us": max(ages, default=None),
        "tasks_sha256": _task_digest(outcomes),
    }


def _cell(
    plan: StudyPlan,
    mobility: MobilityTrace,
    variant: str,
    age: int,
    outage: bool,
    classes: tuple[TaskClass, ...] = DEFAULT_TASK_CLASSES,
) -> Scenario:
    scenario = scenario_from_mobility(
        "study",
        mobility,
        plan.rsus(),
        duration_s=plan.duration_s,
        arrival_rate_per_vehicle_s=plan.rate,
        classes=classes,
    )
    # All variants use the same arrivals and fixed compute capacity.
    link = Link(
        model="fixed" if variant.startswith("fixed-") else "log_distance",
        shared_wait_limit_us=100_000 if variant.endswith("shared") else None,
    )
    return scenario.model_copy(
        update={
            "state_age_ms": age,
            "link": link,
            "outages": plan.outages if outage else (),
        }
    )


def collect_study_runs(
    plan: StudyPlan,
    mobility: Sequence[MobilityTrace],
    artifact: bytes | None,
    *,
    classes: tuple[TaskClass, ...] = DEFAULT_TASK_CLASSES,
    on_run: Callable[[dict[str, Any], Sequence[TaskOutcome], MobilityTrace], None] | None = None,
) -> list[dict[str, Any]]:
    """Run a checked design, optionally aggregating each task cohort before releasing it."""
    table = read_record(PlacementTable, artifact) if artifact is not None else None

    def learned(request: PlacementRequest) -> str:
        assert table is not None
        return table.actions[request.ingress]

    policies = [
        PolicySet(name, placement=learned if name == "learned" else name) for name in plan.policies
    ]
    rows: list[dict[str, Any]] = []
    outage_states = (False, True) if plan.outages else (False,)
    for index, trace in enumerate(mobility):
        # The legacy single-run summariser rejects an empty workload. Preserve
        # the planned cell here with an explicit zero denominator and no rate.
        template = _cell(plan, trace, plan.variants[0], 0, False, classes)
        empty = {seed for seed in plan.seeds(index) if not generate_tasks(template, seed)}
        expected: dict[int, str] = {}
        for variant, outage, age in product(plan.variants, outage_states, plan.ages_ms):
            scenario = _cell(plan, trace, variant, age, outage, classes)
            fingerprint = scenario.fingerprint()
            for seed in plan.seeds(index):
                for policy in policies:
                    outcomes = (
                        () if seed in empty else run_policy_set(scenario, policy, seed).outcomes
                    )
                    row = _measure(outcomes, scenario, plan)
                    row["status"] = "complete" if outcomes else "no_offers"
                    identity = row["tasks_sha256"]
                    if expected.setdefault(seed, identity) != identity:
                        raise ValueError("unmatched task inputs in paired study")
                    rows.append(
                        {
                            "trace": index + 1,
                            "seed": seed,
                            "variant": variant,
                            "outage": outage,
                            "age_ms": age,
                            "policy": policy.name,
                            "scenario_sha256": fingerprint,
                            **row,
                        }
                    )
                    if on_run is not None:
                        on_run(rows[-1], outcomes, trace)
    return rows


def _holdout(
    frozen: FrozenStudy,
    mobility: Sequence[MobilityTrace],
    rows: Sequence[dict[str, Any]],
    manifest: TrainingManifest | None,
) -> dict[str, Any] | None:
    if frozen.policy_sha256 is None:
        return None
    if manifest is None:
        return {"status": "unverified", "reason": "No training history was supplied."}
    plan = frozen.plan
    matched = [
        r
        for r in rows
        if r["variant"] == plan.variants[0]
        and not r["outage"]
        and r["policy"] == "learned"
        and r["age_ms"] == 0
    ]
    rates = (
        None
        if any(r["on_time_rate"] is None for r in matched)
        else [
            fmean(r["on_time_rate"] for r in matched if r["trace"] == i)
            for i in range(1, len(mobility) + 1)
        ]
    )
    windows = study_windows(plan, mobility)
    seeds = [row["seed"] for row in matched]
    record = check_holdout(
        manifest,
        policy_name="learned",
        artifact_sha256=frozen.policy_sha256,
        traces=windows,
        workload_seeds=seeds,
        on_time_rates=rates,
    )
    if windows is not mobility:
        # The lock checks the full files and the execution windows. Keep any
        # partial matches outside the window visible alongside the run results.
        full = check_holdout(
            manifest,
            policy_name="learned",
            artifact_sha256=frozen.policy_sha256,
            traces=mobility,
            workload_seeds=seeds,
        )
        record["full_recordings"] = {key: full[key] for key in ("status", "notes", "unchecked")}
        record["notes"].extend(
            {**note, "scope": "full recording"}
            for note in full["notes"]
            if note not in record["notes"]
        )
        record["unchecked"].extend(
            f"Full recording. {item}"
            for item in full["unchecked"]
            if item not in record["unchecked"]
        )
    if rates is None:
        record["generalisation_gap"] = {
            "status": "unavailable",
            "reason": "At least one workload had no offered tasks.",
        }
    return {
        **record,
        "scope": "Declared training history against trace means at age zero, "
        "first variant, no blackout. Training history is self-reported.",
    }


def run_study(
    frozen: FrozenStudy,
    *,
    traces: Sequence[MobilityTrace] = (),
    artifact: bytes | None = None,
    manifest: TrainingManifest | None = None,
) -> dict[str, Any]:
    """Check a protocol before any policy executes. No dynamic imports or path lookups."""
    # Recheck nested objects even if a caller used pydantic.model_copy(update=...).
    frozen = read_record(FrozenStudy, canonical(frozen.model_dump(mode="json")))
    plan = frozen.plan
    mobility = materialise(plan, traces)
    expected = _lock(plan, mobility, artifact, manifest, frozen.parent_sha256, frozen.amendment)
    if frozen != expected:
        raise ValueError("inputs differ from frozen protocol. Supply the original inputs or amend")
    rows = collect_study_runs(plan, mobility, artifact)
    if len(rows) != frozen.run_count:
        raise ValueError("study missing a scheduled run")
    report = {
        "format": "traffictwin.study.v1",
        "protocol": frozen.model_dump(mode="json"),
        "evidence": EVIDENCE_LABEL,
        "baseline": plan.policies[0],
        "protocol_status": (
            "Amended protocol. Treat as a post-evidence deviation unless independent records "
            "establish a prior amendment."
            if frozen.parent_sha256
            else "Original protocol. A fingerprint alone cannot establish when it was chosen."
        ),
        "method": {
            "unit": "Independent traffic trace, workloads nested within a trace",
            "weighting": "Equal trace weights and equal workload weights within each trace",
            "denominator": "All offered tasks, including drops and unfinished tasks",
            "class_mean": "Unweighted mean of all task classes. Empty classes remain unavailable.",
            "interval": "95% paired percentile bootstrap over trace means, pointwise",
            "multiplicity": "Holm across primary effects and changes from fresh information "
            "on the first variant without outages. Other tests are exploratory.",
            "test": "Two-sided paired sign flip across trace means, exact through 16 traces",
            "equivalence": (
                f"Pointwise paired t TOST at a margin of {100 * plan.margin:g} percentage "
                "points. The 90% interval must lie strictly inside both bounds. Assumes "
                "approximately normal trace means. Outside the Holm family."
                if plan.margin is not None
                else "No equivalence margin specified."
            ),
            "outage": "Admission blackout only. Existing work drains. Window metrics use "
            "task arrivals in the union of intervals and after the final interval.",
            "policies": "Always offload if covered, fixed compute capacity, vary placement only",
            "links": "Default distance-based rate or fixed 20 Mbps. Shared links allow "
            "100 ms of waiting at each ingress.",
        },
        "limitations": "Exploratory simulation. Traffic is fixed within each trace. "
        "Independence of recordings is a design assumption. Results do not "
        "establish performance in a city or a real network.",
        "runs": rows,
        "holdout": _holdout(frozen, mobility, rows, manifest),
        **analyse(plan, rows),
    }
    return {**report, "report_sha256": digest(report)}
