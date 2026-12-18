"""Apply paired placement policies to local mobility and summarise without sharing journeys."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from traffictwin.env.model import EVIDENCE_LABEL, MobilityTrace
from traffictwin.env.simulator import TaskOutcome
from traffictwin.env.study import collect_study_runs
from traffictwin.env.study_plan import digest
from traffictwin.urban.detectors import detector_fit
from traffictwin.urban.inference import CELL_KEYS, RUN_KEYS, blocked_effects
from traffictwin.urban.mobility import decode_trace
from traffictwin.urban.protocol import MAX_CELLS, Prepared, freeze_urban, prepare_run
from traffictwin.urban.spatial import count_cells

__all__ = ["check_mobility", "freeze_urban", "run_urban"]

KEYS = ("trace", "seed", "policy", "age_ms", "variant", "outage")
SUMMARY = (
    *KEYS,
    "offered",
    "on_time",
    "dropped",
    "on_time_rate",
    "status",
    "tasks_sha256",
    "scenario_sha256",
)
LIMITATIONS = (
    "Exploratory placement simulation on fixed mobility. The input fleet need not represent "
    "general traffic. Compute demand, communication and outcomes are simulated. "
    "Result sensitivity to the chosen boundaries, time bins and assumptions is unmeasured. "
    "Blocks are independent by design assumption. Empty cells have no rate. "
    "A task without ingress may run locally. A digest alone cannot date registration."
)


def check_mobility(
    trace: bytes, observations: bytes, *, duration_s: int, gate_width_m: float
) -> dict[str, Any]:
    """Pair detector bins against a private input trace without executing any policies."""
    item = decode_trace(trace)
    manifest = item.manifest
    return detector_fit(
        item.trace,
        observations,
        wall_clock_start_utc=manifest.wall_clock_start_utc,
        duration_s=duration_s,
        epsg=manifest.epsg,
        penetration=manifest.penetration,
        gate_width_m=gate_width_m,
        source_class=manifest.source_class,
    )


def run_urban(protocol: bytes, traces: Sequence[bytes]) -> dict[str, Any]:
    """Execute a verified lock. Raw positions and vehicle identifiers stay out of this report."""
    return execute_prepared(prepare_run(protocol, traces))


def execute_prepared(
    study: Prepared,
    *,
    observe: Callable[[dict[str, Any], Sequence[TaskOutcome]], None] | None = None,
) -> dict[str, Any]:
    """Compute the v1 report and optionally observe the same outcomes for a site ledger."""
    settings = study.design.settings
    cells: list[dict[str, Any]] = []
    classes: list[dict[str, Any]] = []
    local = ZoneInfo(settings.time_zone)
    starts = [datetime.fromisoformat(item.manifest.wall_clock_start_utc) for item in study.items]

    def aggregate(
        row: dict[str, Any], outcomes: Sequence[TaskOutcome], trace: MobilityTrace
    ) -> None:
        key = {field: row[field] for field in KEYS}
        if observe is not None:
            observe(key, outcomes)
        for name, counts in row["classes"].items():
            classes.append({**key, "task_class": name, **counts})
        group = count_cells(outcomes, trace, study.zones, settings.bin_s, settings.duration_s)
        if len(cells) + len(group) > MAX_CELLS:
            raise ValueError("More than 150,000 site and zone cells. Use fewer runs or wider bins")
        for cell in group:
            instant = starts[row["trace"] - 1] + timedelta(microseconds=cell["bin_start_us"])
            cells.append(
                {
                    **key,
                    **cell,
                    "bin_start_utc": instant.isoformat().replace("+00:00", "Z"),
                    "bin_start_local": instant.astimezone(local).isoformat(),
                    "bin_s": settings.bin_s,
                }
            )

    rows = collect_study_runs(
        study.plan,
        tuple(item.trace for item in study.items),
        None,
        classes=study.design.classes,
        on_run=aggregate,
    )
    if len(rows) != study.protocol["run_count"]:
        raise ValueError("Incomplete policy grid")
    analysis = blocked_effects(
        [{field: row[field] for field in RUN_KEYS} for row in rows],
        [{field: row[field] for field in CELL_KEYS} for row in cells],
        contexts=settings.contexts,
        weights=settings.weights,
        baseline=settings.policies[0],
        repetitions=settings.repetitions,
        seed=settings.resampling_seed,
    )
    result = {
        "format": "traffictwin.urban.report.v1",
        "protocol": study.protocol,
        "evidence": EVIDENCE_LABEL,
        "mobility_source_class": study.protocol["mobility_source_class"],
        "baseline": settings.policies[0],
        "limitations": LIMITATIONS,
        "runs": [{field: row[field] for field in SUMMARY} for row in rows],
        "cells": cells,
        "class_counts": classes,
        "zones_geojson": study.zones.geojson,
        "qa": [item.qa for item in study.items],
        **analysis,
    }
    return {**result, "report_sha256": digest(result)}
