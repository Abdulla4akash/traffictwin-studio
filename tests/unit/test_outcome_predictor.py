"""Embedded synthetic curves, interpolation and fail-closed boundaries."""

import math
from pathlib import Path

import pytest

from traffictwin.platform.outcome_predictor import (
    BASELINE_ACTOR,
    FULL_ACTOR,
    TRACE_DEMAND,
    PredictionRecord,
    PredictionRefusal,
    VecScenario,
    load_outcome_predictor_fit,
    predict,
)


def test_fit_rebuilds_outside_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fit = load_outcome_predictor_fit()
    monkeypatch.chdir(tmp_path)
    load_outcome_predictor_fit.cache_clear()
    assert load_outcome_predictor_fit().digest == fit.digest
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError, match="built-in"):
        predict(
            VecScenario(trace="steady", actor=FULL_ACTOR, capacity=1.0),
            fit.model_copy(update={"curves": ()}),
        )


@pytest.mark.parametrize("trace", TRACE_DEMAND)
@pytest.mark.parametrize("actor", [BASELINE_ACTOR, FULL_ACTOR])
def test_bounded_monotone_curves(trace: str, actor: str) -> None:
    fit = load_outcome_predictor_fit()
    previous = 0.0
    for step in range(1, 13):
        outcome = predict(VecScenario(trace=trace, capacity=step / 4, actor=actor), fit)
        assert isinstance(outcome, PredictionRecord)
        assert outcome.synthetic and not outcome.evidence
        assert outcome.fit_digest == fit.digest
        assert previous <= outcome.point <= 1
        assert outcome.offered_tasks == sum(TRACE_DEMAND[trace])
        previous = outcome.point


@pytest.mark.parametrize(
    ("trace", "actor", "fraction"),
    [
        ("steady", FULL_ACTOR, 0.75),
        ("steady", BASELINE_ACTOR, 0.5625),
        ("burst", FULL_ACTOR, 28 / 48),
    ],
)
def test_midpoint_interpolation(trace: str, actor: str, fraction: float) -> None:
    outcome = predict(
        VecScenario(trace=trace, capacity=0.75, actor=actor), load_outcome_predictor_fit()
    )
    assert isinstance(outcome, PredictionRecord)
    assert outcome.capacity_bracket == (0.5, 1.0)
    assert outcome.point == pytest.approx(fraction)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("capacity", 0.24, "OUTSIDE_CAPACITY_RANGE"),
        ("capacity", 3.01, "OUTSIDE_CAPACITY_RANGE"),
        ("trace", "outside", "UNKNOWN_TRACE"),
        ("actor", "outside", "UNKNOWN_ACTOR"),
        ("fleet_preset", "outside", "UNSUPPORTED_FLEET"),
        ("fleet_size", 9, "UNSUPPORTED_FLEET"),
    ],
)
def test_refusals(field: str, value: object, code: str) -> None:
    scenario = VecScenario(trace="burst", actor=FULL_ACTOR, capacity=1.0)
    outcome = predict(scenario.model_copy(update={field: value}), load_outcome_predictor_fit())
    assert isinstance(outcome, PredictionRefusal)
    assert outcome.code == code and not outcome.evidence


@pytest.mark.parametrize("value", [math.inf, math.nan])
def test_nonfinite_inputs_rejected(value: float) -> None:
    with pytest.raises(ValueError):
        VecScenario(trace="steady", actor=FULL_ACTOR, capacity=value)
