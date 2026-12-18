"""Immutable, data-only study design and content-bound benchmark protocols."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Annotated, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from traffictwin import __version__
from traffictwin.benchmark_json import unique_object
from traffictwin.env.holdout import TrainingManifest, check_holdout, mobility_content_sha256
from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import MICROSECONDS, MODEL_VERSION, MobilityTrace, Outage, Rsu
from traffictwin.env.scenarios import grid_rsus

Seed = Annotated[int, Field(ge=0, le=1_000_000)]
Age = Annotated[int, Field(ge=0, le=2000)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Variant = Literal["independent", "shared", "fixed-rate", "fixed-shared"]
PlacementName = Literal["ingress", "least-loaded", "power-of-two", "random", "learned"]
Endpoint = Literal["on_time_rate", "macro_on_time_rate", "T1", "T2", "T3"]
T = TypeVar("T", bound=BaseModel)
Sample = TypeVar("Sample", int, float)
MAX_TRACES = 40


def canonical(value: object) -> bytes:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def read_record(model: type[T], raw: bytes) -> T:
    """Use JSON mode for strict tuples and refuse ambiguous objects at any depth."""
    if len(raw) > 16_000_000:
        raise ValueError("study input exceeds 16 MB")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
        # In a settings file, specifying recorded sites is sufficient to opt
        # out of the generated grid. Never infer fields on a frozen protocol.
        if model is StudyPlan and isinstance(data, dict) and data.get("sites"):
            data.setdefault("mobility_seeds", [])
        return model.model_validate_json(canonical(data))
    except RecursionError as exc:
        raise ValueError("study input is nested too deeply") from exc


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", allow_inf_nan=False)


class StudyPlan(_Strict):
    """A bounded comparison of placement rules, holding vehicle and scaling rules fixed."""

    mobility_seeds: tuple[Seed, ...] = Field(default=(0, 1, 2), max_length=MAX_TRACES)
    seeds_per_trace: int = Field(default=2, ge=1, le=40)
    first_seed: Seed = 1
    vehicles: int = Field(default=24, ge=1, le=300)
    duration_s: int = Field(default=30, ge=10, le=300)
    rate: float = Field(default=0.5, ge=0.05, le=2)
    sites: tuple[tuple[float, float], ...] = Field(default=(), max_length=64)
    ages_ms: tuple[Age, ...] = Field(default=(0, 50, 200), min_length=1, max_length=10)
    policies: tuple[PlacementName, ...] = Field(
        default=("ingress", "least-loaded"), min_length=2, max_length=5
    )
    variants: tuple[Variant, ...] = Field(default=("independent",), min_length=1, max_length=4)
    outages: tuple[Outage, ...] = Field(default=(), max_length=32)
    primary: Endpoint = "on_time_rate"
    margin: float | None = Field(default=None, gt=0, le=1)
    repetitions: int = Field(default=2000, ge=1000, le=20_000)
    resampling_seed: Seed = 202612
    study_plan_sha256: Digest | None = None

    @field_validator("outages")
    @classmethod
    def _ordered(cls, values: tuple[Outage, ...]) -> tuple[Outage, ...]:
        return tuple(sorted(values, key=lambda x: (x.rsu_id, x.start_us, x.end_us)))

    @model_validator(mode="after")
    def _design(self) -> Self:
        if bool(self.mobility_seeds) == bool(self.sites):
            raise ValueError("choose grid mobility seeds or recorded traces with roadside sites")
        for field in ("mobility_seeds", "policies", "variants", "ages_ms", "sites"):
            values = getattr(self, field)
            if len(values) != len(set(values)):
                raise ValueError(f"duplicate {field} in study")
        if self.ages_ms[0] != 0 or tuple(sorted(self.ages_ms)) != self.ages_ms:
            raise ValueError("queue ages must start at 0 and increase")
        if "learned" in self.policies and self.policies[0] == "learned":
            raise ValueError("choose a built-in baseline before the learned policy")
        ids = {site.rsu_id for site in self.rsus()}
        last: dict[str, int] = {}
        for outage in sorted(self.outages, key=lambda x: x.start_us):
            if (
                outage.rsu_id not in ids
                or outage.end_us > self.duration_s * MICROSECONDS
                or last.get(outage.rsu_id, 0) > outage.start_us
            ):
                raise ValueError("unknown site, overlapping outage or outage beyond study horizon")
            last[outage.rsu_id] = outage.end_us
        return self

    def rsus(self) -> tuple[Rsu, ...]:
        if self.sites:
            return tuple(
                Rsu(rsu_id=f"rsu-{i:02d}", x_m=x, y_m=y) for i, (x, y) in enumerate(self.sites, 1)
            )
        return grid_rsus(4, 200)

    def seeds(self, trace_index: int) -> range:
        """Disjoint workload streams across traces, identical within a trace."""
        start = self.first_seed + trace_index * self.seeds_per_trace
        return range(start, start + self.seeds_per_trace)

    def runs_per_trace(self) -> int:
        return (
            self.seeds_per_trace
            * len(self.ages_ms)
            * len(self.policies)
            * len(self.variants)
            * (2 if self.outages else 1)
        )


class FrozenStudy(_Strict):
    """Portable lock. External inputs are matched by content, never opened from a plan."""

    format: Literal["traffictwin.study.protocol.v1"] = "traffictwin.study.protocol.v1"
    software_version: str
    model_version: str
    plan: StudyPlan
    trace_sha256: tuple[Digest, ...] = Field(min_length=1, max_length=MAX_TRACES)
    execution_trace_sha256: tuple[Digest, ...] = Field(min_length=1, max_length=MAX_TRACES)
    policy_sha256: Digest | None
    training_sha256: Digest | None
    run_count: int
    expected_tasks: int
    parent_sha256: Digest | None = None
    amendment: str | None = None
    protocol_sha256: Digest

    @model_validator(mode="after")
    def _matches(self) -> Self:
        if (
            digest(self.model_dump(mode="json", exclude={"protocol_sha256"}))
            != self.protocol_sha256
        ):
            raise ValueError("protocol fingerprint mismatch. Freeze a new version before running")
        if (self.parent_sha256 is None) != (self.amendment is None) or (
            self.amendment is not None and (not self.amendment.strip() or len(self.amendment) > 500)
        ):
            raise ValueError("an amended protocol needs a parent and a reason")
        if self.model_version != MODEL_VERSION or self.software_version != __version__:
            raise ValueError("protocol requires another model or software version")
        return self


class PlacementTable(_Strict):
    """Data-only placement table, e.g. exported by a learner indexed by ingress."""

    format: Literal["traffictwin.placement.v1"]
    actions: dict[str, str] = Field(min_length=1, max_length=64)


def materialise(plan: StudyPlan, traces: Sequence[MobilityTrace]) -> tuple[MobilityTrace, ...]:
    if plan.mobility_seeds:
        if traces:
            raise ValueError("grid mobility and external traces cannot be combined")
        # Grid vehicles are present for the entire horizon. Reject impossible
        # designs before allocating up to 3.6 million position samples.
        per_trace = plan.vehicles * plan.duration_s * plan.rate
        _check_cost(plan, [per_trace] * len(plan.mobility_seeds))
        return tuple(
            grid_mobility(
                vehicles=plan.vehicles,
                blocks=4,
                spacing_m=200,
                speed_m_s=10,
                duration_s=plan.duration_s,
                seed=seed,
            )
            for seed in plan.mobility_seeds
        )
    if not 1 <= len(traces) <= MAX_TRACES:
        raise ValueError("supply between 1 and 40 recorded traces in the original order")
    return tuple(traces)


def _expected(plan: StudyPlan, trace: MobilityTrace) -> float:
    horizon = plan.duration_s * MICROSECONDS
    durations = []
    for vehicle in trace.vehicles:
        start, end = trace.presence_us(vehicle)
        durations.append(max(0, min(end, horizon) - start))
    return math.fsum(durations) / MICROSECONDS * plan.rate


def _check_cost(plan: StudyPlan, expected: list[float]) -> tuple[int, int]:
    runs = plan.runs_per_trace() * len(expected)
    total = math.ceil(math.fsum(expected) * plan.runs_per_trace())
    if min(expected) <= 0 or max(expected) > 40_000 or total > 1_500_000 or runs > 4096:
        raise ValueError(
            f"Study exceeds the run budget or has an empty trace ({runs:,} runs, "
            f"{total:,} expected tasks). Limit to 4,096 runs, 40,000 expected tasks "
            "per run and 1,500,000 overall."
        )
    return runs, total


def _window(trace: MobilityTrace, duration_s: int) -> MobilityTrace:
    """Do not count two identical prefixes with unrelated later positions twice."""
    stop = duration_s * MICROSECONDS
    lengths = {
        v: sum(t < stop for t in times) for v, times in trace.times_us.items() if times[0] < stop
    }

    def clip(data: Mapping[str, tuple[Sample, ...]]) -> dict[str, tuple[Sample, ...]]:
        return {v: data[v][:n] for v, n in lengths.items()}

    if not lengths:
        raise ValueError("empty traffic trace in study window")
    if len(lengths) == len(trace.times_us) and all(
        len(trace.times_us[v]) == count for v, count in lengths.items()
    ):
        return trace
    return MobilityTrace(
        source=trace.source,
        step_us=trace.step_us,
        times_us=clip(trace.times_us),
        xs_m=clip(trace.xs_m),
        ys_m=clip(trace.ys_m),
    )


def study_windows(plan: StudyPlan, traces: Sequence[MobilityTrace]) -> Sequence[MobilityTrace]:
    if not plan.sites:
        return traces
    windows = tuple(_window(t, plan.duration_s) for t in traces)
    return traces if all(t is w for t, w in zip(traces, windows, strict=True)) else windows


def freeze_study(
    plan: StudyPlan,
    *,
    traces: Sequence[MobilityTrace] = (),
    artifact: bytes | None = None,
    manifest: TrainingManifest | None = None,
    parent: FrozenStudy | None = None,
    amendment: str | None = None,
) -> FrozenStudy:
    """Validate all study inputs and bind their identities without running a simulation."""
    if (parent is None) != (amendment is None) or (
        amendment is not None and (not amendment.strip() or len(amendment) > 500)
    ):
        raise ValueError("an amendment needs a prior protocol and a reason of 1 to 500 characters")
    if parent is not None:
        parent = read_record(FrozenStudy, canonical(parent.model_dump(mode="json")))
    plan = read_record(StudyPlan, canonical(plan.model_dump(mode="json")))
    return _lock(
        plan,
        materialise(plan, traces),
        artifact,
        manifest,
        parent.protocol_sha256 if parent else None,
        amendment,
    )


def study_inputs(
    plan: StudyPlan, mobility: Sequence[MobilityTrace]
) -> tuple[int, int, tuple[str, ...], Sequence[MobilityTrace]]:
    """Check the execution budget and both full and within-horizon identities."""
    runs, total = _check_cost(plan, [_expected(plan, trace) for trace in mobility])
    windows = study_windows(plan, mobility)
    identities = tuple(mobility_content_sha256(trace) for trace in mobility)
    if len(set(identities)) != len(mobility) or (
        windows is not mobility
        and len({mobility_content_sha256(t) for t in windows}) != len(mobility)
    ):
        raise ValueError("duplicate traffic trace in study window, even after renaming")
    return runs, total, identities, windows


def _lock(
    plan: StudyPlan,
    mobility: Sequence[MobilityTrace],
    artifact: bytes | None,
    manifest: TrainingManifest | None,
    parent_sha256: str | None,
    amendment: str | None,
) -> FrozenStudy:
    runs, total, identities, windows = study_inputs(plan, mobility)
    if ("learned" in plan.policies) != (artifact is not None):
        raise ValueError("learned policy requires a matching placement table and vice versa")
    if manifest is not None and artifact is None:
        raise ValueError("training history requires the learned policy and placement table")
    table_hash = None
    if artifact is not None:
        actions = read_record(PlacementTable, artifact).actions
        ids = {rsu.rsu_id for rsu in plan.rsus()}
        if set(actions) != ids or not set(actions.values()) <= ids:
            raise ValueError("placement table must map each ingress to one known site")
        table_hash = hashlib.sha256(artifact).hexdigest()
        if manifest is not None:
            groups = (mobility,) if windows is mobility else (mobility, windows)
            for group in groups:
                checks = check_holdout(
                    manifest,
                    policy_name="learned",
                    artifact_sha256=table_hash,
                    traces=group,
                    workload_seeds=list(
                        range(
                            plan.first_seed, plan.first_seed + plan.seeds_per_trace * len(mobility)
                        )
                    ),
                )
                if checks["status"] == "REJECTED":
                    codes = ", ".join(sorted({reason["code"] for reason in checks["reasons"]}))
                    raise ValueError(f"held-out evaluation rejected ({codes})")
    payload = {
        "format": "traffictwin.study.protocol.v1",
        "software_version": __version__,
        "model_version": MODEL_VERSION,
        "plan": plan.model_dump(mode="json"),
        "trace_sha256": identities,
        # Content IDs deliberately ignore names for leakage checks. Vehicle IDs
        # seed the task stream, so the lock also covers the exact simulator input.
        "execution_trace_sha256": tuple(trace.fingerprint() for trace in mobility),
        "policy_sha256": table_hash,
        "training_sha256": digest(manifest.model_dump(mode="json")) if manifest else None,
        "run_count": runs,
        "expected_tasks": total,
        "parent_sha256": parent_sha256,
        "amendment": amendment,
    }
    return FrozenStudy.model_validate_json(
        canonical({**payload, "protocol_sha256": digest(payload)})
    )
