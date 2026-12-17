"""Services for the Benchmarks page: bounded paired runs of the open simulation core.

The page configures a built-in ``traffictwin.env`` scenario, chooses two to six
policy sets made only of the packaged baseline policies, and runs every set on the
same matched seeds through :func:`traffictwin.env.run_benchmark`. This module adds
what the page needs around that call:

* hard limits so one browser request cannot start an unbounded workload;
* the integer counts behind every rate (numerators and denominators per run);
* deterministic exports (JSON, CSV, Markdown) with content digests; and
* re-running an exported configuration to check that it reproduces exactly.

Everything here is simulated and exploratory. Nothing in this module reads,
reproduces or claims equivalence with any earlier study, evaluator or dataset.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from traffictwin import __version__
from traffictwin.benchmark_json import DuplicateKeyError, unique_object
from traffictwin.env.bench import NAME_PATTERN, PolicySet, benchmark_markdown, run_benchmark
from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import EVIDENCE_LABEL, MODEL_VERSION, PeerLink, Rsu, Scenario
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES, PeerIfAvailable
from traffictwin.env.scenarios import SCENARIOS, grid_rsus, scenario_from_mobility
from traffictwin.env.simulator import RunResult

EXPORT_SCHEMA: Literal["traffictwin.ui.benchmark_studio.v1"] = "traffictwin.ui.benchmark_studio.v1"
SCOPE_STATEMENT = (
    "These numbers come only from the TrafficTwin open simulation core run on this page. "
    "They are not a reproduction of, and make no claim of equivalence with, any earlier "
    "study, evaluator, trace or published result."
)

# Geometry shared by the built-in grid presets in ``traffictwin.env.scenarios``.
GRID_BLOCKS = 4
GRID_SPACING_M = 200
GRID_SPEED_M_S = 10
MAX_PEER_RANGE_M = float(math.ceil(math.sqrt(2) * GRID_BLOCKS * GRID_SPACING_M))
MIN_PEER_RANGE_M = 0.01
MAX_PEER_MBPS = 10_000

MIN_POLICY_SETS = 2
MAX_POLICY_SETS = 6
MIN_SEEDS = 1
MAX_SEEDS = 40
MAX_FIRST_SEED = 1_000_000
MAX_VEHICLES = 300
MIN_DURATION_S = 10
MAX_DURATION_S = 300
MIN_RATE = 0.05
MAX_RATE = 2.0
MAX_UNITS = 16
MAX_WAITING_SPACES = 64
MAX_STATE_AGE_MS = 2_000
MAX_SCALING_DELAY_S = 30
MIN_REPETITIONS = 1_000
MAX_REPETITIONS = 20_000
MAX_EXPECTED_TASKS_PER_RUN = 40_000
MAX_EXPECTED_TASK_RUNS = 1_500_000

METRIC_LABELS: Mapping[str, str] = {
    "on_time_rate": "On-time rate",
    "drop_rate": "Drop rate",
    "mean_latency_ms": "Mean latency (ms)",
    "p95_latency_ms": "P95 latency (ms)",
    "unit_seconds": "Compute unit-seconds",
}
HIGHER_IS_BETTER: Mapping[str, bool] = {
    "on_time_rate": True,
    "drop_rate": False,
    "mean_latency_ms": False,
    "p95_latency_ms": False,
    "unit_seconds": False,
}
METRIC_DENOMINATORS: Mapping[str, str] = {
    "on_time_rate": "on_time / tasks (dropped and unfinished tasks count as not on time)",
    "drop_rate": "dropped / tasks",
    "mean_latency_ms": "mean over completed tasks only",
    "p95_latency_ms": "95th percentile over completed tasks only",
    "unit_seconds": "active compute units integrated over the scenario duration",
    "offload_share": "offloaded / tasks",
    "forward_share": "forwarded / offloaded (0 when nothing was offloaded)",
}
CSV_COLUMNS = (
    "policy_set",
    "vehicle",
    "placement",
    "scaling",
    "seed",
    "tasks",
    "on_time",
    "completed_late",
    "dropped",
    "unfinished",
    "completed",
    "local",
    "offloaded",
    "forwarded",
    "on_time_rate",
    "drop_rate",
    "offload_share",
    "forward_share",
    "mean_latency_ms",
    "p95_latency_ms",
    "unit_seconds",
)


class BenchmarkInputError(ValueError):
    """A configuration the page refuses to run, with a message for the user."""


@dataclass(frozen=True)
class BenchmarkFailure:
    """A run that did not complete. ``message`` is safe to show; ``detail`` is technical."""

    message: str
    detail: str | None = None


class PolicySetConfig(BaseModel):
    """One policy set built only from packaged baseline policies."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    vehicle: str = "always-offload"
    placement: str = "ingress"
    scaling: str = "fixed"

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not NAME_PATTERN.fullmatch(value):
            raise ValueError(
                f"policy set name {value!r} must be 1-64 letters, digits, '.', '_' or '-', "
                "starting with a letter or digit"
            )
        return value

    @model_validator(mode="after")
    def _known(self) -> PolicySetConfig:
        for kind, value, registry in (
            ("vehicle policy", self.vehicle, VEHICLE_POLICIES),
            ("placement", self.placement, PLACEMENTS),
            ("scaling", self.scaling, SCALINGS),
        ):
            if value not in registry:
                raise ValueError(
                    f"unknown {kind} {value!r}; this page offers only the packaged baselines: "
                    + ", ".join(sorted(registry))
                )
        return self

    def to_policy_set(self) -> PolicySet:
        return PolicySet(self.name, self.vehicle, self.placement, self.scaling)

    def label(self) -> str:
        return f"{self.vehicle} / {self.placement} / {self.scaling}"


class ScenarioConfig(BaseModel):
    """A built-in grid preset with optional bounded overrides.

    ``None`` keeps the preset's own value, so an untouched configuration builds a
    scenario with exactly the preset's fingerprint.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: str = "grid-small"
    vehicles: int | None = Field(default=None, ge=1, le=MAX_VEHICLES)
    duration_s: int | None = Field(default=None, ge=MIN_DURATION_S, le=MAX_DURATION_S)
    arrival_rate_per_vehicle_s: float | None = Field(default=None, ge=MIN_RATE, le=MAX_RATE)
    units: int | None = Field(default=None, ge=1, le=MAX_UNITS)
    max_units: int | None = Field(default=None, ge=1, le=MAX_UNITS)
    waiting_spaces: int | None = Field(default=None, ge=0, le=MAX_WAITING_SPACES)
    state_age_ms: int | None = Field(default=None, ge=0, le=MAX_STATE_AGE_MS)
    scaling_delay_s: int | None = Field(default=None, ge=0, le=MAX_SCALING_DELAY_S)
    mobility_seed: int = Field(default=0, ge=0, le=MAX_FIRST_SEED)

    peer: PeerLink | None = None

    @field_validator("peer")
    @classmethod
    def _peer_bounds(cls, value: PeerLink | None) -> PeerLink | None:
        if value is not None:
            if not MIN_PEER_RANGE_M <= value.range_m <= MAX_PEER_RANGE_M:
                raise ValueError(f"peer range must be {MIN_PEER_RANGE_M} to {MAX_PEER_RANGE_M} m")
            if value.mbps > MAX_PEER_MBPS:
                raise ValueError(f"peer rate must be at most {MAX_PEER_MBPS} Mbps")
        return value

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # Preserve the original v1 keys, including null overrides, on all Pydantic 2 versions.
        data: dict[str, Any] = handler(self)
        if self.peer is None:
            data.pop("peer", None)
        return data

    @field_validator("preset")
    @classmethod
    def _preset(cls, value: str) -> str:
        if value not in SCENARIOS:
            raise ValueError(f"unknown scenario {value!r}; use one of: {', '.join(SCENARIOS)}")
        return value

    @field_validator("arrival_rate_per_vehicle_s")
    @classmethod
    def _finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("arrival rate must be a finite number")
        return value


class BenchmarkConfig(BaseModel):
    """Everything needed to repeat one benchmark exactly."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: ScenarioConfig = ScenarioConfig()
    policy_sets: tuple[PolicySetConfig, ...]
    first_seed: int = Field(default=1, ge=0, le=MAX_FIRST_SEED)
    seed_count: int = Field(default=10, ge=MIN_SEEDS, le=MAX_SEEDS)
    confidence: float = Field(default=0.95, ge=0.80, le=0.99)
    repetitions: int = Field(default=10_000, ge=MIN_REPETITIONS, le=MAX_REPETITIONS)
    resampling_seed: int = Field(default=20_260_720, ge=0, le=2**31 - 1)

    @model_validator(mode="after")
    def _policy_sets(self) -> BenchmarkConfig:
        count = len(self.policy_sets)
        if not MIN_POLICY_SETS <= count <= MAX_POLICY_SETS:
            raise ValueError(
                f"choose {MIN_POLICY_SETS} to {MAX_POLICY_SETS} policy sets; got {count}"
            )
        uses_peer = any(item.vehicle == PeerIfAvailable.name for item in self.policy_sets)
        if uses_peer != (self.scenario.peer is not None):
            raise ValueError("Provide peer range and rate exactly when using peer-if-available")
        names = [item.name.lower() for item in self.policy_sets]
        if len(names) != len(set(names)):
            raise ValueError("policy set names must differ (upper and lower case count as equal)")
        return self

    @property
    def seeds(self) -> list[int]:
        return list(range(self.first_seed, self.first_seed + self.seed_count))

    @property
    def run_count(self) -> int:
        return len(self.policy_sets) * self.seed_count

    def fingerprint(self) -> str:
        return _digest(self.model_dump(mode="json"))


def default_policy_sets() -> tuple[PolicySetConfig, ...]:
    """The same three policy sets the ``traffictwin bench run`` command uses by default."""

    return (
        PolicySetConfig(name="ingress", vehicle="always-offload", placement="ingress"),
        PolicySetConfig(name="least-loaded", vehicle="always-offload", placement="least-loaded"),
        PolicySetConfig(
            name="reactive", vehicle="always-offload", placement="least-loaded", scaling="reactive"
        ),
    )


def parse_config(payload: Mapping[str, Any]) -> BenchmarkConfig:
    """Validate a configuration and translate every problem into one readable message."""

    try:
        return BenchmarkConfig.model_validate(payload)
    except ValidationError as exc:
        problems = []
        for error in exc.errors():
            where = ".".join(str(part) for part in error.get("loc", ())) or "configuration"
            problems.append(f"{where}: {error.get('msg', 'invalid value')}")
        raise BenchmarkInputError("; ".join(problems)) from exc


@dataclass(frozen=True)
class PresetDefaults:
    """The values a preset uses, shown as defaults for the override inputs."""

    name: str
    description: str
    vehicles: int
    duration_s: int
    arrival_rate_per_vehicle_s: float
    units: int
    max_units: int
    waiting_spaces: int
    state_age_ms: int
    scaling_delay_s: int
    rsus: int


def preset_defaults(preset: str) -> PresetDefaults:
    if preset not in SCENARIOS:
        raise BenchmarkInputError(f"unknown scenario {preset!r}")
    scenario = SCENARIOS[preset]()
    first = scenario.rsus[0]
    assert scenario.workload is not None
    return PresetDefaults(
        name=scenario.name,
        description=scenario.description,
        vehicles=len(scenario.mobility.vehicles),
        duration_s=scenario.duration_s,
        arrival_rate_per_vehicle_s=scenario.workload.arrival_rate_per_vehicle_s,
        units=first.units,
        max_units=first.max_units,
        waiting_spaces=first.waiting_spaces,
        state_age_ms=scenario.state_age_ms,
        scaling_delay_s=scenario.scaling_delay_s,
        rsus=len(scenario.rsus),
    )


def _resolved(config: ScenarioConfig) -> dict[str, Any]:
    defaults = preset_defaults(config.preset)
    values = {
        key: getattr(config, key) if getattr(config, key) is not None else getattr(defaults, key)
        for key in (
            "vehicles",
            "duration_s",
            "arrival_rate_per_vehicle_s",
            "units",
            "max_units",
            "waiting_spaces",
            "state_age_ms",
            "scaling_delay_s",
        )
    }
    if values["units"] > values["max_units"]:
        raise BenchmarkInputError(
            f"starting units ({values['units']}) must not exceed the maximum units "
            f"({values['max_units']})"
        )
    return values


def expected_tasks_per_run(config: ScenarioConfig) -> float:
    """Expected Poisson task count for one run, used only to bound the workload."""

    values = _resolved(config)
    return float(values["vehicles"] * values["duration_s"] * values["arrival_rate_per_vehicle_s"])


def check_budget(config: BenchmarkConfig) -> None:
    """Refuse configurations whose expected work exceeds the page limits."""

    per_run = expected_tasks_per_run(config.scenario)
    if per_run > MAX_EXPECTED_TASKS_PER_RUN:
        raise BenchmarkInputError(
            f"one run would create about {per_run:,.0f} tasks; the page limit is "
            f"{MAX_EXPECTED_TASKS_PER_RUN:,}. Lower vehicles, duration or arrival rate, or use "
            "the `traffictwin bench run` command for larger studies."
        )
    total = per_run * config.run_count
    if total > MAX_EXPECTED_TASK_RUNS:
        raise BenchmarkInputError(
            f"{config.run_count} runs of about {per_run:,.0f} tasks each exceed the page limit of "
            f"{MAX_EXPECTED_TASK_RUNS:,} simulated tasks. Use fewer seeds or policy sets, or the "
            "`traffictwin bench run` command for larger studies."
        )


def scenario_overrides(
    preset: str,
    values: Mapping[str, Any],
    mobility_seed: int = 0,
    *,
    explicit: Collection[str] = (),
) -> dict[str, Any]:
    """Keep only values that differ from the preset, so equal settings share one fingerprint.

    ``explicit`` names fields that a loaded export recorded as overrides. They are kept
    even when they equal the preset value, so loading an export and running it again
    gives the export's own configuration fingerprint.
    """

    defaults = preset_defaults(preset)
    payload: dict[str, Any] = {"preset": preset, "mobility_seed": int(mobility_seed)}
    for key, value in values.items():
        if value is not None and (key in explicit or value != getattr(defaults, key)):
            payload[key] = value
    return payload


def is_preset_unchanged(config: ScenarioConfig) -> bool:
    defaults = preset_defaults(config.preset)
    values = _resolved(config)
    return (
        config.peer is None
        and config.mobility_seed == 0
        and all(values[key] == getattr(defaults, key) for key in values)
    )


def build_scenario(config: ScenarioConfig) -> Scenario:
    """Build the preset, or the preset grid with the requested overrides."""

    if is_preset_unchanged(config):
        return SCENARIOS[config.preset]()
    values = _resolved(config)
    defaults = preset_defaults(config.preset)
    mobility = grid_mobility(
        vehicles=values["vehicles"],
        blocks=GRID_BLOCKS,
        spacing_m=GRID_SPACING_M,
        speed_m_s=GRID_SPEED_M_S,
        duration_s=values["duration_s"],
        seed=config.mobility_seed,
    )
    rsus = tuple(
        Rsu(**{**rsu.model_dump(), "waiting_spaces": values["waiting_spaces"]})
        for rsu in grid_rsus(
            GRID_BLOCKS, GRID_SPACING_M, units=values["units"], max_units=values["max_units"]
        )
    )
    base = scenario_from_mobility(
        f"{config.preset}-custom",
        mobility,
        rsus,
        duration_s=values["duration_s"],
        arrival_rate_per_vehicle_s=values["arrival_rate_per_vehicle_s"],
        description=(
            f"Synthetic {GRID_BLOCKS * GRID_SPACING_M} m street grid from the {defaults.name} "
            f"preset: {values['vehicles']} vehicles, {len(rsus)} roadside units with "
            f"{values['units']}-{values['max_units']} compute units and "
            f"{values['waiting_spaces']} waiting spaces, "
            f"{values['arrival_rate_per_vehicle_s']:g} tasks per vehicle per second, "
            f"{values['duration_s']} s, mobility seed {config.mobility_seed}."
        ),
    )
    return Scenario(
        **{
            **{name: getattr(base, name) for name in Scenario.model_fields},
            "peer": config.peer,
            "state_age_ms": values["state_age_ms"],
            "scaling_delay_s": values["scaling_delay_s"],
        }
    )


def run_counts(result: RunResult) -> dict[str, int]:
    """Integer numerators and denominators for one run, taken from every task outcome."""

    outcomes = result.outcomes
    dropped = sum(item.drop_reason is not None for item in outcomes)
    completed = sum(item.completed for item in outcomes)
    on_time = sum(item.on_time for item in outcomes)
    decisions = Counter(item.decision for item in outcomes)
    offloaded = decisions["v2i"] + decisions["v2v"]
    counts = {
        "tasks": len(outcomes),
        "on_time": on_time,
        "completed_late": completed - on_time,
        "dropped": dropped,
        "unfinished": len(outcomes) - completed - dropped,
        "completed": completed,
        "local": len(outcomes) - offloaded,
        "offloaded": offloaded,
        "forwarded": sum(
            item.target is not None and item.target != item.ingress for item in outcomes
        ),
    }
    if result.scenario.peer is not None:
        counts.update(v2i=decisions["v2i"], v2v=decisions["v2v"])
    return counts


def drop_reasons(result: RunResult) -> dict[str, int]:
    return dict(sorted(Counter(o.drop_reason for o in result.outcomes if o.drop_reason).items()))


@dataclass(frozen=True)
class BenchmarkOutcome:
    """A finished benchmark: the core report plus the page's counts and identity."""

    config: BenchmarkConfig
    report: Mapping[str, Any]
    counts: Mapping[str, Sequence[Mapping[str, int]]]
    drop_reasons: Mapping[str, Sequence[Mapping[str, int]]]
    elapsed_s: float = field(compare=False)

    @property
    def report_sha256(self) -> str:
        return _digest(self.report)

    @property
    def denominators(self) -> dict[str, str]:
        result = dict(METRIC_DENOMINATORS)
        if self.config.scenario.peer is not None:
            result.update(
                offload_share="(v2i + v2v) / tasks",
                forward_share="forwarded / v2i (0 when there are no V2I decisions)",
            )
        return result

    def export_payload(self) -> dict[str, Any]:
        """A self-describing record. It contains no timing, host or user information."""

        return {
            "schema": EXPORT_SCHEMA,
            "evidence": EVIDENCE_LABEL,
            "scope": SCOPE_STATEMENT,
            "limitations": self.report["limitations"],
            "software": {"traffictwin": __version__, "model_version": MODEL_VERSION},
            "config": self.config.model_dump(mode="json"),
            "config_sha256": self.config.fingerprint(),
            "denominators": self.denominators,
            "counts": {name: [dict(row) for row in rows] for name, rows in self.counts.items()},
            "drop_reasons": {
                name: [dict(row) for row in rows] for name, rows in self.drop_reasons.items()
            },
            "report": self.report,
            "report_sha256": self.report_sha256,
        }

    def export_json(self) -> str:
        return json.dumps(self.export_payload(), indent=2, sort_keys=True, allow_nan=False) + "\n"

    def per_seed_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in self.report["policy_sets"]:
            for seed, summary, counts in zip(
                self.report["seeds"], item["per_seed"], self.counts[item["name"]], strict=True
            ):
                rows.append(
                    {
                        "policy_set": item["name"],
                        "vehicle": item["vehicle"],
                        "placement": item["placement"],
                        "scaling": item["scaling"],
                        "seed": seed,
                        **counts,
                        **{
                            key: summary.get(key)
                            for key in (
                                "on_time_rate",
                                "drop_rate",
                                "offload_share",
                                "forward_share",
                                "mean_latency_ms",
                                "p95_latency_ms",
                                "unit_seconds",
                            )
                        },
                    }
                )
        return rows

    def export_csv(self) -> str:
        buffer = io.StringIO()
        extra = ("v2i", "v2v") if self.config.scenario.peer is not None else ()
        writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS + extra, lineterminator="\n")
        writer.writeheader()
        for row in self.per_seed_rows():
            writer.writerow({key: "" if row[key] is None else repr_number(row[key]) for key in row})
        return buffer.getvalue()

    def export_markdown(self) -> str:
        lines = [
            benchmark_markdown(self.report).rstrip("\n"),
            "",
            "## Counts behind the rates",
            "",
            "Totals over all seeds. Rates in the tables above are means of per-seed rates.",
            "",
            "| Policy set | Tasks | On time | Late | Dropped | Unfinished | Offloaded "
            "| Forwarded |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, totals in self.totals().items():
            lines.append(
                f"| `{name}` | {totals['tasks']} | {totals['on_time']} "
                f"| {totals['completed_late']} | {totals['dropped']} | {totals['unfinished']} "
                f"| {totals['offloaded']} | {totals['forwarded']} |"
            )
        if (peer := self.config.scenario.peer) is not None:
            lines += [
                "",
                f"Peer range {peer.range_m} m and upload rate {peer.mbps} Mbps.",
                "Local decisions under peer-if-available are fallbacks.",
                "",
                "| Policy set | Local | V2I | V2V |",
                "| --- | ---: | ---: | ---: |",
            ]
            for name, totals in self.totals().items():
                lines.append(
                    f"| `{name}` | {totals['local']} | {totals['v2i']} | {totals['v2v']} |"
                )
        lines += [
            "",
            "## Scope and reproduction",
            "",
            SCOPE_STATEMENT,
            "",
            f"- Configuration SHA-256: `{self.config.fingerprint()}`",
            f"- Report SHA-256: `{self.report_sha256}`",
            f"- Scenario fingerprint: `{self.report['scenario']['fingerprint']}`",
            f"- Software: traffictwin {__version__}, {MODEL_VERSION}",
            "",
        ]
        return "\n".join(lines)

    def totals(self) -> dict[str, dict[str, int]]:
        totals: dict[str, dict[str, int]] = {}
        for name, rows in self.counts.items():
            merged: Counter[str] = Counter()
            for row in rows:
                merged.update(row)
            totals[name] = {key: int(merged[key]) for key in rows[0]} if rows else {}
        return totals


def repr_number(value: Any) -> str:  # noqa: ANN401 - CSV cell
    """Write floats with full precision so the CSV matches the JSON exactly."""

    if isinstance(value, float):
        return repr(value)
    return str(value)


def _digest(payload: Any) -> str:  # noqa: ANN401 - JSON-compatible payload
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


ProgressCallback = Callable[[int, int, str, int], None]


def execute_benchmark(
    config: BenchmarkConfig,
    *,
    progress: ProgressCallback | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> BenchmarkOutcome | BenchmarkFailure:
    """Run a validated configuration. Never raises for expected problems."""

    try:
        check_budget(config)
        scenario = build_scenario(config.scenario)
    except BenchmarkInputError as exc:
        return BenchmarkFailure(str(exc))
    except (ValueError, ValidationError) as exc:
        return BenchmarkFailure("The scenario settings could not be built.", str(exc))
    counts: dict[str, list[dict[str, int]]] = {item.name: [] for item in config.policy_sets}
    reasons: dict[str, list[dict[str, int]]] = {item.name: [] for item in config.policy_sets}
    total = config.run_count
    done = 0

    def record(policy_set: PolicySet, seed: int, result: RunResult) -> None:
        nonlocal done
        counts[policy_set.name].append(run_counts(result))
        reasons[policy_set.name].append(drop_reasons(result))
        done += 1
        if progress is not None:
            progress(done, total, policy_set.name, seed)

    started = clock()
    try:
        report = run_benchmark(
            scenario,
            [item.to_policy_set() for item in config.policy_sets],
            config.seeds,
            confidence=config.confidence,
            repetitions=config.repetitions,
            resampling_seed=config.resampling_seed,
            on_run=record,
        )
        # Round-trip through JSON so the stored report is exactly what is exported.
        report = json.loads(json.dumps(report, allow_nan=False))
    except ValueError as exc:
        return BenchmarkFailure(
            "The simulation could not complete this benchmark. A run with no tasks usually "
            "means the duration or arrival rate is too low.",
            str(exc),
        )
    except RuntimeError as exc:
        return BenchmarkFailure("The policy sets did not see identical workloads.", str(exc))
    for name, rows in counts.items():
        summaries = next(item for item in report["policy_sets"] if item["name"] == name)
        for row, summary in zip(rows, summaries["per_seed"], strict=True):
            if row["tasks"] != int(summary["tasks"]):
                return BenchmarkFailure(
                    "Internal check failed: the task counts and the report disagree.",
                    f"{name}: {row['tasks']} != {summary['tasks']}",
                )
    return BenchmarkOutcome(
        config=config,
        report=report,
        counts=counts,
        drop_reasons=reasons,
        elapsed_s=clock() - started,
    )


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of re-running an exported benchmark."""

    matches: bool
    expected_sha256: str
    actual_sha256: str
    differences: tuple[str, ...]
    software_note: str | None
    outcome: BenchmarkOutcome


MAX_EXPORT_BYTES = 20_000_000


def load_export(data: bytes) -> tuple[BenchmarkConfig, dict[str, Any]]:
    """Read a page export and return its configuration and full payload."""

    if len(data) > MAX_EXPORT_BYTES:
        raise BenchmarkInputError("the file is larger than a page export can be")
    try:
        # A repeated member name (also when escaped) would let two readers see different
        # values under the same digest, so it is refused at every level.
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
        # Reject non-finite numbers, unpaired surrogates and excessive nesting before
        # displaying any imported values or starting simulation.
        _digest(payload)
    except DuplicateKeyError as exc:
        raise BenchmarkInputError(
            f"the export repeats the member name {exc.name}; a page export never does"
        ) from exc
    except (ValueError, RecursionError, OverflowError) as exc:
        raise BenchmarkInputError(f"the file is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != EXPORT_SCHEMA:
        raise BenchmarkInputError(
            f"the file is not a Benchmarks page export (expected schema {EXPORT_SCHEMA})"
        )
    config_payload = payload.get("config")
    if not isinstance(config_payload, dict):
        raise BenchmarkInputError("the export has no configuration")
    config = parse_config(config_payload)
    if payload.get("config_sha256") != config.fingerprint():
        raise BenchmarkInputError(
            "the configuration does not match its recorded SHA-256; the file was edited"
        )
    report = payload.get("report")
    if not isinstance(report, dict) or payload.get("report_sha256") != _digest(report):
        raise BenchmarkInputError("the report does not match its recorded SHA-256")
    software = payload.get("software")
    if not isinstance(software, dict) or not all(
        isinstance(software.get(k), str) for k in ("traffictwin", "model_version")
    ):
        raise BenchmarkInputError("the export has invalid software metadata")
    if payload.get("evidence") != EVIDENCE_LABEL or payload.get("scope") != SCOPE_STATEMENT:
        raise BenchmarkInputError("the evidence label or simulation scope was changed")
    return config, payload


def _diff(expected: Any, actual: Any, path: str, out: list[str], limit: int = 20) -> None:  # noqa: ANN401
    if len(out) >= limit:
        return
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            if len(out) >= limit:
                return
            location = f"{path}.{key}" if path else key
            if key not in actual or key not in expected:
                out.append(
                    f"{location}: missing from " + ("export" if key not in expected else "re-run")
                )
            else:
                _diff(expected[key], actual[key], location, out)
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
            _diff(left, right, f"{path}[{index}]", out)
    elif _digest(expected) != _digest(actual):
        out.append(f"{path}: exported {expected!r}, now {actual!r}")


def verify_export(
    data: bytes, *, progress: ProgressCallback | None = None
) -> VerificationResult | BenchmarkFailure:
    """Re-run an exported configuration and compare the new report with the exported one."""

    try:
        config, payload = load_export(data)
    except BenchmarkInputError as exc:
        return BenchmarkFailure(str(exc))
    outcome = execute_benchmark(config, progress=progress)
    if isinstance(outcome, BenchmarkFailure):
        return outcome
    # Coverage includes the extra counts and interpretation fields displayed by
    # Studio, even though the engine's own digest covers only its report.
    expected = {k: v for k, v in payload.items() if k != "software"}
    actual = outcome.export_payload()
    del actual["software"]
    differences: list[str] = []
    _diff(expected, actual, "", differences)
    software = payload.get("software") or {}
    note = None
    if software.get("traffictwin") != __version__ or software.get("model_version") != MODEL_VERSION:
        note = (
            f"The export was made with traffictwin {software.get('traffictwin')!s} / "
            f"{software.get('model_version')!s}; this is traffictwin {__version__} / "
            f"{MODEL_VERSION}."
        )
    return VerificationResult(
        matches=_digest(expected) == _digest(actual),
        expected_sha256=str(payload["report_sha256"]),
        actual_sha256=outcome.report_sha256,
        differences=tuple(differences),
        software_note=note,
        outcome=outcome,
    )


def comparison_rows(outcome: BenchmarkOutcome, metric: str) -> list[dict[str, Any]]:
    """Paired comparisons with the baseline for one metric, in a table-friendly shape."""

    rows: list[dict[str, Any]] = []
    better_up = HIGHER_IS_BETTER[metric]
    for item in outcome.report["policy_sets"]:
        paired = (item["versus_baseline"] or {}).get(metric)
        if paired is None:
            continue
        interval = paired.get("interval")
        difference = paired.get("mean_difference")
        if interval is None:
            reading = paired.get("reason", "unavailable")
        elif interval[0] > 0 or interval[1] < 0:
            improved = (interval[0] > 0) == better_up
            reading = "better than baseline" if improved else "worse than baseline"
        else:
            reading = "interval includes zero"
        rows.append(
            {
                "Policy set": item["name"],
                "Pairs": paired.get("pairs"),
                "Mean difference": difference,
                "Interval low": interval[0] if interval else None,
                "Interval high": interval[1] if interval else None,
                "p-value": paired.get("p_value"),
                "Reading": reading,
                "Status": paired.get("status"),
            }
        )
    return rows


def summary_rows(outcome: BenchmarkOutcome) -> list[dict[str, Any]]:
    """One row per policy set: means over seeds plus total counts."""

    totals = outcome.totals()
    rows = []
    for item in outcome.report["policy_sets"]:
        mean = item["mean"]
        count = totals[item["name"]]
        rows.append(
            {
                "Policy set": item["name"],
                "Vehicle / placement / scaling": (
                    f"{item['vehicle']} / {item['placement']} / {item['scaling']}"
                ),
                "Baseline": item["name"] == outcome.report["baseline"],
                "Seeds": len(item["per_seed"]),
                "On-time rate": mean["on_time_rate"],
                "Drop rate": mean["drop_rate"],
                "Mean latency (ms)": mean["mean_latency_ms"],
                "P95 latency (ms)": mean["p95_latency_ms"],
                "Unit-seconds": mean["unit_seconds"],
                "Offload share": mean["offload_share"],
                "Forward share": mean["forward_share"],
                "Tasks (all seeds)": count["tasks"],
                "On time": count["on_time"],
                "Late": count["completed_late"],
                "Dropped": count["dropped"],
                "Unfinished": count["unfinished"],
                "Offloaded": count["offloaded"],
                "Forwarded": count["forwarded"],
                **(
                    {"Local": count["local"], "RSU (V2I)": count["v2i"], "Peer (V2V)": count["v2v"]}
                    if "v2v" in count
                    else {}
                ),
            }
        )
    return rows
