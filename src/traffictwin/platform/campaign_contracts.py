"""Neutral, evaluator-independent contracts for predeclared campaign artifacts.

The platform's what-if composer, scenario lifecycle and outcome predictor read
three kinds of campaign artifact: an approved design, an execution receipt and
an exploratory analysis. Those artifacts were historically produced by an
external evaluator adapter; this module owns the minimal strict schemas the
platform needs to *read and bind* them, without importing any evaluator,
runner, trace allowlist or checkpoint registry.

The wire format is deliberately unchanged (field names, enum values and
``method_version`` literals), so existing artifacts validate and keep their
canonical fingerprints. What is intentionally *not* reproduced here is any
evaluator-specific admission rule (for example a pinned trace allowlist): the
platform binds a design to the exact registered composer draft by digest, which
is the stronger platform-side guarantee. Nothing here executes, approves, or
analyses anything.
"""

from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from traffictwin.experiments.statistical_study import StatisticalStudy

CAMPAIGN_SCHEMA_VERSION: Literal["1.0"] = "1.0"
CAMPAIGN_METHOD_VERSION: Literal["vec-bounded-campaign-1.0"] = "vec-bounded-campaign-1.0"
CAMPAIGN_ANALYSIS_METHOD_VERSION: Literal["vec-campaign-analysis-1.0"] = "vec-campaign-analysis-1.0"

#: Hard ceiling on one campaign's cells. Larger designs must be partitioned
#: deliberately rather than expanded by accident.
MAX_CAMPAIGN_CELLS = 200

_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,60}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,199}$")
_TRACE_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,255}$")
_PLACEHOLDERS = frozenset({"tbd", "todo", "n/a", "na", "none", "unknown", "agent", "-", "_"})


class CampaignModel(BaseModel):
    """Strict finite base model with deterministic canonical fingerprints."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    def canonical_json(self) -> str:
        """Return deterministic canonical JSON."""

        return _canonical_json(self.model_dump(mode="json"))

    def fingerprint(self) -> str:
        """Return the SHA-256 fingerprint of the canonical JSON form."""

        return hashlib.sha256(self.canonical_json().encode()).hexdigest()


class CampaignPhase(StrEnum):
    """Which declared seed cohort a campaign consumes."""

    PILOT = "pilot"
    HELD_OUT = "held_out"


class CampaignFleet(StrEnum):
    """Closed fleet-preset vocabulary carried by campaign designs."""

    SYNTHETIC = "synthetic"
    UK_2030 = "uk2030"
    DE_2030 = "de2030"
    ID_2030 = "id2030"
    UK = "uk"
    DE = "de"
    ID = "id"


class CampaignPairingSeedSource(StrEnum):
    """Which request seed field supplies the paired-study ``random_seed``."""

    FLEET_SEED = "fleet_seed"
    EVALUATOR_SEED = "evaluator_seed"


class CampaignCellState(StrEnum):
    """Terminal state of one campaign cell."""

    ADMITTED = "admitted"
    REUSED = "reused"
    EXECUTION_FAILED = "execution_failed"
    ADMISSION_REFUSED = "admission_refused"
    SKIPPED_BUDGET = "skipped_budget"
    SKIPPED_HALTED = "skipped_halted"


class CampaignStatus(StrEnum):
    """Terminal state of one campaign invocation."""

    COMPLETED = "completed"
    HALTED_ON_FAILURE = "halted_on_failure"
    HALTED_ON_BUDGET = "halted_on_budget"
    REFUSED = "refused"


class CampaignApproval(CampaignModel):
    """Recorded human approval binding exact predeclaration bytes."""

    predeclaration_path: str = Field(min_length=1, max_length=1_000)
    predeclaration_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_by: str = Field(min_length=1, max_length=200)
    approved_role: str = Field(min_length=1, max_length=200)
    approved_at_utc: str = Field(min_length=1, max_length=64)
    held_out_authorised: bool = False

    @field_validator("approved_by", "approved_role")
    @classmethod
    def validate_person(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("approval identity must not be blank")
        if text.lower() in _PLACEHOLDERS:
            raise ValueError(
                "approval identity must name a real approver and role, not a placeholder"
            )
        return text


class CampaignArm(CampaignModel):
    """One named arm of the declared design."""

    label: str
    rsu_capacity_per_vehicle: float = Field(gt=0.0, le=1_000.0)

    @field_validator("label")
    @classmethod
    def validate_label(cls, value: str) -> str:
        if not _LABEL_RE.fullmatch(value):
            raise ValueError("arm labels must be 1-61 ASCII letters, numbers, '.', '_' or '-'")
        return value


class CampaignBudget(CampaignModel):
    """Declared execution bounds; exceeding one halts rather than continuing."""

    max_cells: int = Field(ge=1, le=MAX_CAMPAIGN_CELLS)
    max_total_output_bytes: int = Field(ge=1)
    halt_on_failure: bool = True


class CampaignDesign(CampaignModel):
    """One predeclared, approved run matrix varying one capacity control."""

    schema_version: Literal["1.0"] = CAMPAIGN_SCHEMA_VERSION
    method_version: Literal["vec-bounded-campaign-1.0"] = CAMPAIGN_METHOD_VERSION
    experiment_id: str
    research_question: str = Field(min_length=1, max_length=2_000)
    run_id_prefix: str
    phase: CampaignPhase
    approval: CampaignApproval
    trace_file: str = Field(min_length=1, max_length=256)
    trace_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    actor_id: str = Field(min_length=1, max_length=200)
    fleet: CampaignFleet
    evaluator_seed: int = Field(ge=0, le=2_147_483_647)
    max_steps: int = Field(ge=1, le=100_000)
    timeout_seconds: int = Field(ge=1, le=7_200)
    baseline_arm: CampaignArm
    variation_arms: list[CampaignArm] = Field(min_length=1, max_length=16)
    pairing_seed_source: CampaignPairingSeedSource
    fleet_seeds: list[int] = Field(min_length=3, max_length=64)
    primary_metric_key: str = Field(min_length=1, max_length=200)
    budget: CampaignBudget

    @field_validator("experiment_id", "actor_id")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not _IDENTIFIER_RE.fullmatch(value):
            raise ValueError("identifiers must be valid registry identifiers")
        return value

    @field_validator("trace_file")
    @classmethod
    def validate_trace_file(cls, value: str) -> str:
        if not _TRACE_FILE_RE.fullmatch(value) or ".." in value.split("/"):
            raise ValueError("trace_file must be a safe relative path")
        return value

    @field_validator("run_id_prefix")
    @classmethod
    def validate_prefix(cls, value: str) -> str:
        if not _LABEL_RE.fullmatch(value):
            raise ValueError("run_id_prefix must be 1-61 ASCII letters, numbers, '.', '_' or '-'")
        return value

    @field_validator("fleet_seeds")
    @classmethod
    def validate_seeds(cls, value: list[int]) -> list[int]:
        if any(seed < 0 or seed > 2_147_483_647 for seed in value):
            raise ValueError("fleet seeds must be non-negative 31-bit integers")
        if len(set(value)) != len(value):
            raise ValueError("fleet_seeds must not contain duplicates")
        return sorted(value)

    @model_validator(mode="after")
    def validate_design(self) -> CampaignDesign:
        labels = [self.baseline_arm.label, *(arm.label for arm in self.variation_arms)]
        if len(set(labels)) != len(labels):
            raise ValueError("arm labels must be unique")
        capacities = [
            self.baseline_arm.rsu_capacity_per_vehicle,
            *(arm.rsu_capacity_per_vehicle for arm in self.variation_arms),
        ]
        if len(set(capacities)) != len(capacities):
            raise ValueError("arm capacities must be distinct so arms are not duplicate cells")
        if self.phase is CampaignPhase.HELD_OUT and not self.approval.held_out_authorised:
            raise ValueError(
                "consuming reserved held-out seeds requires explicit held_out_authorised approval"
            )
        cells = len(labels) * len(self.fleet_seeds)
        if cells > self.budget.max_cells:
            raise ValueError(
                f"the declared design needs {cells} cells but the budget allows "
                f"{self.budget.max_cells}"
            )
        for label in labels:
            for seed in self.fleet_seeds:
                composed = self.cell_run_id(label, seed)
                if not _RUN_ID_RE.fullmatch(composed):
                    raise ValueError(f"composed run id is not admissible: {composed}")
        return self

    def cell_run_id(self, arm_label: str, fleet_seed: int) -> str:
        """Return the deterministic run id for one cell."""

        return f"{self.run_id_prefix}-{arm_label}-fs{fleet_seed}"

    def arms(self) -> list[CampaignArm]:
        """Return the baseline arm followed by declared variation arms."""

        return [self.baseline_arm, *self.variation_arms]


class CampaignCell(CampaignModel):
    """Deterministic outcome of one declared cell."""

    arm_label: str
    fleet_seed: int = Field(ge=0)
    run_id: str = Field(min_length=1, max_length=200)
    request_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: CampaignCellState
    output_directory_name: str = Field(min_length=1, max_length=200)
    elapsed_seconds: float | None = Field(default=None, ge=0)
    output_bytes: int | None = Field(default=None, ge=0)
    receipt_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    registry_run_id: str | None = Field(default=None, min_length=1, max_length=200)
    admission_stable_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    detail: str = Field(min_length=1, max_length=2_000)

    @model_validator(mode="after")
    def validate_state(self) -> CampaignCell:
        admitted = self.state in {CampaignCellState.ADMITTED, CampaignCellState.REUSED}
        if admitted:
            if self.receipt_fingerprint is None or self.registry_run_id is None:
                raise ValueError("an admitted cell requires receipt and registry evidence")
            if self.admission_stable_fingerprint is None:
                raise ValueError("an admitted cell requires its admission fingerprint")
        elif self.registry_run_id is not None or self.admission_stable_fingerprint is not None:
            raise ValueError("only an admitted cell may carry registry admission evidence")
        return self


class CampaignReceipt(CampaignModel):
    """Complete typed evidence for one campaign invocation."""

    schema_version: Literal["1.0"] = CAMPAIGN_SCHEMA_VERSION
    method_version: Literal["vec-bounded-campaign-1.0"] = CAMPAIGN_METHOD_VERSION
    status: CampaignStatus
    design_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    experiment_id: str
    phase: CampaignPhase
    approval: CampaignApproval
    predeclaration_verified_unchanged: bool
    experiment_registered: bool
    cells: list[CampaignCell]
    planned_cell_count: int = Field(ge=1)
    admitted_cell_count: int = Field(ge=0)
    reused_cell_count: int = Field(ge=0)
    failed_cell_count: int = Field(ge=0)
    skipped_cell_count: int = Field(ge=0)
    total_output_bytes: int = Field(ge=0)
    total_elapsed_seconds: float = Field(ge=0)
    started_at_utc: str
    finished_at_utc: str
    background_execution: Literal[False] = False
    concurrent_execution: Literal[False] = False
    scientific_conclusion_recorded: Literal[False] = False
    findings: list[str] = Field(default_factory=list, max_length=64)
    limitations: list[str] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def validate_counts(self) -> CampaignReceipt:
        if len(self.cells) != self.planned_cell_count:
            raise ValueError("every planned cell must have a recorded outcome")
        states = [cell.state for cell in self.cells]
        if states.count(CampaignCellState.ADMITTED) != self.admitted_cell_count:
            raise ValueError("admitted cell count does not match the recorded cells")
        if states.count(CampaignCellState.REUSED) != self.reused_cell_count:
            raise ValueError("reused cell count does not match the recorded cells")
        failed = states.count(CampaignCellState.EXECUTION_FAILED) + states.count(
            CampaignCellState.ADMISSION_REFUSED
        )
        if failed != self.failed_cell_count:
            raise ValueError("failed cell count does not match the recorded cells")
        skipped = states.count(CampaignCellState.SKIPPED_BUDGET) + states.count(
            CampaignCellState.SKIPPED_HALTED
        )
        if skipped != self.skipped_cell_count:
            raise ValueError("skipped cell count does not match the recorded cells")
        if self.status is CampaignStatus.COMPLETED and self.failed_cell_count:
            raise ValueError("a completed campaign cannot contain failed cells")
        if self.status is CampaignStatus.REFUSED and any(
            state in {CampaignCellState.ADMITTED, CampaignCellState.REUSED} for state in states
        ):
            raise ValueError("a refused campaign cannot have admitted any cell")
        return self


class ArmDescriptives(CampaignModel):
    """Per-arm descriptive values for one metric, listed per seed."""

    arm_label: str
    metric_key: str
    seed_values: dict[str, float]
    mean: float
    minimum: float
    maximum: float


class CampaignComparison(CampaignModel):
    """One predeclared variation-versus-baseline paired-study evaluation."""

    variation_label: str
    study_status: str
    admitted_pair_count: int = Field(ge=0)
    mean_paired_difference: float | None = None
    bootstrap_lower: float | None = None
    bootstrap_upper: float | None = None
    randomisation_p_value: float | None = None
    study: StatisticalStudy


class CampaignAnalysis(CampaignModel):
    """Deterministic exploratory analysis artifact for one campaign."""

    schema_version: Literal["1.0"] = "1.0"
    method_version: Literal["vec-campaign-analysis-1.0"] = CAMPAIGN_ANALYSIS_METHOD_VERSION
    experiment_id: str
    design_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    campaign_status: str
    primary_metric_key: str
    baseline_label: str
    admitted_collection_count: int = Field(ge=0)
    comparisons: list[CampaignComparison] = Field(min_length=1)
    primary_descriptives: list[ArmDescriptives] = Field(min_length=1)
    secondary_descriptives: list[ArmDescriptives] = Field(default_factory=list)
    generated_at_utc: str
    research_status: Literal["owner_approved_candidate"] = "owner_approved_candidate"
    confirmatory: Literal[False] = False
    significance_claimed: Literal[False] = False
    limitations: list[str] = Field(min_length=1, max_length=16)


def _canonical_json(payload: object) -> str:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
