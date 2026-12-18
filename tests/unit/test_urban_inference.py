from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from traffictwin.env.bench import bootstrap_interval, sign_flip_p_value
from traffictwin.env.study_stats import holm
from traffictwin.urban.inference import (
    EFFECT_COLUMNS,
    TRACE_MEAN_COLUMNS,
    TraceContext,
    blocked_effects,
    validate_design,
)

Rates = Callable[[int, int, str, str], tuple[int, int]]
REPS = 400
OFFERED = 100


def ctx(day: str, block: str, period: str = "am", day_type: str = "weekday") -> TraceContext:
    return TraceContext(recorded_date=day, day_type=day_type, period=period, block_id=block)


def flat(effect_by_trace: dict[int, float], zones: Sequence[str] = ("z1",)) -> Rates:
    """Baseline 30% on time everywhere; ``alt`` adds the trace effect in every zone."""

    def rates(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        shift = effect_by_trace[trace] if policy == "alt" else 0.0
        return OFFERED, round(OFFERED * (0.3 + shift))

    return rates


def grid(
    traces: int,
    rates: Rates,
    *,
    seeds: Sequence[int] = (1, 2),
    zones: Sequence[str] = ("z1",),
    policies: Sequence[str] = ("base", "alt"),
    conditions: Sequence[tuple[int, str, bool]] = ((0, "v", False),),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Complete run grid with each zone split over two bins and two ingress RSUs."""
    runs: list[dict[str, Any]] = []
    cells: list[dict[str, Any]] = []
    for trace in range(1, traces + 1):
        for seed in seeds:
            for policy in policies:
                for age, variant, outage in conditions:
                    key = {
                        "trace": trace,
                        "seed": seed,
                        "policy": policy,
                        "age_ms": age,
                        "variant": variant,
                        "outage": outage,
                    }
                    offered_total = on_time_total = 0
                    for zone in zones:
                        offered, on_time = rates(trace, seed, policy, zone)
                        offered_total += offered
                        on_time_total += on_time
                        early_offered, early_on = offered // 2, on_time // 2
                        for start, ingress, o, t in (
                            (0, "rsu-a" if offered else "", early_offered, early_on),
                            (60_000_000, "rsu-b", offered - early_offered, on_time - early_on),
                        ):
                            cells.append(
                                {
                                    **key,
                                    "zone_id": zone,
                                    "bin_start_us": start,
                                    "ingress": ingress,
                                    "offered": o,
                                    "on_time": t,
                                }
                            )
                    runs.append({**key, "offered": offered_total, "on_time": on_time_total})
    return runs, cells


def run(
    runs: list[dict[str, Any]],
    cells: list[dict[str, Any]],
    contexts: Sequence[TraceContext],
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    return blocked_effects(
        runs,
        cells,
        contexts=contexts,
        weights=weights or {"weekday/am": 1.0},
        baseline="base",
        repetitions=REPS,
        seed=5,
    )


def row(
    result: dict[str, Any],
    scope: str = "overall",
    zone: str = "",
    stratum: str = "",
    policy: str = "alt",
) -> dict[str, Any]:
    key = (scope, zone, stratum, policy)
    matches = [
        r for r in result["effects"] if (r["scope"], r["zone_id"], r["stratum"], r["policy"]) == key
    ]
    assert len(matches) == 1
    found: dict[str, Any] = matches[0]
    return found


# ---------------------------------------------------------------- contexts and design


def test_trace_context_is_strict_frozen_and_hides_inputs() -> None:
    context = ctx("2026-03-02", "wk10")
    assert context.stratum == "weekday/am"
    with pytest.raises(ValidationError):
        context.block_id = "other"  # type: ignore[misc]
    with pytest.raises(ValidationError, match="block_id"):  # missing covariate
        TraceContext(recorded_date="2026-03-02", day_type="weekday", period="am")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        TraceContext(
            recorded_date="2026-03-02", day_type="weekday", period="am", block_id="b", vehicle="x"
        )  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        TraceContext(recorded_date="2026-03-02", day_type="weekday", period=7, block_id="b")  # type: ignore[arg-type]
    for bad in ("2026-02-30", "2026-3-2", "20260302", "2026-03-02T08:00", "２０２６-03-02"):
        with pytest.raises(ValidationError) as error:
            ctx(bad, "b")
        assert bad not in str(error.value)
    for bad in ("a/b", "", "_x", "é", "x" * 65, "a b"):
        with pytest.raises(ValidationError):
            ctx("2026-03-02", bad)
    assert isinstance(ValidationError, type) and issubclass(ValidationError, ValueError)


def test_validate_design_requires_exact_positive_weights_summing_to_one() -> None:
    contexts = [ctx("2026-03-02", "d1", "am"), ctx("2026-03-02", "d1", "pm")]
    validate_design(contexts, {"weekday/am": 0.25, "weekday/pm": 0.75})
    validate_design(contexts[:1], {"weekday/am": 1})
    with pytest.raises(ValueError):
        validate_design(contexts[:1], {"weekday/am": 1 + 1e-10})
    bad: list[dict[str, Any]] = [
        {"weekday/am": 1.0},
        {"weekday/am": 0.5, "weekday/pm": 0.25, "weekend/am": 0.25},
        {"weekday/am": 0.5, "weekday/pm": 0.6},
        {"weekday/am": 0.0, "weekday/pm": 1.0},
        {"weekday/am": -0.5, "weekday/pm": 1.5},
        {"weekday/am": True, "weekday/pm": 0.0},
        {"weekday/am": float("nan"), "weekday/pm": 0.5},
        {"weekday/am": "0.5", "weekday/pm": 0.5},
    ]
    for weights in bad:
        with pytest.raises(ValueError):
            validate_design(contexts, weights)
    with pytest.raises(ValueError, match="sum to 1"):
        validate_design(contexts[:1], {"weekday/am": 0.5})
    with pytest.raises(ValueError):
        validate_design([], {})
    with pytest.raises(ValueError):
        validate_design([{"recorded_date": "2026-03-02"}], {"weekday/am": 1.0})  # type: ignore[list-item]


def test_one_date_cannot_be_two_independent_blocks() -> None:
    weights = {"weekday/am": 0.5, "weekday/pm": 0.5}
    with pytest.raises(ValueError, match="two independent blocks") as error:
        validate_design([ctx("2026-03-02", "a", "am"), ctx("2026-03-02", "b", "pm")], weights)
    assert "2026-03-02" not in str(error.value)
    # One block spanning several dates and strata is fine.
    validate_design([ctx("2026-03-02", "wk", "am"), ctx("2026-03-03", "wk", "pm")], weights)


# ---------------------------------------------------------------- pseudo-replication


def test_six_windows_in_one_block_report_no_interval() -> None:
    contexts = [ctx("2026-03-02", "only") for _ in range(6)]
    runs, cells = grid(6, flat(dict.fromkeys(range(1, 7), 0.1)))
    result = run(runs, cells, contexts)

    for stratum in ("", "weekday/am"):
        effect = row(result, stratum=stratum)
        assert effect["mean"] == pytest.approx(0.1)
        assert effect["n_units"] == 1
        assert effect["status"] == "too_few_blocks"
        assert effect["lower"] is effect["upper"] is effect["p_value"] is None
        assert effect["holm_p_value"] is None
    assert len([r for r in result["trace_means"] if r["scope"] == "overall"]) == 6


def test_blocks_not_traces_are_the_units() -> None:
    # Ten traces in two blocks: still mean only.
    contexts = [ctx(f"2026-03-0{1 + i // 5}", f"b{i // 5}") for i in range(10)]
    runs, cells = grid(10, flat(dict.fromkeys(range(1, 11), 0.2)))
    assert row(run(runs, cells, contexts))["status"] == "too_few_blocks"

    # Three blocks with 1, 2 and 3 traces: inference uses equal-weight block means.
    blocks = ["b1", "b2", "b2", "b3", "b3", "b3"]
    contexts = [ctx(f"2026-03-0{i + 1}", block) for i, block in enumerate(blocks)]
    effects = {1: 0.3, 2: 0.1, 3: 0.2, 4: -0.1, 5: 0.0, 6: 0.04}
    runs, cells = grid(6, flat(effects))
    effect = row(run(runs, cells, contexts))
    block_means = [0.3, 0.15, -0.02]
    assert effect["status"] == "available" and effect["n_units"] == 3
    assert effect["mean"] == pytest.approx(sum(block_means) / 3)
    assert effect["mean"] != pytest.approx(sum(effects.values()) / 6)
    expected = sign_flip_p_value([m / 0.3 for m in (0.3, 0.15, -0.02)], repetitions=REPS, seed=5)
    assert effect["p_value"] == pytest.approx(expected)
    lower, upper = bootstrap_interval(block_means, confidence=0.95, repetitions=REPS, seed=5)
    assert (effect["lower"], effect["upper"]) == pytest.approx((lower, upper))


def test_seeds_are_equally_weighted_within_a_trace() -> None:
    contexts = [ctx(f"2026-03-0{i}", f"b{i}") for i in (1, 2, 3)]

    def rates(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        if policy == "base":
            return 10, 5
        return (10, 9) if seed == 1 else (1000, 500)  # +0.4 and 0.0, unequal denominators

    runs, cells = grid(3, rates)
    result = run(runs, cells, contexts)
    assert row(result)["mean"] == pytest.approx(0.2)
    assert all(r["mean"] == pytest.approx(0.2) for r in result["trace_means"])


# ---------------------------------------------------------------- strata


def strata_design(
    complete: bool,
) -> tuple[list[TraceContext], list[dict[str, Any]], list[dict[str, Any]]]:
    """Three day-blocks with am and pm windows; block d1 has two am windows."""
    specs = [
        ("2026-03-02", "d1", "am", 0.1),
        ("2026-03-02", "d1", "am", 0.3),
        ("2026-03-02", "d1", "pm", 0.5),
        ("2026-03-03", "d2", "am", 0.1),
        ("2026-03-03", "d2", "pm", 0.6),
        ("2026-03-04", "d3", "am", 0.0),
        ("2026-03-04", "d3", "pm", 0.4),
    ]
    if not complete:
        specs.append(("2026-03-05", "d4", "pm", 0.3))
    contexts = [ctx(day, block, period) for day, block, period, _ in specs]
    runs, cells = grid(len(specs), flat({i + 1: s[3] for i, s in enumerate(specs)}))
    return contexts, runs, cells


def test_declared_weights_combine_stratum_means_with_blocks_as_units() -> None:
    contexts, runs, cells = strata_design(complete=True)
    weights = {"weekday/am": 0.25, "weekday/pm": 0.75}
    result = run(runs, cells, contexts, weights)

    am, pm = row(result, stratum="weekday/am"), row(result, stratum="weekday/pm")
    assert am["mean"] == pytest.approx((0.2 + 0.1 + 0.0) / 3)
    assert pm["mean"] == pytest.approx(0.5)
    assert am["status"] == pm["status"] == "available"
    assert am["holm_p_value"] is None and pm["holm_p_value"] is None
    overall = row(result)
    assert overall["mean"] == pytest.approx(0.25 * 0.1 + 0.75 * 0.5)
    assert overall["mean"] != pytest.approx(sum([0.1, 0.3, 0.5, 0.1, 0.6, 0.0, 0.4]) / 7)
    assert overall["n_units"] == 3 and overall["status"] == "available"
    scores = [0.25 * 0.2 + 0.75 * 0.5, 0.25 * 0.1 + 0.75 * 0.6, 0.25 * 0.0 + 0.75 * 0.4]
    lower, upper = bootstrap_interval(scores, confidence=0.95, repetitions=REPS, seed=5)
    assert (overall["lower"], overall["upper"]) == pytest.approx((lower, upper))
    assert overall["holm_p_value"] == overall["p_value"]  # family of one

    flipped = run(runs, cells, contexts, {"weekday/am": 0.75, "weekday/pm": 0.25})
    assert row(flipped)["mean"] == pytest.approx(0.75 * 0.1 + 0.25 * 0.5)


def test_incomplete_blocks_across_strata_withhold_the_weighted_interval() -> None:
    contexts, runs, cells = strata_design(complete=False)
    result = run(runs, cells, contexts, {"weekday/am": 0.5, "weekday/pm": 0.5})

    overall = row(result)
    assert overall["status"] == "incomplete_blocks"
    assert overall["mean"] == pytest.approx(0.5 * 0.1 + 0.5 * (0.5 + 0.6 + 0.4 + 0.3) / 4)
    assert overall["n_units"] == 4
    assert overall["lower"] is overall["p_value"] is overall["holm_p_value"] is None
    pm = row(result, stratum="weekday/pm")
    assert pm["status"] == "available" and pm["n_units"] == 4
    assert result["method"]["complete_blocks"] is False


# ---------------------------------------------------------------- zones


def test_null_pooled_effect_hides_opposite_zone_effects() -> None:
    contexts = [ctx(f"2026-03-0{i}", f"b{i}") for i in range(1, 5)]
    size = {1: 0.2, 2: 0.25, 3: 0.15, 4: 0.3}

    def rates(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        sign = {"north": 1, "south": -1, "outside": 0}[zone]
        shift = 0.0 if policy == "base" else size[trace] * sign
        return OFFERED, round(OFFERED * (0.5 + shift))

    runs, cells = grid(
        4, rates, zones=("north", "south", "outside"), policies=("base", "alt", "b2")
    )
    result = run(runs, cells, contexts)

    assert row(result, "overall", "")["mean"] == pytest.approx(0.0, abs=1e-12)
    assert row(result, "zone", "north")["mean"] == pytest.approx(0.225)
    assert row(result, "zone", "south")["mean"] == pytest.approx(-0.225)
    outside = row(result, "zone", "outside")
    assert outside["mean"] == pytest.approx(0.0)
    zone_rows = [r for r in result["effects"] if r["scope"] == "zone" and r["stratum"] == ""]
    overall_rows = [r for r in result["effects"] if r["scope"] == "overall" and r["stratum"] == ""]
    assert len(zone_rows) == 6 and len(overall_rows) == 2
    for family in (zone_rows, overall_rows):
        assert [r["holm_p_value"] for r in family] == holm([r["p_value"] for r in family])
    assert row(result, "zone", "north")["p_value"] == pytest.approx(0.125)


def test_sparse_zone_with_zero_offers_in_one_trace_is_invalid_not_dropped() -> None:
    contexts = [ctx(f"2026-03-0{i}", f"b{i}") for i in range(1, 5)]

    def rates(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        if zone == "edge" and trace == 2 and seed == 2:
            return 0, 0  # explicit no-offer row in both policies
        return OFFERED, 60 if policy == "alt" else 50

    runs, cells = grid(4, rates, zones=("core", "edge"))
    result = run(runs, cells, contexts)

    edge = row(result, "zone", "edge")
    assert edge["status"] == "zero_denominator"
    assert edge["mean"] is edge["p_value"] is edge["holm_p_value"] is None
    assert row(result, "zone", "edge", "weekday/am")["status"] == "zero_denominator"
    core = row(result, "zone", "core")
    assert core["status"] == "available" and core["mean"] == pytest.approx(0.1)
    # The missing test still counts in the zone family (m = 2).
    assert core["holm_p_value"] == pytest.approx(min(1.0, 2 * core["p_value"]))
    assert row(result)["status"] == "available"
    edge_means = {r["trace"]: r["mean"] for r in result["trace_means"] if r["zone_id"] == "edge"}
    assert edge_means[2] is None and edge_means[1] == pytest.approx(0.1)


def test_zero_overall_denominator_in_one_policy_invalidates_the_contrast() -> None:
    contexts = [ctx(f"2026-03-0{i}", f"b{i}") for i in range(1, 5)]

    def rates(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        return (0, 0) if (trace, seed, policy) == (3, 1, "alt") else (OFFERED, 50)

    runs, cells = grid(4, rates)
    result = run(runs, cells, contexts)
    assert row(result)["status"] == "zero_denominator" and row(result)["mean"] is None


# ---------------------------------------------------------------- pairing and validation


def test_contrasts_pair_within_the_same_condition() -> None:
    contexts = [ctx(f"2026-03-0{i}", f"b{i}") for i in range(1, 4)]
    conditions = ((0, "v", False), (500, "v", False), (0, "v", True))

    def rates(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        return OFFERED, 40

    runs, cells = grid(3, rates, conditions=conditions)
    for item in runs + cells:
        if item["age_ms"] == 500 and item["policy"] == "base":
            item["on_time"] = item["on_time"] // 2
        if item["outage"]:
            item["on_time"] = item["on_time"] // 5
    result = run(runs, cells, contexts)
    means = {
        (r["age_ms"], r["outage"]): r["mean"]
        for r in result["effects"]
        if r["scope"] == "overall" and not r["stratum"]
    }
    assert means == {(0, False): 0.0, (500, False): pytest.approx(0.2), (0, True): 0.0}


def base_case() -> tuple[list[TraceContext], list[dict[str, Any]], list[dict[str, Any]]]:
    contexts = [ctx(f"2026-03-0{i}", f"b{i}") for i in range(1, 4)]
    runs, cells = grid(3, flat({1: 0.1, 2: 0.1, 3: 0.1}), zones=("z1", "z2"))
    return contexts, runs, cells


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda r, c: r.pop(), "complete grid"),
        (lambda r, c: r.append(dict(r[0])), "repeats"),
        (lambda r, c: c.append(dict(c[0])), "repeats"),
        (lambda r, c: r[0].update(trace=4), "trace must be"),
        (lambda r, c: r[0].update(trace=True), "trace must be"),
        (lambda r, c: r[0].update(on_time=r[0]["offered"] + 1), "on_time"),
        (lambda r, c: r[0].update(offered=1.0), "offered"),
        (lambda r, c: r[0].update(outage=0), "outage"),
        (lambda r, c: r[0].update(policy="bad name"), "policy"),
        (lambda r, c: r[0].update(vehicle_id="v1"), "1 unexpected"),
        (lambda r, c: r[0].pop("seed"), "missing \\['seed'\\]"),
        (lambda r, c: c[0].update(on_time=c[0]["on_time"] - 1), "add up"),
        (lambda r, c: c[0].update(seed=99), "no matching run"),
        (lambda r, c: c[0].update(zone_id=""), "zone_id"),
        (lambda r, c: c[0].update(bin_start_us=-1), "bin_start_us"),
        (
            lambda r, c: c.__setitem__(
                slice(None), [x for x in c if x["zone_id"] != "z2" or x["trace"] != 1]
            ),
            "every zone",
        ),
    ],
)
def test_malformed_or_incomplete_rows_raise_without_echoing_rows(
    mutate: Callable[[list[dict[str, Any]], list[dict[str, Any]]], object], message: str
) -> None:
    contexts, runs, cells = base_case()
    mutate(runs, cells)
    with pytest.raises(ValueError, match=message) as error:
        run(runs, cells, contexts)
    assert "{" not in str(error.value) and "v1" not in str(error.value)


def test_missing_cells_for_a_zone_or_run_are_rejected() -> None:
    contexts, runs, cells = base_case()
    # Drop a zone from one run but keep totals consistent by moving its counts to z1.
    target = {k: runs[0][k] for k in ("trace", "seed", "policy", "age_ms", "variant", "outage")}
    kept = [
        c for c in cells if not (c["zone_id"] == "z2" and all(c[k] == v for k, v in target.items()))
    ]
    for c in kept:
        if c["zone_id"] == "z1" and all(c[k] == v for k, v in target.items()):
            c["offered"] *= 2
            c["on_time"] *= 2
    with pytest.raises(ValueError, match="every zone"):
        run(runs, kept, contexts)
    without_run = [c for c in cells if not all(c[k] == v for k, v in target.items())]
    with pytest.raises(ValueError, match="needs cells"):
        run(runs, without_run, contexts)


def test_contexts_and_runs_must_agree() -> None:
    contexts, runs, cells = base_case()
    with pytest.raises(ValueError, match="trace must be"):
        run(runs, cells, contexts[:2])  # a trace without its covariates
    extra = [*contexts, ctx("2026-03-09", "b9")]
    with pytest.raises(ValueError, match="no runs"):
        run(runs, cells, extra)
    with pytest.raises(ValueError, match="missing"):
        run(runs, cells, contexts, {"weekend/am": 1.0})
    with pytest.raises(ValueError, match="baseline"):
        blocked_effects(
            runs,
            cells,
            contexts=contexts,
            weights={"weekday/am": 1.0},
            baseline="none",
            repetitions=REPS,
            seed=5,
        )
    options: list[tuple[Any, Any]] = [(0, 5), (True, 5), (REPS, 1.5), (10**7, 5)]
    for repetitions, seed in options:
        with pytest.raises(ValueError):
            blocked_effects(
                runs,
                cells,
                contexts=contexts,
                weights={"weekday/am": 1.0},
                baseline="base",
                repetitions=repetitions,
                seed=seed,
            )


def test_output_is_flat_deterministic_and_free_of_private_fields() -> None:
    contexts, runs, cells = base_case()
    result = run(runs, cells, contexts)
    assert result == run(runs, cells, contexts)
    assert set(result) == {"effects", "trace_means", "method"}
    for effect in result["effects"]:
        assert tuple(effect) == EFFECT_COLUMNS
        assert all(not isinstance(v, dict | list) for v in effect.values())
    for mean in result["trace_means"]:
        assert tuple(mean) == TRACE_MEAN_COLUMNS
    assert len(result["effects"]) == 3 * 2  # overall + two zones, weighted + one stratum
    text = json.dumps(result)
    assert "2026-03" not in text and "rsu-a" not in text and "bin_start" not in text
    assert result["method"]["extra_columns"] == []
    assert result["method"]["n_blocks"] == 3


def test_empty_cells_give_overall_rows_only() -> None:
    contexts, runs, _ = base_case()
    result = run(runs, [], contexts)
    assert {r["scope"] for r in result["effects"]} == {"overall"}
    assert result["method"]["n_zones"] == 0


@pytest.mark.parametrize(("winner", "sign"), [("alt", 1.0), ("base", -1.0)])
def test_rounded_weights_keep_extreme_effects_and_intervals_bounded(
    winner: str, sign: float
) -> None:
    contexts, _, _ = strata_design(complete=True)
    runs, cells = grid(len(contexts), lambda t, s, p, z: (100, 100 if p == winner else 0))
    weights = {"weekday/am": 0.3333333335, "weekday/pm": 0.666666667}
    overall = row(run(runs, cells, contexts, weights))
    assert overall["mean"] == overall["lower"] == overall["upper"] == sign
