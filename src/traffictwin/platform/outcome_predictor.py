"""Small deterministic example curve for the What-If Composer.

Each synthetic trace gives offered tasks in successive one-tick windows.
Unused service expires each tick. The two example actors allocate either
all or three quarters of nominal capacity. Nothing is run or measured.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from itertools import pairwise
from types import MappingProxyType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FLEET_PRESET = "synthetic"
FLEET_SIZE = 8
FULL_ACTOR = "full-service"
BASELINE_ACTOR = "reserve-quarter"
TRACE_DEMAND = MappingProxyType(
    {
        "steady": (8, 8, 8, 8, 8, 8),
        "burst": (4, 4, 16, 16, 4, 4),
        "ramp": (2, 4, 6, 8, 12, 16),
    }
)
CAPACITIES = (0.25, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0)
PRIMARY_METRIC: Literal["synthetic.served_fraction"] = "synthetic.served_fraction"


class PredictorModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class VecScenario(PredictorModel):
    trace: str
    capacity: float
    actor: str
    fleet_preset: str = FLEET_PRESET
    fleet_size: int | None = None


class Curve(PredictorModel):
    trace: str
    demand: tuple[int, ...]
    actor: str
    service_share: float
    fractions: tuple[float, ...]


class LoadedFit(PredictorModel):
    method: Literal["synthetic-linear-1"] = "synthetic-linear-1"
    fleet_size: int
    capacities: tuple[float, ...]
    curves: tuple[Curve, ...]

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class PredictionRecord(PredictorModel):
    scenario: VecScenario
    fit_digest: str
    synthetic: Literal[True] = True
    evidence: Literal[False] = False
    metric: Literal["synthetic.served_fraction"] = PRIMARY_METRIC
    point: float = Field(ge=0, le=1)
    offered_tasks: int
    capacity_bracket: tuple[float, float]


class PredictionRefusal(PredictorModel):
    code: str
    detail: str
    fit_digest: str
    synthetic: Literal[True] = True
    evidence: Literal[False] = False


def trace_json(trace: str) -> str:
    """Exact UTF-8 content of the virtual trace named in a draft."""
    return json.dumps({"trace": trace, "offered": TRACE_DEMAND[trace]}, sort_keys=True)


@lru_cache(maxsize=1)
def load_outcome_predictor_fit() -> LoadedFit:
    """Build only from the fixed first-party inputs. No artifact import path."""
    curves = []
    for trace, demand in TRACE_DEMAND.items():
        for actor, share in ((FULL_ACTOR, 1.0), (BASELINE_ACTOR, 0.75)):
            fractions = tuple(
                sum(min(tasks, capacity * FLEET_SIZE * share) for tasks in demand) / sum(demand)
                for capacity in CAPACITIES
            )
            curves.append(
                Curve(
                    trace=trace,
                    demand=demand,
                    actor=actor,
                    service_share=share,
                    fractions=fractions,
                )
            )
    return LoadedFit(fleet_size=FLEET_SIZE, capacities=CAPACITIES, curves=tuple(curves))


def predict(scenario: VecScenario, loaded: LoadedFit) -> PredictionRecord | PredictionRefusal:
    """Interpolate within one curve only, without extrapolation or statistical claims."""
    if loaded != load_outcome_predictor_fit():
        raise ValueError("Only the built-in synthetic fit is supported")

    def refuse(code: str, detail: str) -> PredictionRefusal:
        return PredictionRefusal(code=code, detail=detail, fit_digest=loaded.digest)

    if scenario.trace not in TRACE_DEMAND:
        return refuse("UNKNOWN_TRACE", "Select a built-in synthetic trace.")
    if scenario.actor not in (FULL_ACTOR, BASELINE_ACTOR):
        return refuse("UNKNOWN_ACTOR", "Select a synthetic service policy.")
    if scenario.fleet_preset != FLEET_PRESET or scenario.fleet_size not in (None, FLEET_SIZE):
        return refuse("UNSUPPORTED_FLEET", f"The synthetic fleet has {FLEET_SIZE} vehicles.")
    curve = next(c for c in loaded.curves if (c.trace, c.actor) == (scenario.trace, scenario.actor))
    for i, (low, high) in enumerate(pairwise(loaded.capacities)):
        if low <= scenario.capacity <= high:
            weight = (scenario.capacity - low) / (high - low)
            left, right = curve.fractions[i : i + 2]
            return PredictionRecord(
                scenario=scenario,
                fit_digest=loaded.digest,
                point=left + weight * (right - left),
                offered_tasks=sum(curve.demand),
                capacity_bracket=(low, high),
            )
    return refuse(
        "OUTSIDE_CAPACITY_RANGE",
        f"Synthetic capacity must be between {CAPACITIES[0]} and {CAPACITIES[-1]}.",
    )
