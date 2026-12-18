"""Fit a placement table on synthetic training traffic and evaluate it on held-out traffic.

This is a software teaching example. Every trace is a seeded synthetic street grid
and every task stream is drawn by the simulator. Nothing here is real traffic,
a tuned model, reinforcement learning or a scientific result.

The steps are

1. simulate two small training traces with their own workload seeds,
2. fit one target roadside unit per ingress by a single greedy pass that keeps a
   change only when it raises the mean on-time rate on the training data,
3. export the table as ``traffictwin.placement.v1`` JSON,
4. build a training manifest bound to the table bytes, the training scenarios,
   traces and seeds and the per-trace training on-time rates,
5. freeze a study protocol on three different grid traces and different seeds.
   Freezing runs the held-out check and refuses any declared overlap.

Run ``python examples/held_out_placement.py NEW_DIRECTORY``. The directory must not
exist yet. Nothing is overwritten. The script prints a command for re-evaluation.
That command needs a ``traffictwin`` build whose ``bench run`` accepts
``--protocol``, ``--policy-artifact`` and ``--policy-manifest``.

Limitations. The table is a lookup from ingress to target and sees no load. On this
tiny fixture the fit may keep every ingress unchanged, which is a valid outcome.
The manifest is a declaration and cannot prove how the table was made. Three short
synthetic traces support no claim about any city or network.
"""

from __future__ import annotations

import hashlib
import json
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import fmean

from traffictwin.env import (
    MobilityTrace,
    PlacementRequest,
    PolicySet,
    Scenario,
    grid_mobility,
    run_policy_set,
    scenario_from_mobility,
)
from traffictwin.env.holdout import TrainingManifest, build_training_manifest
from traffictwin.env.study import FrozenStudy, StudyPlan, freeze_study

FILE_NAMES = {
    "protocol": "protocol.json",
    "table": "placement_table.json",
    "manifest": "training_manifest.json",
    "settings": "training_settings.json",
}


@dataclass(frozen=True)
class TrainingSettings:
    """Everything that decides the training data. Saved next to the manifest."""

    mobility_seeds: tuple[int, ...] = (90, 91)
    workload_seeds: tuple[int, ...] = (101, 102)
    vehicles: int = 12
    duration_s: int = 30
    rate: float = 1.0


TRAINING = TrainingSettings()

# Evaluation uses other grid seeds and the workload seeds 1 to 6, so nothing is shared.
EVALUATION = StudyPlan(
    mobility_seeds=(0, 1, 2),
    seeds_per_trace=2,
    first_seed=1,
    vehicles=TRAINING.vehicles,
    duration_s=TRAINING.duration_s,
    rate=TRAINING.rate,
    ages_ms=(0,),
    policies=("ingress", "learned"),
    repetitions=1000,
)


@dataclass(frozen=True)
class FittedTable:
    actions: dict[str, str]
    training_on_time_rates: tuple[float, ...]


def training_traces(settings: TrainingSettings = TRAINING) -> tuple[MobilityTrace, ...]:
    return tuple(
        grid_mobility(
            vehicles=settings.vehicles,
            blocks=4,
            spacing_m=200,
            speed_m_s=10,
            duration_s=settings.duration_s,
            seed=seed,
        )
        for seed in settings.mobility_seeds
    )


def training_scenarios(
    traces: Sequence[MobilityTrace], settings: TrainingSettings = TRAINING
) -> tuple[Scenario, ...]:
    """The same roadside sites, link and workload as the evaluation plan at age zero."""
    return tuple(
        scenario_from_mobility(
            "training",
            trace,
            EVALUATION.rsus(),
            duration_s=settings.duration_s,
            arrival_rate_per_vehicle_s=settings.rate,
        )
        for trace in traces
    )


def trace_on_time_rates(
    actions: Mapping[str, str], scenarios: Sequence[Scenario], seeds: Sequence[int]
) -> tuple[float, ...]:
    """Mean on-time rate per scenario over the seeds. Drops count as late."""

    def place(request: PlacementRequest) -> str:
        return actions[request.ingress]

    policy = PolicySet("learned", placement=place)
    rates = []
    for scenario in scenarios:
        runs = [run_policy_set(scenario, policy, seed).outcomes for seed in seeds]
        rates.append(fmean(sum(o.on_time for o in run) / len(run) for run in runs))
    return tuple(rates)


def fit_table(settings: TrainingSettings = TRAINING) -> FittedTable:
    """One greedy pass over ingresses. Ties keep the current target."""
    scenarios = training_scenarios(training_traces(settings), settings)
    sites = [rsu.rsu_id for rsu in EVALUATION.rsus()]
    actions = {site: site for site in sites}

    def score(candidate: Mapping[str, str]) -> float:
        return fmean(trace_on_time_rates(candidate, scenarios, settings.workload_seeds))

    for ingress in sites:
        best = score(actions)
        for target in sites:
            trial = {**actions, ingress: target}
            value = score(trial)
            if value > best:
                best, actions = value, trial
    rates = trace_on_time_rates(actions, scenarios, settings.workload_seeds)
    return FittedTable(actions, rates)


def table_bytes(actions: Mapping[str, str]) -> bytes:
    """Canonical JSON, so the same table always has the same SHA-256."""
    record = {"format": "traffictwin.placement.v1", "actions": dict(sorted(actions.items()))}
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode("ascii")


def training_manifest(
    artifact: bytes, fitted: FittedTable, settings: TrainingSettings = TRAINING
) -> TrainingManifest:
    """Bind the exact table bytes to the traces, scenarios and seeds used to fit it."""
    traces = training_traces(settings)
    return build_training_manifest(
        policy_name="learned",
        artifact_sha256=hashlib.sha256(artifact).hexdigest(),
        scenario_fingerprints=[s.fingerprint() for s in training_scenarios(traces, settings)],
        training_traces=traces,
        training_workload_seeds=settings.workload_seeds,
        tuning_traces=(),
        tuning_workload_seeds=(),
        training_on_time_rates=fitted.training_on_time_rates,
    )


@dataclass(frozen=True)
class Prepared:
    protocol: FrozenStudy
    artifact: bytes
    manifest: TrainingManifest
    settings: TrainingSettings


def prepare(settings: TrainingSettings = TRAINING) -> Prepared:
    """Fit, export and freeze in memory. Freezing raises if evaluation overlaps training."""
    fitted = fit_table(settings)
    artifact = table_bytes(fitted.actions)
    manifest = training_manifest(artifact, fitted, settings)
    protocol = freeze_study(EVALUATION, artifact=artifact, manifest=manifest)
    return Prepared(protocol, artifact, manifest, settings)


def write_example(directory: Path, prepared: Prepared) -> dict[str, Path]:
    """Create ``directory`` and write the four files. Refuse an existing path."""
    directory.mkdir()
    contents = {
        "protocol": prepared.protocol.model_dump_json(indent=2).encode() + b"\n",
        "table": prepared.artifact,
        "manifest": prepared.manifest.model_dump_json(indent=2).encode() + b"\n",
        "settings": json.dumps(asdict(prepared.settings), indent=2).encode() + b"\n",
    }
    paths = {key: directory / name for key, name in FILE_NAMES.items()}
    for key, path in paths.items():
        with path.open("xb") as handle:
            handle.write(contents[key])
    return paths


def rerun_command(paths: Mapping[str, Path], output: Path) -> str:
    """A shell-quoted command line. ``output`` must be a new directory."""
    return shlex.join(
        [
            "traffictwin",
            "bench",
            "run",
            "--protocol",
            str(paths["protocol"]),
            "--policy-artifact",
            str(paths["table"]),
            "--policy-manifest",
            str(paths["manifest"]),
            "--output",
            str(output),
        ]
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("Usage is python examples/held_out_placement.py NEW_DIRECTORY", file=sys.stderr)
        return 2
    directory = Path(args[0])
    if directory.exists() or directory.is_symlink():
        print(f"Refusing to write into existing path {directory}", file=sys.stderr)
        return 2
    prepared = prepare()
    paths = write_example(directory, prepared)
    actions = json.loads(prepared.artifact)["actions"]
    print("Synthetic teaching example. No real traffic and no scientific result.")
    print("Fitted placement table by ingress", actions)
    print("Training on-time rate per trace", prepared.manifest.training_on_time_rates)
    print("Protocol", prepared.protocol.protocol_sha256)
    for path in paths.values():
        print("Wrote", path)
    print("Re-evaluate on the held-out traces with")
    print(rerun_command(paths, directory / "results"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
