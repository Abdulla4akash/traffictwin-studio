"""Read-only inspection of completed open-core benchmarks. Never resolve policy code."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NoReturn

import yaml
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from traffictwin.benchmark_json import DuplicateKeyError, unique_object
from traffictwin.env.bench import NAME_PATTERN
from traffictwin.env.bundle import (
    DECISIONS_FILE,
    DECISIONS_MARKER,
    OUTAGE_NOTE,
    TaskDecision,
    decision_header,
    parse_outage_windows,
)
from traffictwin.env.model import (
    EVIDENCE_LABEL,
    EXTENDED_LIMITATIONS,
    LIMITATIONS,
    MODEL_VERSION,
    OUTAGE_LIMITATION,
    Outage,
)
from traffictwin.ingestion.bundle import BundleValidationResult
from traffictwin.ingestion.hashes import sha256_file
from traffictwin.ingestion.loader import open_bundle
from traffictwin.ingestion.manifest import BundleManifest

_SHA = re.compile("[0-9a-f]{64}")
_REQUIRED = {"manifest.yaml", "seed.yaml", "tasks.csv", "infra_state.csv"}


class _Scenario(BaseModel):
    name: str
    fingerprint: str


class _Summary(BaseModel):
    tasks: float


class _Policy(BaseModel):
    name: str
    vehicle: str
    placement: str
    scaling: str
    per_seed: list[_Summary]


class _Outages(BaseModel):
    windows: list[Outage] = Field(min_length=1)


class _Report(BaseModel):
    # Only the run index is consumed. In particular no policy is instantiated.
    model_config = ConfigDict(allow_inf_nan=False)
    schema_id: Literal["traffictwin.env.benchmark.v1"] = Field(alias="schema")
    model_version: str
    evidence: str
    limitations: str | None = None
    outages: _Outages | None = None
    scenario: _Scenario
    seeds: list[NonNegativeInt] = Field(min_length=1)
    tasks_per_seed: list[float]
    policy_sets: list[_Policy] = Field(min_length=1)


class _NonFiniteError(ValueError):
    pass


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _NonFiniteError(text[:32])
    return value


def _illegal_constant(name: str) -> NoReturn:
    raise _NonFiniteError(name)


def _read_json(raw: bytes, kind: str) -> object:
    """Reject ambiguous keys and non-finite numbers even in unconsumed fields."""
    try:
        return json.loads(
            raw,
            parse_constant=_illegal_constant,
            parse_float=_finite_float,
            object_pairs_hook=unique_object,
        )
    except _NonFiniteError as exc:
        raise ValueError(f"Invalid {kind}: non-finite number {exc}") from exc
    except DuplicateKeyError as exc:
        raise ValueError(f"Invalid {kind}: duplicate key {exc.name}") from exc
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid {kind}") from exc


def _count_csv_rows(path: Path, limit: int) -> int:
    """Stream data rows with the ingestion CSV dialect, stopping just past ``limit``."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            return sum(1 for _ in itertools.islice(csv.DictReader(handle), limit + 1))
    except (csv.Error, UnicodeError) as exc:
        raise ValueError(f"Unreadable CSV file: {path.name}") from exc


def _regular(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe benchmark file: {path.name}")


@dataclass(frozen=True)
class BenchmarkRun:
    path: Path
    policy: str
    seed: int
    scenario: str
    fingerprint: str
    tasks: int
    algorithm: str | None
    outages: tuple[Outage, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.policy} · seed {self.seed}"

    def check(self, *, verify_hashes: bool = False) -> BundleManifest:
        """Check layout before generic ingestion can enumerate or open any files."""
        for folder in (self.path.parents[2], self.path.parents[1], self.path.parent, self.path):
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError(f"Missing or unsafe run directory for {self.label}")
        names = set()
        for child in self.path.iterdir():
            _regular(child)
            names.add(child.name)
        if names - {DECISIONS_FILE} != _REQUIRED:
            raise ValueError(f"Unexpected or missing bundle files for {self.label}")
        manifest_file = self.path / "manifest.yaml"
        if manifest_file.stat().st_size > 1_000_000:
            raise ValueError("Oversized benchmark manifest")
        try:
            manifest = BundleManifest.model_validate(yaml.safe_load(manifest_file.read_bytes()))
        except (yaml.YAMLError, ValueError, RecursionError, OverflowError) as exc:
            raise ValueError(f"Invalid manifest for {self.label}") from exc
        identity = f"{self.scenario}-{self.fingerprint[:8]}"
        stem = f"{identity}-{self.policy}-{self.seed}"
        notes = manifest.provenance.notes or ""
        prefix, marker, digest = notes.partition(DECISIONS_MARKER)
        if not (
            is_environment_run(manifest)
            and manifest.environment.version == MODEL_VERSION
            and manifest.bundle.bundle_id == f"bundle-{stem}"
            and manifest.run.run_id == f"run-{stem}"
            and manifest.run.experiment_id == f"bench-{identity}"
            and manifest.run.seed_id == f"seed-{identity}"
            and manifest.run.random_seed == self.seed
            and (self.algorithm is None or manifest.run.algorithm == self.algorithm)
            and prefix.endswith(
                f"Scenario fingerprint={self.fingerprint}; policy set={self.policy}."
            )
            and set(manifest.files) == {"tasks", "infra_state"}
            and bool(marker) == (DECISIONS_FILE in names)
            and recorded_outages(manifest) == self.outages
        ):
            raise ValueError(f"Report and bundle disagree for {self.label}")
        for kind, declaration in manifest.files.items():
            checksum = declaration.checksum_sha256 or ""
            if (
                declaration.path != f"{kind}.csv"
                or declaration.format != "csv"
                or declaration.compression
                or declaration.column_map
                or not _SHA.fullmatch(checksum)
                or (verify_hashes and sha256_file(self.path / declaration.path) != checksum)
            ):
                raise ValueError(f"Invalid {kind} declaration or checksum for {self.label}")
        if marker and not _SHA.fullmatch(digest):
            raise ValueError(f"Invalid decision checksum for {self.label}")
        if verify_hashes and _count_csv_rows(self.path / "tasks.csv", self.tasks) != self.tasks:
            raise ValueError(
                f"tasks.csv row count differs from the report's tasks_per_seed for {self.label}"
            )
        if marker and verify_hashes:
            # Check the same bytes that are hashed, one JSON object at a time.
            observed = hashlib.sha256()
            with (self.path / DECISIONS_FILE).open("rb") as stream:
                header = stream.readline()
                observed.update(header)
                _check_header(header, manifest, self.path)
                for line in stream:
                    observed.update(line)
                    _read_json(line, "decision record")
            if observed.hexdigest() != digest:
                raise ValueError(f"Invalid decision checksum for {self.label}")
        return manifest


def discover_runs(root: Path) -> list[BenchmarkRun]:
    """Enumerate the report's complete matched cells, never glob arbitrary directories."""
    report_path = root / "benchmark.json"
    if root.is_symlink() or (root / "runs").is_symlink():
        raise ValueError("Unsafe benchmark directory")
    _regular(report_path)
    if not (root / "runs").is_dir():
        raise ValueError("No run bundles. A report alone cannot be replayed.")
    raw = report_path.read_bytes()
    _read_json(raw, "benchmark report")
    try:
        report = _Report.model_validate_json(raw, strict=True)
    except ValueError as exc:
        raise ValueError("Invalid benchmark report") from exc
    scenario = report.scenario
    if (
        report.evidence != EVIDENCE_LABEL
        or report.model_version != MODEL_VERSION
        or not NAME_PATTERN.fullmatch(scenario.name)
        or not _SHA.fullmatch(scenario.fingerprint)
        or len(set(report.seeds)) != len(report.seeds)
        or len(report.tasks_per_seed) != len(report.seeds)
        or len({p.name.lower() for p in report.policy_sets}) != len(report.policy_sets)
    ):
        raise ValueError("Invalid benchmark identity or run index")
    outages = tuple(report.outages.windows) if report.outages else ()
    if (
        outages
        and (
            list(outages) != sorted(outages, key=lambda o: (o.rsu_id, o.start_us, o.end_us))
            or any(
                a.rsu_id == b.rsu_id and b.start_us < a.end_us
                for a, b in zip(outages, outages[1:], strict=False)
            )
        )
    ) or (report.limitations or "").endswith(OUTAGE_LIMITATION) != bool(outages):
        raise ValueError("Invalid benchmark outage windows")
    runs = []
    for policy in report.policy_sets:
        if not NAME_PATTERN.fullmatch(policy.name) or len(policy.per_seed) != len(report.seeds):
            raise ValueError("Invalid benchmark policy index")
        labels = (policy.vehicle, policy.placement, policy.scaling)
        # Custom module:Class references may differ from the instance's recorded name.
        algorithm = None if any(":" in value for value in labels) else "/".join(labels)
        for seed, count, metrics in zip(
            report.seeds, report.tasks_per_seed, policy.per_seed, strict=True
        ):
            if not count.is_integer() or count < 0 or metrics.tasks != count:
                raise ValueError("Invalid benchmark task counts")
            runs.append(
                BenchmarkRun(
                    root / "runs" / policy.name / f"seed-{seed}",
                    policy.name,
                    seed,
                    scenario.name,
                    scenario.fingerprint,
                    int(count),
                    algorithm,
                    outages,
                )
            )
    return runs


def is_environment_run(manifest: BundleManifest) -> bool:
    return (
        manifest.environment.name == "traffictwin.env"
        and manifest.bundle.source == "synthetic_traffictwin_env"
        and manifest.run.execution_mode.value == "synthetic"
        and (manifest.provenance.notes or "").startswith(f"{EVIDENCE_LABEL}.")
    )


def _recorded_model(notes: str) -> tuple[str, tuple[Outage, ...]] | None:
    """Return the recognised limitations and exact outage windows, or None if unrecognised."""
    for base in (LIMITATIONS, EXTENDED_LIMITATIONS):
        if notes.startswith(f"{EVIDENCE_LABEL}. {base} Scenario fingerprint="):
            return base, ()
        head = f"{EVIDENCE_LABEL}. {base} {OUTAGE_LIMITATION} {OUTAGE_NOTE}"
        if notes.startswith(head):
            text, separator, _ = notes[len(head) :].partition(". Scenario fingerprint=")
            if not separator:
                raise ValueError("Invalid outage window note")
            return f"{base} {OUTAGE_LIMITATION}", parse_outage_windows(text)
    return None


def recorded_outages(manifest: BundleManifest) -> tuple[Outage, ...]:
    """Return the exact scheduled outage windows recorded in the manifest, if any."""
    model = _recorded_model(manifest.provenance.notes or "")
    return model[1] if model else ()


def recorded_limitations(manifest: BundleManifest) -> str:
    """Recognise the recorded model without rendering arbitrary manifest text as Markdown.

    Outage windows are rendered from their validated values, never from the notes.
    """
    try:
        model = _recorded_model(manifest.provenance.notes or "")
    except ValueError:
        model = None
    if model is None:
        return "The recorded model limitations are unrecognised. Check the original run."
    limitations, outages = model
    if not outages:
        return limitations
    windows = ", ".join(f"`{o.rsu_id}` [{o.start_us}, {o.end_us})" for o in outages)
    return f"{limitations} Outage windows in simulation microseconds: {windows}."


def _check_header(header: bytes, manifest: BundleManifest, root: Path) -> None:
    _regular(root / "seed.yaml")
    expected = decision_header(
        manifest.run.run_id,
        manifest.run.algorithm,
        manifest.files["tasks"].checksum_sha256 or "",
        manifest.files["infra_state"].checksum_sha256 or "",
        sha256_file(root / "seed.yaml"),
    )
    actual = _read_json(header, "decision header")
    if actual != expected:
        raise ValueError("Decision header does not match the run")


def read_decisions(bundle: BundleValidationResult) -> dict[str, TaskDecision] | None:
    """Check the exact bytes parsed and join by unique task identity, never replay time."""
    manifest = bundle.manifest
    if not manifest or not bundle.report.may_import or not is_environment_run(manifest):
        return None
    with open_bundle(bundle.source) as workspace:
        return _read_records(bundle, manifest, workspace.root)


def _check_lifecycle(row: TaskDecision, arrival_us: int) -> None:
    stages = (
        row.uploaded_us,
        row.placement_us,
        row.admitted_us,
        row.started_us,
        row.finished_us,
        row.completion_us,
    )
    previous = arrival_us
    if row.upload_started_us is not None and (
        row.uploaded_us is None or not arrival_us <= row.upload_started_us <= row.uploaded_us
    ):
        raise ValueError("Invalid upload interval")
    if row.decision == "v2v" and (
        not row.target
        or row.ingress is not None
        or row.state is not None
        or row.uploaded_us is None
        or row.admitted_us is not None
    ):
        raise ValueError("Invalid peer decision")
    for timestamp in stages:
        if timestamp is not None:
            if timestamp < previous:
                raise ValueError("Inconsistent task lifecycle times")
            previous = timestamp
    if row.decision == "local" and any(value is not None for value in stages[:3]):
        raise ValueError("Local task has infrastructure events")
    if row.drop_reason and any(value is not None for value in stages[2:]):
        raise ValueError("Rejected task has admission or compute events")
    for node in row.state or ():
        if not (
            0 < node.units <= node.max_units
            and 0 <= node.busy <= node.max_units
            and 0 <= node.queued <= node.waiting_spaces
            and node.unit_speed_mcycles_s > 0
        ):
            raise ValueError("Invalid controller observation")


_Windows = tuple[list[int], list[Outage]]


def _windows_by_unit(outages: Sequence[Outage]) -> dict[str, _Windows]:
    """Group canonically ordered windows by unit, with their start times for bisection."""
    by_unit: dict[str, _Windows] = {}
    for outage in outages:
        starts, windows = by_unit.setdefault(outage.rsu_id, ([], []))
        starts.append(outage.start_us)
        windows.append(outage)
    return by_unit


def _covering(unit: _Windows, time_us: int) -> Outage | None:
    """Return the window covering ``time_us`` or else the next one after it."""
    starts, windows = unit
    index = bisect_right(starts, time_us) - 1
    if index >= 0 and time_us < windows[index].end_us:
        return windows[index]
    return windows[index + 1] if index + 1 < len(windows) else None


def _check_outage(row: TaskDecision, by_unit: Mapping[str, _Windows]) -> None:
    """A task reaches its target at admission, or at placement when it is not forwarded."""
    windows = by_unit.get(row.target or "", ([], []))
    if row.admitted_us is not None:
        found = _covering(windows, row.admitted_us)
        if found is not None and found.covers(row.admitted_us):
            raise ValueError("Task admitted during a recorded outage window")
    if row.drop_reason != "rsu_unavailable":
        return
    placed = row.placement_us
    if row.decision != "v2i" or row.state is None or placed is None:
        raise ValueError("Outage rejection without placement")
    found = _covering(windows, placed)
    # A forwarded task reaches its target after placement, so a later window may apply.
    if found is None or (row.target == row.ingress and not found.covers(placed)):
        raise ValueError("Outage rejection outside the recorded windows")


def _read_records(
    bundle: BundleValidationResult, manifest: BundleManifest, root: Path
) -> dict[str, TaskDecision] | None:
    _, marker, expected = (manifest.provenance.notes or "").partition(DECISIONS_MARKER)
    path = root / DECISIONS_FILE
    if not marker and not path.exists() and not path.is_symlink():
        return None
    if not marker or not _SHA.fullmatch(expected):
        raise ValueError("Missing or invalid decision checksum")
    _regular(path)
    digest = hashlib.sha256()
    records = {}
    rsus = {row.rsu_id for row in bundle.canonical.infrastructure}
    windows = _windows_by_unit(recorded_outages(manifest))
    if not set(windows) <= rsus:
        raise ValueError("An outage window names an unknown roadside unit")
    with path.open("rb") as stream:
        header = stream.readline()
        digest.update(header)
        _check_header(header, manifest, root)
        for task, line in zip(bundle.canonical.tasks, stream, strict=True):
            digest.update(line)
            # The strict model accepts a JSON array for the tuple of controller states.
            # Check member names before that decoder can discard duplicates.
            _read_json(line, "decision record")
            row = TaskDecision.model_validate_json(line)
            completion = (
                None
                if task.completion_time_s is None
                else round(task.completion_time_s * 1_000_000)
            )
            if task.energy_j is not None:
                if (
                    row.compute_energy_nj is None
                    or row.transmit_energy_nj is None
                    or (row.compute_energy_nj + row.transmit_energy_nj) / 1_000_000_000
                    != task.energy_j
                ):
                    raise ValueError("Task energy differs from the simulated decision record")
            elif row.compute_energy_nj is not None or row.transmit_energy_nj is not None:
                raise ValueError("Unexpected energy in the decision record")
            if (
                row.task_id != task.task_id
                or row.task_id in records
                or row.decision not in {"local", "v2i", "v2v"}
                or row.decision != task.decision
                or row.target != task.target_id
                or row.drop_reason != task.drop_reason
                or row.completion_us != completion
                or (row.decision == "local" and (row.ingress or row.state is not None))
                or (row.decision == "v2i" and row.ingress not in rsus)
                or (
                    row.drop_reason == "channel_busy"
                    and (
                        row.decision != "v2i"
                        or row.target is not None
                        or row.uploaded_us is not None
                        or row.state is not None
                    )
                )
                or (
                    row.decision == "v2i"
                    and row.drop_reason != "channel_busy"
                    and row.target not in rsus
                )
                or (
                    row.state is None
                    and (row.placement_us is not None or row.observation_age_us is not None)
                )
                or (
                    row.state is not None
                    and (
                        row.placement_us is None
                        or row.placement_us != row.uploaded_us
                        or len(row.state) != len(rsus)
                        or {node.rsu_id for node in row.state} != rsus
                    )
                )
            ):
                raise ValueError("Decision record does not match the task or infrastructure")
            _check_lifecycle(row, round(task.arrival_time_s * 1_000_000))
            _check_outage(row, windows)
            records[row.task_id] = row
    if digest.hexdigest() != expected:
        raise ValueError("Decision checksum mismatch")
    return records
