"""Write one run as a TrafficTwin run bundle, so that Studio can open it.

This module is the bridge from the open core to the rest of TrafficTwin. The core
itself does not import it.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, NonNegativeInt

from traffictwin.config.seed_io import write_seed
from traffictwin.domain.energy import DEFAULT_TASK_ENERGY_CONTRACT
from traffictwin.domain.scenario import ScenarioSeed
from traffictwin.domain.spatial import DEFAULT_TASK_RSU_TARGET_CONTRACT
from traffictwin.env.bench import NAME_PATTERN
from traffictwin.env.model import EVIDENCE_LABEL, MICROSECONDS, MODEL_VERSION, Outage
from traffictwin.env.simulator import RsuState, RunResult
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


def _joules(nanojoules: int) -> str:
    whole, fraction = divmod(nanojoules, 1_000_000_000)
    return f"{whole}.{fraction:09d}"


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
                "target_id": outcome.peer_id or outcome.target or "",
                "energy_j": "" if outcome.energy_nj is None else _joules(outcome.energy_nj),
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
            "allowed_decisions": ["local", "v2i", "v2v"] if scenario.peer else ["local", "v2i"],
            "policy": {"algorithm": algorithm, "checkpoint": None},
            "evaluation": {"random_seed": result.seed},
            "provenance": {
                "created_by": "TrafficTwin open simulation core",
                "source": scenario.mobility.source,
            },
        }
    )


DECISIONS_FILE = "decisions.jsonl"
DECISIONS_MARKER = " decisions.jsonl SHA256="
OUTAGE_NOTE = "Outage windows [start_us, end_us)="
_WINDOW = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]{0,63}):([0-9]{1,19})-([0-9]{1,19})")


def outage_note(outages: Sequence[Outage]) -> str:
    """Return the manifest note for scheduled outages, or ``""`` when there are none.

    The note sits before ``Scenario fingerprint=`` and never contains the decisions marker.
    """

    if not outages:
        return ""
    ordered = sorted(outages, key=lambda item: (item.rsu_id, item.start_us, item.end_us))
    windows = ",".join(f"{item.rsu_id}:{item.start_us}-{item.end_us}" for item in ordered)
    return f"{OUTAGE_NOTE}{windows}. "


def parse_outage_windows(text: str) -> tuple[Outage, ...]:
    """Read the windows written by :func:`outage_note`, accepting only its canonical form."""

    windows = []
    for part in text.split(","):
        match = _WINDOW.fullmatch(part)
        if match is None:
            raise ValueError("Invalid outage window note")
        rsu_id, start, end = match.groups()
        windows.append(Outage(rsu_id=rsu_id, start_us=int(start), end_us=int(end)))
    for earlier, later in zip(windows, windows[1:], strict=False):
        if earlier.rsu_id == later.rsu_id and later.start_us < earlier.end_us:
            raise ValueError("Overlapping outage windows")
    if outage_note(windows) != f"{OUTAGE_NOTE}{text}. ":
        raise ValueError("Outage windows are not in canonical form")
    return tuple(windows)


class TaskDecision(BaseModel):
    """Controller input and lifecycle facts, with times in simulation microseconds."""

    model_config = ConfigDict(extra="forbid", strict=True)
    task_id: str
    decision: str
    ingress: str | None
    target: str | None
    uploaded_us: NonNegativeInt | None
    placement_us: NonNegativeInt | None
    observation_age_us: NonNegativeInt | None
    state: tuple[RsuState, ...] | None
    admitted_us: NonNegativeInt | None
    started_us: NonNegativeInt | None
    finished_us: NonNegativeInt | None
    completion_us: NonNegativeInt | None
    drop_reason: str | None
    transmit_energy_nj: NonNegativeInt | None = None
    compute_energy_nj: NonNegativeInt | None = None
    upload_started_us: NonNegativeInt | None = None


def decision_header(
    run_id: str, algorithm: str, tasks_hash: str, infra_hash: str, seed_hash: str
) -> dict[str, str]:
    return {
        "schema": "traffictwin.env.decisions.v1",
        "run_id": run_id,
        "algorithm": algorithm,
        "tasks_sha256": tasks_hash,
        "infra_sha256": infra_hash,
        "seed_sha256": seed_hash,
    }


def _write_decisions(result: RunResult, destination: Path, header: dict[str, str]) -> str:
    """Bind the observations to this run and the exact task table, in source order."""
    digest = hashlib.sha256()
    with (destination / DECISIONS_FILE).open("wb") as stream:

        def emit(line: str) -> None:
            data = (line + "\n").encode()
            stream.write(data)
            digest.update(data)

        emit(json.dumps(header, sort_keys=True))
        for item in result.outcomes:
            request = item.placement_request
            if request is not None and (
                request.task != item.task or request.ingress != item.ingress
            ):
                raise ValueError("Placement observation belongs to another request")
            row = TaskDecision(
                task_id=item.task.task_id,
                decision=item.decision,
                ingress=item.ingress,
                target=item.peer_id or item.target,
                upload_started_us=item.upload_started_us,
                transmit_energy_nj=item.transmit_energy_nj,
                compute_energy_nj=item.compute_energy_nj,
                uploaded_us=item.uploaded_us,
                placement_us=request.time_us if request is not None else None,
                observation_age_us=item.observation_age_us,
                state=request.state if request is not None else None,
                admitted_us=item.admitted_us,
                started_us=item.started_us,
                finished_us=item.finished_us,
                completion_us=item.completion_us,
                drop_reason=item.drop_reason,
            )
            emit(row.model_dump_json())
    return digest.hexdigest()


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
            "units": {
                column: unit
                for column, unit in UNITS[kind].items()
                if column != "energy_j" or scenario.energy is not None
            },
            "checksum_sha256": sha256_file(path),
            "required": False,
        }
    header = decision_header(
        f"run-{stem}",
        algorithm,
        files["tasks"]["checksum_sha256"],
        files["infra_state"]["checksum_sha256"],
        sha256_file(destination / "seed.yaml"),
    )
    decisions_hash = _write_decisions(result, destination, header)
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
            "notes": f"{EVIDENCE_LABEL}. {scenario.limitations} "
            f"{outage_note(scenario.outages)}Scenario fingerprint="
            f"{scenario.fingerprint()}; policy set={label}."
            f"{DECISIONS_MARKER}{decisions_hash}",
        },
    }
    if scenario.energy is not None:
        manifest["energy_contract"] = DEFAULT_TASK_ENERGY_CONTRACT.model_dump(mode="json")
    (destination / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=False), encoding="utf-8"
    )
    return destination
