"""Frozen design for studies using local trajectories, sites and actual time windows."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traffictwin.env.model import Outage, Rsu
from traffictwin.env.study_plan import MAX_TRACES, Age, Seed, StudyPlan, Variant
from traffictwin.urban.inference import TraceContext, validate_design
from traffictwin.urban.spatial import Grid
from traffictwin.urban.tables import Demand, Site


class _Input(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True
    )


class Settings(_Input):
    """Every trace has an explicit context, identified by its order in the protocol."""

    format: Literal["traffictwin.urban.settings.v1"] = "traffictwin.urban.settings.v1"
    contexts: tuple[TraceContext, ...] = Field(min_length=1, max_length=MAX_TRACES)
    weights: dict[str, float] = Field(min_length=1, max_length=MAX_TRACES)
    time_zone: str = Field(default="UTC", min_length=1, max_length=100)
    duration_s: int = Field(ge=10, le=3600)
    bin_s: int = Field(ge=1, le=3600)
    grid: Grid | None = None
    rate: float = Field(ge=0.001, le=2)
    seeds_per_trace: int = Field(default=2, ge=1, le=40)
    first_seed: Seed = 1
    ages_ms: tuple[Age, ...] = Field(default=(0,), min_length=1, max_length=10)
    policies: tuple[Literal["ingress", "least-loaded", "power-of-two", "random"], ...] = Field(
        default=("ingress", "least-loaded"), min_length=2, max_length=4
    )
    variants: tuple[Variant, ...] = Field(default=("independent",), min_length=1, max_length=4)
    outages: tuple[Outage, ...] = Field(default=(), max_length=32)
    repetitions: int = Field(default=2000, ge=1000, le=20_000)
    resampling_seed: Seed = 202612

    @model_validator(mode="after")
    def _validate(self) -> Self:
        validate_design(self.contexts, self.weights)
        if self.duration_s % self.bin_s:
            raise ValueError("Use equal complete bins within the study window")
        try:
            ZoneInfo(self.time_zone)
        except (ValueError, OSError, ZoneInfoNotFoundError):
            raise ValueError("Use a known IANA time zone or UTC") from None
        return self

    def local_date(self, start_utc: str) -> str:
        if not start_utc.endswith("Z"):
            raise ValueError("Specify the trace start as a UTC instant with a Z suffix")
        try:
            return (
                datetime.fromisoformat(start_utc)
                .astimezone(ZoneInfo(self.time_zone))
                .date()
                .isoformat()
            )
        except (OverflowError, ValueError):
            raise ValueError("Start instant cannot be represented in the study time zone") from None


class RunPlan(StudyPlan):
    """Adapter for the paired engine. Only imported trajectories have longer horizons."""

    duration_s: int = Field(ge=10, le=3600)
    rate: float = Field(ge=0.001, le=2)
    roadside: tuple[Rsu, ...] = Field(min_length=1, max_length=64)

    def rsus(self) -> tuple[Rsu, ...]:
        return self.roadside


class Design(_Input):
    """A data-only definition. No file names or executable policy references."""

    settings: Settings
    sites: tuple[Site, ...] = Field(min_length=1, max_length=64)
    classes: tuple[Demand, ...] = Field(min_length=1, max_length=16)
    polygons: dict[str, Any] | None

    @model_validator(mode="after")
    def _validate(self) -> Self:
        if (self.settings.grid is None) == (self.polygons is None):
            raise ValueError("Supply a metric grid or one GeoJSON polygon collection")
        if len({s.rsu_id for s in self.sites}) != len(self.sites):
            raise ValueError("Duplicate site identifier")
        if len({c.name for c in self.classes}) != len(self.classes):
            raise ValueError("Duplicate task class")
        if not math.isclose(
            math.fsum(c.weight for c in self.classes), 1.0, rel_tol=0, abs_tol=1e-10
        ):
            raise ValueError("Task class weights must sum to one")
        return self

    def run_plan(self) -> RunPlan:
        settings = self.settings
        return RunPlan(
            sites=tuple((site.x_m, site.y_m) for site in self.sites),
            roadside=tuple(site.as_rsu() for site in self.sites),
            mobility_seeds=(),
            duration_s=settings.duration_s,
            rate=settings.rate,
            first_seed=settings.first_seed,
            seeds_per_trace=settings.seeds_per_trace,
            ages_ms=settings.ages_ms,
            policies=settings.policies,
            variants=settings.variants,
            outages=settings.outages,
            repetitions=settings.repetitions,
            resampling_seed=settings.resampling_seed,
        )
