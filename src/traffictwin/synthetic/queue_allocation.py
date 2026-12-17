"""Genuine per-RSU budget planning on the shared synthetic queue workload.

The fixed plan menu tries one unit, all units equally, or a local option.
This module adds the missing choice: assign 0, 1 or 2 extra processing
blocks independently to each active RSU, for example 2/1/0 versus 1/1/1 on
three units. Every alternative replays the exact same offers, arrival gaps,
per-task work draws and from-task warmup as the reference; only the
per-RSU service speed changes. Costs use the same illustrative credits.
No workspace or network I/O.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from traffictwin.synthetic.queue_lab import (
    CASES,
    LIMITATIONS,
    MODEL,
    Comparison,
    Execution,
    Offer,
    Plan,
    QueueSettings,
    _match,
    run_queue,
)

MAX_BLOCKS = 2
MAX_RSUS = 12
KIND = "custom_per_rsu_allocation"


def targets_of(workload: tuple[Offer, ...]) -> list[str]:
    """Active RSU targets in stable sorted order."""
    return sorted({o.target for o in workload})


def validate_allocation(
    raw: Mapping[str, object], targets: list[str] | tuple[str, ...]
) -> dict[str, int]:
    """Return a dense per-RSU block map. Missing RSUs default to zero."""
    if not isinstance(raw, Mapping):
        raise ValueError("Enter a mapping of RSUs to extra blocks.")
    known = list(targets)
    if not 1 <= len(known) <= MAX_RSUS:
        raise ValueError(f"Expect 1 to {MAX_RSUS} active RSUs, got {len(known)}.")
    if len(set(known)) != len(known):
        raise ValueError("RSU targets must be unique.")
    cleaned: dict[str, int] = {}
    for target in known:
        value = raw.get(target, 0)
        if type(value) is not int or not 0 <= value <= MAX_BLOCKS:
            raise ValueError(f"RSU {target!r} needs 0 to {MAX_BLOCKS} blocks.")
        cleaned[target] = value
    unknown = [key for key in raw if key not in cleaned]
    if unknown:
        raise ValueError(f"Unknown RSU {unknown[0]!r} is not in this workload.")
    return cleaned


def allocation_cost(allocation: Mapping[str, int], cfg: QueueSettings) -> int:
    """One block costs the configured per-RSU price at every assigned RSU."""
    return sum(allocation.values()) * cfg.block_cost


def allocation_title(allocation: Mapping[str, int]) -> str:
    """Compact receipt label, for example ``Custom 2/1/0``."""
    ordered = [str(allocation[k]) for k in sorted(allocation)]
    if not ordered or all(v == "0" for v in ordered):
        return "Custom (no upgrades)"
    return f"Custom {'/'.join(ordered)}"


def run_allocation(
    workload: tuple[Offer, ...],
    start: int,
    cfg: QueueSettings,
    allocation: Mapping[str, int],
    case: int,
) -> tuple[Execution, ...]:
    """Replay the shared workload with per-RSU speeds, keeping warmup."""
    if type(case) is not int or case not in CASES:
        raise ValueError("Unknown workload case")
    if not 0 <= start <= len(workload):
        raise ValueError("Unknown warmup start")
    return run_queue(workload, start, cfg, Plan(), case, boosts=dict(allocation))


@dataclass(frozen=True)
class PerRsu:
    target: str
    offers: int
    on_time: tuple[int, ...]
    rejected: int
    mean_wait_us: float | None


@dataclass(frozen=True)
class AllocationScore:
    allocation: tuple[tuple[str, int], ...]
    cost: int
    offers: int
    successes: tuple[int, ...]
    on_budget: bool
    reaches_target: bool
    gained: tuple[str, ...]
    lost: tuple[str, ...]
    rejected: int
    per_rsu: tuple[PerRsu, ...]


def score_allocation(
    workload: tuple[Offer, ...],
    start: int,
    cfg: QueueSettings,
    allocation: Mapping[str, int],
    *,
    budget: int | None = None,
    case: int = 0,
) -> AllocationScore:
    """Score one allocation across the five identical workload cases."""
    cleaned = validate_allocation(allocation, targets_of(workload))
    limit = cfg.budget if budget is None else budget
    if type(limit) is not int or limit < 0:
        raise ValueError("Budget must be a whole number of credits.")
    if type(case) is not int or case not in CASES:
        raise ValueError("Unknown workload case")
    if not 0 <= start < len(workload):
        raise ValueError("Choose at least one offer to score.")
    scored = len(workload) - start
    schedules = tuple(run_allocation(workload, start, cfg, cleaned, case) for case in CASES)
    successes = tuple(sum(e.on_time for e in s[start:]) for s in schedules)
    reference = run_queue(workload, start, cfg, Plan(), case)
    selected = schedules[case]
    paired = _match(reference, selected, start)
    units: list[PerRsu] = []
    for target in sorted(cleaned):
        indices = [i for i in range(start, len(workload)) if workload[i].target == target]
        waits = [
            entry.started_us - entry.uploaded_us
            for i in indices
            if (entry := selected[i]).started_us is not None and entry.uploaded_us is not None
        ]
        units.append(
            PerRsu(
                target,
                len(indices),
                tuple(sum(s[i].on_time for i in indices) for s in schedules),
                sum(selected[i].admitted is False for i in indices),
                sum(waits) / len(waits) if waits else None,
            )
        )
    cost = allocation_cost(cleaned, cfg)
    return AllocationScore(
        tuple(sorted(cleaned.items())),
        cost,
        scored,
        successes,
        cost <= limit,
        min(successes) * 100 >= cfg.target_percent * scored,
        tuple(workload[i].task for i in paired.gained),
        tuple(workload[i].task for i in paired.lost),
        paired.rejected,
        tuple(units),
    )


def export_allocation(
    report: Comparison,
    allocation: Mapping[str, int],
    case: int,
    *,
    budget: int | None = None,
) -> str:
    """Portable receipt for the chosen allocation on the report workload."""
    if type(case) is not int or case not in CASES:
        raise ValueError("Unknown workload case")
    cleaned = validate_allocation(allocation, targets_of(report.workload))
    limit = report.settings.budget if budget is None else budget
    if type(limit) is not int or limit < 0:
        raise ValueError("Budget must be a whole number of credits.")
    score = score_allocation(
        report.workload, report.start, report.settings, cleaned, budget=limit, case=case
    )
    trial = run_allocation(report.workload, report.start, report.settings, cleaned, case)
    reference = run_queue(report.workload, report.start, report.settings, Plan(), case)
    scored = range(report.start, len(reference))
    data = {
        "model": MODEL,
        "kind": KIND,
        "scope": LIMITATIONS,
        "assumptions": "Same offers, arrivals, work draws and warmup as the reference. "
        "Only per-RSU service speed changes. Costs use illustrative credits.",
        "source_fingerprint": report.fingerprint,
        "source_run": report.run_id if report.burst is None else None,
        "settings": report.settings.model_dump(),
        "workload": [asdict(offer) for offer in report.workload],
        "excluded_non_v2i": report.excluded,
        "score_from_task": report.workload[report.start].task,
        "cases": list(CASES),
        "allocation": dict(sorted(cleaned.items())),
        "allocation_title": allocation_title(cleaned),
        "cost_credits": score.cost,
        "budget_credits": limit,
        "on_budget": score.cost <= limit,
        "successes_per_case": list(score.successes),
        "reaches_target": score.reaches_target,
        "per_rsu": [asdict(unit) for unit in score.per_rsu],
        "selected_case": case,
        "reference_schedule": [asdict(event) for event in reference],
        "selected_schedule": [asdict(event) for event in trial],
        "reference_on_time": sum(e.on_time for i, e in enumerate(reference) if i in scored),
        "selected_on_time": sum(e.on_time for i, e in enumerate(trial) if i in scored),
        "gained": list(score.gained),
        "lost": list(score.lost),
        "rejected": sum(trial[i].admitted is False for i in scored),
    }
    return json.dumps(data, sort_keys=True, indent=2, allow_nan=False)


def verify_allocation(report: Comparison, document: bytes) -> tuple[dict[str, int], int]:
    """Rebuild the receipt from the report source. A match verifies it."""
    try:
        data = json.loads(document.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Choose the original custom allocation JSON.") from exc
    if not isinstance(data, dict) or data.get("model") != MODEL or data.get("kind") != KIND:
        raise ValueError("This file is not a custom RSU allocation.")
    if data.get("source_fingerprint") != report.fingerprint:
        raise ValueError("The input fingerprint differs. Reopen the same run.")
    try:
        settings = QueueSettings.model_validate(data["settings"])
        allocation = validate_allocation(data["allocation"], targets_of(report.workload))
        case = data["selected_case"]
        if type(case) is not int or case not in CASES:
            raise ValueError
        if settings != report.settings:
            raise ValueError
        if [o["task"] for o in data["workload"]] != [o.task for o in report.workload]:
            raise ValueError
        if type(data.get("budget_credits")) is not int:
            raise ValueError
        rebuilt = export_allocation(report, allocation, case, budget=data["budget_credits"]).encode(
            "utf-8"
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("The saved allocation cannot be replayed on this input.") from exc
    if rebuilt != document:
        raise ValueError("The regenerated allocation differs from the file.")
    return allocation, case
