"""Small synthetic fixtures for the optional benchmark card and function policies."""

from __future__ import annotations

import hashlib
import json
from statistics import NormalDist
from typing import Any

import pytest

from traffictwin import __version__, env
from traffictwin.env import bench
from traffictwin.env.analysis import _t_critical
from traffictwin.env.policies import Ingress
from traffictwin.experiments.equivalence_testing import _student_t_quantile
from traffictwin.experiments.power_analysis import _two_sided_normal_power

SCENARIO = env.Scenario(
    name="fixture",
    description="One request",
    duration_s=1,
    mobility=env.MobilityTrace("fixture", 1_000_000, {"v": (0,)}, {"v": (0.0,)}, {"v": (0.0,)}),
    rsus=(
        env.Rsu(
            rsu_id="r",
            x_m=0,
            y_m=0,
            units=1,
            max_units=1,
            unit_speed_mcycles_s=1000,
            waiting_spaces=1,
        ),
    ),
    explicit_tasks=(
        env.ExplicitTask(
            task_id="t", vehicle_id="v", arrival_us=1, deadline_us=500000, cycles=100, size_bytes=1
        ),
    ),
)


def _place(request: env.PlacementRequest) -> str:
    return request.ingress


def test_function_policies_and_factory_compatibility() -> None:
    calls = []

    def vehicle(view: env.VehicleView) -> str:
        calls.append("vehicle")
        return view.links[0].rsu_id

    def scale(time_us: int, state: tuple[env.RsuState, ...]) -> None:
        calls.append("scale")

    item = env.PolicySet("fn", vehicle, _place, scale)
    run = env.run_policy_set(SCENARIO, item, 1)
    assert sorted(calls) == ["scale", "vehicle"]
    assert run.policies["placement"] == f"{__name__}:_place"
    assert tuple(run.policies.values()) == item.labels()
    assert "0x" not in str(item.labels())
    for spec in (Ingress, lambda: Ingress(), f"{__name__}:_place"):
        other = env.PolicySet("other", placement=spec)
        assert env.run_policy_set(SCENARIO, other, 1).outcomes == run.outcomes
        assert "0x" not in str(other.labels())

    def broken() -> Ingress:
        raise TypeError("factory body")

    with pytest.raises(TypeError, match="factory body"):
        env.run_policy_set(SCENARIO, env.PolicySet("broken", placement=broken), 1)
    with pytest.raises(ValueError, match="signature"):
        env.run_policy_set(SCENARIO, env.PolicySet("bad", scaling=_place), 1)


@pytest.fixture
def samples(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[float | None]]:
    series: dict[str, list[float | None]] = {
        "base": [0.25, 0.375, 0.5],
        "z": [0.25, 0.5, 0.75],
        "a": [0.25, 0.5, 0.75],
    }

    def run(scenario: env.Scenario, item: env.PolicySet, seed: int) -> env.RunResult:
        value = series[item.name][seed]
        summary = dict.fromkeys((*bench.METRICS, "offload_share", "forward_share"), value)
        summary["tasks"] = float(8 * (seed + 1))
        return env.RunResult(scenario, seed, {}, (), (), 0.0, summary)

    monkeypatch.setattr(bench, "run_policy_set", run)
    return series


def _report(
    seeds: tuple[int, ...] = (2, 0, 1),
    *,
    rank_metric: str | None = None,
    resampling_seed: int = 20260720,
    equivalence_margin: float | None = None,
    power_effect: float | None = None,
    target_power: float = 0.8,
    repetitions: int = 1000,
) -> dict[str, Any]:
    return env.run_benchmark(
        SCENARIO,
        [env.PolicySet(name) for name in ("base", "z", "a")],
        seeds,
        repetitions=repetitions,
        rank_metric=rank_metric,
        resampling_seed=resampling_seed,
        equivalence_margin=equivalence_margin,
        power_effect=power_effect,
        target_power=target_power,
    )


def test_card_opt_in_hashes_and_matched_ranking(samples: dict[str, list[float | None]]) -> None:
    original = _report()
    assert "result_card" not in original
    report = _report(rank_metric="on_time_rate")
    assert report == _report(rank_metric="on_time_rate")
    card = report.pop("result_card")
    assert report == original
    canonical = json.dumps(original, sort_keys=True, separators=(",", ":")).encode()
    assert card["report_without_card_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert card["scenario_sha256"] == SCENARIO.fingerprint()
    assert card["model_version"] == env.MODEL_VERSION and card["traffictwin_version"] == __version__
    assert card["seeds"] == [2, 0, 1] and card["complete_seeds"] == 3
    assert card["direction"] == "higher"
    assert [(r["name"], r["rank"]) for r in card["ranking"]] == [("a", 1), ("z", 1), ("base", 3)]
    assert "versus_baseline" not in card
    for metric in bench.LOWER_IS_BETTER:
        card = _report(rank_metric=metric)["result_card"]
        assert card["direction"] == "lower" and card["ranking"][0]["name"] == "base"


@pytest.mark.parametrize("df", [2, 3, 4, 5, 16, 99, 998, 999])
def test_tost_critical_matches_studio(df: int) -> None:
    assert _t_critical(df) == pytest.approx(_student_t_quantile(0.95, df), abs=1e-10)


def test_paired_equivalence_and_planning(samples: dict[str, list[float | None]]) -> None:
    def compare(margin: float, effect: float) -> dict[str, Any]:
        card = _report(rank_metric="on_time_rate", equivalence_margin=margin, power_effect=effect)[
            "result_card"
        ]
        return dict(card["versus_baseline"]["z"])

    row = compare(0.4, 0.0625)
    assert row["mean_difference"] == row["paired_sd"] == 0.125
    assert row["pairs"] == 3 and row["equivalence"]["demonstrated"]
    assert not compare(0.3, 0.0625)["equivalence"]["demonstrated"]
    normal = NormalDist()
    n = row["power"]["required_pairs"]
    assert _two_sided_normal_power(n, 0.5, normal.inv_cdf(0.975), normal) >= 0.8
    assert _two_sided_normal_power(n - 1, 0.5, normal.inv_cdf(0.975), normal) < 0.8
    assert compare(0.4, 1e-8)["power"] == {"status": "exceeds_limit", "required_pairs": None}
    samples["z"] = samples["base"]
    assert compare(0.4, 0.1)["status"] == "zero_variance"


def test_incomplete_pairs_are_never_imputed(samples: dict[str, list[float | None]]) -> None:
    samples["a"][1] = None
    card = _report(rank_metric="mean_latency_ms", power_effect=1)["result_card"]
    assert card["complete_seeds"] == 2 and card["missing_seeds"]["a"] == [1]
    assert card["ranking_status"] == "missing_data" and not card["ranking"]
    assert card["versus_baseline"]["a"] == {
        "status": "missing_data",
        "pairs": 2,
        "missing_pairs": 1,
    }
    assert card["versus_baseline"]["z"]["pairs"] == 3
    few = _report((2, 0), rank_metric="mean_latency_ms", equivalence_margin=1)["result_card"]
    assert few["versus_baseline"]["z"]["status"] == "too_few_seeds"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"seeds": (1, 1)},
        {"seeds": (True,)},
        {"seeds": (1.5,)},
        {"seeds": (-1,)},
        {"resampling_seed": True},
        {"resampling_seed": 2**63},
        {"repetitions": 100_001},
        {"rank_metric": "drop_rate", "seeds": range(1001)},
        {"rank_metric": "tasks"},
        {"power_effect": 0.1},
        {"target_power": 0.9},
        {"rank_metric": "drop_rate", "power_effect": 1.01},
        {"rank_metric": "drop_rate", "equivalence_margin": float("nan")},
        {"rank_metric": "unit_seconds", "power_effect": float("inf")},
        {"rank_metric": "unit_seconds", "equivalence_margin": 0},
        {"rank_metric": "unit_seconds", "power_effect": True},
        {"rank_metric": "unit_seconds", "power_effect": 1, "target_power": 1},
    ],
)
def test_validation_precedes_simulation(
    kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench, "run_policy_set", lambda *args: pytest.fail("unexpected simulation"))
    with pytest.raises(ValueError):
        _report(**kwargs)


def test_stable_bootstrap_endpoints() -> None:
    # Sequential summation gives -0.04000000000000001 and 0.30999999999999994.
    assert bench.bootstrap_interval(
        [0.1, -0.2, 0.3, 0.05, 0.4], confidence=0.95, repetitions=1000, seed=42
    ) == (-0.04, 0.31)
