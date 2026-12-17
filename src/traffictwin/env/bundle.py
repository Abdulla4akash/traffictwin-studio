"""Write one run as a TrafficTwin run bundle, so that Studio can open it.

This module is the bridge from the open core to the rest of TrafficTwin. The core
itself does not import it.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import yaml

from traffictwin.config.seed_io import write_seed
from traffictwin.domain.scenario import ScenarioSeed
from traffictwin.domain.spatial import DEFAULT_TASK_RSU_TARGET_CONTRACT
from traffictwin.env.bench import NAME_PATTERN
from traffictwin.env.model import EVIDENCE_LABEL, LIMITATIONS, MICROSECONDS, MODEL_VERSION
from traffictwin.env.simulator import RunResult
from traffictwin.ingestion.hashes import sha256_file
from traffictwin.synthetic.bundles import (
    DETERMINISTIC_CREATED_AT,
    FIELD_ORDER,
    REQUIRED_COLUMNS,
    UNITS,
)

_KNOWN_CLASSES = {"T1", "T2", "T3"}


def _seconds(time_us: int) -> str:
    return f"{time_us / MICROSECONDS:.6f}"


def _task_rows(result: RunResult) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for outcome in result.outcomes:
        task = outcome.task
        latency = outcome.latency_us
        rows.append(
            {
                "task_id": task.task_id,
                "vehicle_id": task.vehicle_id,
                "task_class": task.task_class if task.task_class in _KNOWN_CLASSES else "unknown",
                "arrival_time": _seconds(task.arrival_us),
                "deadline_ms": f"{task.deadline_us / 1000:.3f}",
                "decision": outcome.decision,
                "completed": outcome.completed,
                "completion_time": ""
                if outcome.completion_us is None
                else _seconds(outcome.completion_us),
                "latency_ms": "" if latency is None else f"{latency / 1000:.3f}",
                "target_id": outcome.target or "",
                "workload_cycles": task.cycles,
                "data_size_bytes": task.size_bytes,
                "drop_reason": outcome.drop_reason or "",
            }
        )
    return rows


def _infra_rows(result: RunResult) -> list[dict[str, Any]]:
    return [
        {
            "timestamp": _seconds(sample.time_us),
            "rsu_id": sample.rsu_id,
            "queue_length": sample.queued,
            "utilisation": f"{min(1.0, sample.busy / sample.units):.6f}",
            "arrivals": sample.arrivals,
            "active_tasks": sample.busy,
            "drops": sample.drops,
            "capacity": sample.units,
        }
        for sample in result.infra
    ]


def _seed(result: RunResult, seed_id: str, algorithm: str) -> ScenarioSeed:
    scenario = result.scenario
    return ScenarioSeed.model_validate(
        {
            "schema_version": "1.0",
            "id": seed_id,
            "name": scenario.name,
            "description": f"{scenario.description} Simulated by the TrafficTwin open core; "
            "not real data.",
            "workload": {"birth_rate_multiplier": 1.0, "class_mix": {}, "ordering": "mixed"},
            "fleet": {"count": len(scenario.mobility.vehicles), "tier_mix": "mixed"},
            "infrastructure": {
                "rsu_count": len(scenario.rsus),
                "rsu_capacity_mode": "standard",
                "failed_rsus": [],
            },
            "allowed_decisions": ["local", "v2i"],
            "policy": {"algorithm": algorithm, "checkpoint": None},
            "evaluation": {"random_seed": result.seed},
            "provenance": {
                "created_by": "TrafficTwin open simulation core",
                "source": scenario.mobility.source,
            },
        }
    )


def write_run_bundle(result: RunResult, output_dir: str | Path, *, label: str) -> Path:
    """Write ``result`` to a new directory as a validated-format run bundle."""

    if not NAME_PATTERN.fullmatch(label):
        raise ValueError(f"cannot use {label!r} as a bundle label")
    destination = Path(output_dir).expanduser()
    if destination.exists():
        raise FileExistsError(f"bundle destination already exists: {destination}")
    scenario = result.scenario
    policies = result.policies
    algorithm = f"{policies['vehicle']}/{policies['placement']}/{policies['scaling']}"
    identity = f"{scenario.name}-{scenario.fingerprint()[:8]}"
    stem = f"{identity}-{label}-{result.seed}"
    seed_id = f"seed-{identity}"
    destination.mkdir(parents=True)
    write_seed(_seed(result, seed_id, algorithm), destination / "seed.yaml")
    files: dict[str, dict[str, Any]] = {}
    for kind, rows in (("tasks", _task_rows(result)), ("infra_state", _infra_rows(result))):
        path = destination / f"{kind}.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELD_ORDER[kind], restval="")
            writer.writeheader()
            writer.writerows(rows)
        files[kind] = {
            "path": path.name,
            "schema_version": "1.0",
            "required_columns": REQUIRED_COLUMNS[kind],
            "column_map": {},
            "units": {column: unit for column, unit in UNITS[kind].items() if column != "energy_j"},
            "checksum_sha256": sha256_file(path),
            "required": False,
        }
    manifest = {
        "schema_version": "1.0",
        "bundle": {
            "bundle_id": f"bundle-{stem}",
            "created_at": DETERMINISTIC_CREATED_AT,
            "source": "synthetic_traffictwin_env",
        },
        "run": {
            "run_id": f"run-{stem}",
            "experiment_id": f"bench-{identity}",
            "seed_id": seed_id,
            "algorithm": algorithm,
            "checkpoint": None,
            "random_seed": result.seed,
            "execution_mode": "synthetic",
            "started_at": None,
            "completed_at": None,
        },
        "environment": {"name": "traffictwin.env", "version": MODEL_VERSION, "commit": None},
        "files": files,
        "task_rsu_target_contract": DEFAULT_TASK_RSU_TARGET_CONTRACT.model_dump(mode="json"),
        "provenance": {
            "producer": "TrafficTwin open simulation core",
            "notes": f"{EVIDENCE_LABEL}. {LIMITATIONS} Scenario fingerprint="
            f"{scenario.fingerprint()}; policy set={label}.",
        },
    }
    (destination / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=False), encoding="utf-8"
    )
    return destination
