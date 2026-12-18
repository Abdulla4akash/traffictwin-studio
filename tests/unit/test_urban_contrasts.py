from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from typing import Any, Literal

import pytest

from traffictwin.env.study_stats import holm
from traffictwin.urban.contrasts import (
    PLAN_EFFECT_COLUMNS,
    PLAN_TRACE_MEAN_COLUMNS,
    parse_groups,
    plan_effects,
)
from traffictwin.urban.design import Settings
from traffictwin.urban.inference import TraceContext

# (plan, trace, seed, policy, zone) -> (offered, on_time)
Rates = Callable[[str, int, int, str, str], tuple[int, int]]
ZONES = ("z1", "z2")
PLANS = ("ref", "alt")
POLICIES: tuple[Literal["ingress", "least-loaded"], ...] = ("ingress", "least-loaded")
DIGEST = "{:064x}"


def settings(
    traces: int = 3, *, periods: Sequence[str] | None = None, blocks: Sequence[str] | None = None
) -> Settings:
    periods = periods or ["am"] * traces
    blocks = blocks or [f"b{t}" for t in range(traces)]
    contexts = tuple(
        TraceContext(
            recorded_date=f"2026-01-{t + 1:02}",
            day_type="weekday",
            period=periods[t],
            block_id=blocks[t],
        )
        for t in range(traces)
    )
    strata = sorted({c.stratum for c in contexts})
    return Settings(
        contexts=contexts,
        weights={s: 1 / len(strata) for s in strata},
        duration_s=20,
        bin_s=10,
        rate=1.0,
        seeds_per_trace=2,
        policies=POLICIES,
        repetitions=1000,
    )


def same(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
    return 40, 20 + trace


def report(
    config: Settings, rates: Rates = same, plans: Sequence[str] = PLANS
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Flattened v1 report rows for every plan, two bins per zone, plan-specific ingress."""
    runs: list[dict[str, Any]] = []
    cells: list[dict[str, Any]] = []
    for trace in range(1, len(config.contexts) + 1):
        first = config.first_seed + (trace - 1) * config.seeds_per_trace
        for seed in range(first, first + config.seeds_per_trace):
            for plan in plans:
                for policy in config.policies:
                    key = {
                        "plan": plan,
                        "trace": trace,
                        "seed": seed,
                        "policy": policy,
                        "age_ms": 0,
                        "variant": "independent",
                        "outage": False,
                    }
                    total = [0, 0]
                    for zone in (*ZONES, "outside"):
                        offered, on_time = rates(plan, trace, seed, policy, zone)
                        total[0] += offered
                        total[1] += on_time
                        half, done = offered // 2, on_time // 2
                        for start, o, t in (
                            (0, half, done),
                            (10_000_000, offered - half, on_time - done),
                        ):
                            cells.append(
                                {
                                    **key,
                                    "zone_id": zone,
                                    "bin_start_us": start,
                                    "ingress": f"site-{plan}",
                                    "offered": o,
                                    "on_time": t,
                                    "bin_s": 10,
                                }
                            )
                    runs.append(
                        {
                            **key,
                            "offered": total[0],
                            "on_time": total[1],
                            "dropped": 0,
                            "status": "complete",
                            "tasks_sha256": DIGEST.format(trace * 1000 + seed),
                            "scenario_sha256": DIGEST.format(7),
                        }
                    )
    return runs, cells


def run(
    config: Settings,
    rates: Rates = same,
    groups: Sequence[dict[str, str]] = (),
    plans: Sequence[str] = PLANS,
) -> dict[str, Any]:
    runs, cells = report(config, rates, plans)
    return plan_effects(runs, cells, plans=plans, groups=list(groups), settings=config)


def pick(rows: list[dict[str, Any]], **match: object) -> list[dict[str, Any]]:
    return [row for row in rows if all(row[k] == v for k, v in match.items())]


# --- parse_groups ---------------------------------------------------------


def test_parse_groups_none_is_empty_and_adds_outside_sorted() -> None:
    assert parse_groups(None, ZONES) == []
    raw = b"group_set,zone_id,group\nside,z2,east\nside,z1,west\nall,z2,core\nall,z1,core\n"
    assert parse_groups(raw, ZONES) == [
        {"zone_id": "z1", "group_set": "all", "group": "core"},
        {"zone_id": "z2", "group_set": "all", "group": "core"},
        {"zone_id": "outside", "group_set": "all", "group": "outside"},
        {"zone_id": "z2", "group_set": "side", "group": "east"},
        {"zone_id": "outside", "group_set": "side", "group": "outside"},
        {"zone_id": "z1", "group_set": "side", "group": "west"},
    ]


@pytest.mark.parametrize(
    "raw",
    [
        b"zone_id,group_set,group\nz1,s,a\n",  # z2 missing
        b"zone_id,group_set,group\nz1,s,a\nz2,s,a\nz1,s,b\n",  # duplicate
        b"zone_id,group_set,group\nz1,s,a\nz2,s,a\nz3,s,a\n",  # unknown zone
        b"zone_id,group_set,group\nz1,s,a\nz2,s,a\noutside,s,outside\n",  # reserved zone
        b"zone_id,group_set,group\nz1,s,outside\nz2,s,a\n",  # reserved group
        b"zone_id,group_set,group\nz1,s,a\nz2,s,a b\n",  # bad label
        b"zone_id,group_set,group\nz1,s,a\nz2,s, a\n",  # padding
        b"zone_id,group_set,group,extra\nz1,s,a,x\nz2,s,a,x\n",
        b"zone_id,group_set\nz1,s\n",
        b"zone_id,group_set,group\n",
        b"zone_id,group_set,group\nz1,s,a\nz2,s\n",
        b"zone_id,group_set,group\nz1,s,\xff\nz2,s,a\n",
        b"".join(b"z1,s%d,a\nz2,s%d,a\n" % (i, i) for i in range(5)).join(
            [b"zone_id,group_set,group\n", b""]
        ),
    ],
)
def test_parse_groups_rejects_invalid_tables(raw: bytes) -> None:
    with pytest.raises(ValueError):
        parse_groups(raw, ZONES)


def test_parse_groups_errors_do_not_echo_values_and_check_zone_ids() -> None:
    with pytest.raises(ValueError) as caught:
        parse_groups(b"zone_id,group_set,group\nsecret-zone,s,a\n", ZONES)
    assert "secret" not in str(caught.value)
    for zones in (["outside"], ["z1", "z1"], [], "z1", ["bad zone"]):
        with pytest.raises(ValueError):
            parse_groups(None, zones)


# --- plan_effects -------------------------------------------------------


def test_identical_plans_yield_zero_for_available_rows_with_real_policy_labels() -> None:
    result = run(settings())
    assert set(result) == {"effects", "trace_means"}
    effects = result["effects"]
    assert all(tuple(row) == PLAN_EFFECT_COLUMNS for row in effects)
    assert all(tuple(row) == PLAN_TRACE_MEAN_COLUMNS for row in result["trace_means"])
    # one contrast (alt vs ref) per policy, overall + 3 zones, weighted + 1 stratum row
    assert len(effects) == 2 * 4 * 2
    for row in effects:
        assert row["policy"] in POLICIES
        assert (row["plan"], row["reference"]) == ("alt", "ref")
        assert row["status"] == "available"
        assert row["mean"] == 0.0 and row["n_units"] == 3
        assert row["lower"] == row["upper"] == 0.0
        assert (row["holm_p_value"] is None) == bool(row["stratum"])
        assert row["group_set"] == row["group"] == ""
        assert (row["zone_id"] == "") == (row["scope"] == "overall")
    assert all(row["mean"] == 0.0 for row in result["trace_means"])


def test_candidate_effect_is_paired_per_policy_and_ignores_extra_columns() -> None:
    def rates(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        lift = 4 if plan == "alt" and policy == "least-loaded" and zone == "z1" else 0
        return 40, 10 + lift

    effects = run(settings(), rates)["effects"]
    overall = pick(effects, scope="overall", stratum="")
    assert [row["policy"] for row in overall] == list(POLICIES)
    assert overall[0]["mean"] == 0.0
    assert overall[1]["mean"] == pytest.approx(4 / 120)
    z1 = pick(effects, scope="zone", zone_id="z1", stratum="", policy="least-loaded")
    assert z1[0]["mean"] == pytest.approx(0.1)


def test_group_rates_pool_counts_before_rates() -> None:
    def rates(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        if zone == "z1":
            return 100, 50 + (10 if plan == "alt" else 0)
        if zone == "z2":
            return 10, 5 - (5 if plan == "alt" else 0)
        return 2, 1

    groups = parse_groups(b"zone_id,group_set,group\nz1,all,core\nz2,all,core\n", ZONES)
    effects = run(settings(), rates, groups)["effects"]
    core = pick(effects, scope="group", group="core", stratum="")
    assert len(core) == 2
    for row in core:
        assert row["group_set"] == "all" and row["zone_id"] == ""
        # pooled (60 + 0) / 110 - 55 / 110, not mean of zone differences (0.1 - 0.5) / 2
        assert row["mean"] == pytest.approx(5 / 110)
    outside = pick(effects, scope="group", group="outside", stratum="")
    assert all(row["mean"] == 0.0 for row in outside)


def varied(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
    lift = (trace * 3 + seed + len(zone) + len(policy)) % 7 if plan != "ref" else 0
    return 30 + 5 * len(zone), 10 + lift


def test_identity_groups_reproduce_zone_results_including_holm() -> None:
    groups = parse_groups(b"zone_id,group_set,group\nz1,id,z1\nz2,id,z2\n", ZONES)
    result = run(settings(4), varied, groups, plans=("ref", "alt", "far"))
    numbers = ("mean", "n_units", "status", "lower", "upper", "p_value", "holm_p_value")
    zone = pick(result["effects"], scope="zone")
    group = pick(result["effects"], scope="group")
    assert len(zone) == len(group) > 0
    for z, g in zip(zone, group, strict=True):
        assert g["group"] == z["zone_id"] and g["group_set"] == "id"
        assert {k: g[k] for k in numbers} == {k: z[k] for k in numbers}
    zone_means = pick(result["trace_means"], scope="zone")
    group_means = pick(result["trace_means"], scope="group")
    assert [r["mean"] for r in zone_means] == [r["mean"] for r in group_means]


def test_holm_pools_weighted_rows_over_policies_and_plans_per_family() -> None:
    groups = parse_groups(b"zone_id,group_set,group\nz1,all,core\nz2,all,core\n", ZONES)
    effects = run(settings(4), varied, groups, plans=("ref", "alt", "far"))["effects"]
    for scope in ("overall", "zone", "group"):
        family = pick(effects, scope=scope, stratum="")
        assert len({(r["policy"], r["plan"]) for r in family}) == 4
        assert [r["holm_p_value"] for r in family] == holm([r["p_value"] for r in family])
    assert any(r["holm_p_value"] != r["p_value"] for r in effects if not r["stratum"])


def test_stable_order_and_row_order_invariance() -> None:
    config = settings(4)
    plans = ("ref", "far", "alt")
    runs, cells = report(config, varied, plans)
    groups = parse_groups(b"zone_id,group_set,group\nz1,all,core\nz2,all,core\n", ZONES)
    expected = plan_effects(runs, cells, plans=plans, groups=groups, settings=config)
    shuffle = random.Random(5)  # noqa: S311 - deterministic test shuffle
    shuffle.shuffle(runs)
    shuffle.shuffle(cells)
    groups.reverse()
    assert plan_effects(runs, cells, plans=plans, groups=groups, settings=config) == expected
    weighted = pick(expected["effects"], scope="overall", stratum="")
    assert [(r["policy"], r["plan"]) for r in weighted] == [
        ("ingress", "far"),
        ("ingress", "alt"),
        ("least-loaded", "far"),
        ("least-loaded", "alt"),
    ]
    scopes = [r["scope"] for r in expected["effects"]]
    assert scopes == sorted(scopes, key=["overall", "zone", "group"].index)


def test_incomplete_strata_withhold_weighted_interval() -> None:
    config = settings(4, periods=["am", "am", "am", "pm"], blocks=["b0", "b1", "b2", "b0"])
    effects = run(config, varied)["effects"]
    weighted = pick(effects, scope="overall", stratum="")
    assert all(r["status"] == "incomplete_blocks" and r["lower"] is None for r in weighted)
    assert all(r["mean"] is not None for r in weighted)
    assert {r["status"] for r in pick(effects, stratum="weekday/pm")} == {"too_few_blocks"}


def test_zero_denominator_is_not_fabricated() -> None:
    def rates(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        return (0, 0) if zone == "z2" else (20, 10)

    effects = run(settings(), rates)["effects"]
    for row in pick(effects, zone_id="z2"):
        assert row["status"] == "zero_denominator" and row["mean"] is None
        assert row["holm_p_value"] is None


def alt_run(runs: list[dict[str, Any]]) -> int:
    return next(i for i, r in enumerate(runs) if r["plan"] == "alt")


def test_paired_tasks_mismatch_is_rejected() -> None:
    config = settings()
    runs, cells = report(config)
    runs[alt_run(runs)]["tasks_sha256"] = DIGEST.format(1)
    with pytest.raises(ValueError, match="task stream"):
        plan_effects(runs, cells, plans=PLANS, groups=[], settings=config)


def test_offered_mismatch_across_plans_is_rejected() -> None:
    config = settings()
    runs, cells = report(config)
    index = alt_run(runs)
    runs[index]["offered"] += 1
    with pytest.raises(ValueError, match="offered"):
        plan_effects(runs, cells, plans=PLANS, groups=[], settings=config)


def test_origin_zone_bin_offered_must_match_but_ingress_may_differ() -> None:
    config = settings()
    runs, cells = report(config)
    # Same zone totals, different origin bin split in one candidate cell pair.
    first = next(i for i, c in enumerate(cells) if c["plan"] == "alt")
    cells[first]["offered"] += 1
    cells[first + 1]["offered"] -= 1
    with pytest.raises(ValueError, match="origin zone"):
        plan_effects(runs, cells, plans=PLANS, groups=[], settings=config)
    _, cells = report(config)
    for cell in cells:
        cell["ingress"] = "" if cell["plan"] == "alt" else cell["ingress"]
    plan_effects(runs, cells, plans=PLANS, groups=[], settings=config)


def test_offered_per_origin_must_match_across_policies() -> None:
    def rates(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
        if zone == "outside":
            return 10, 5
        return (30, 10) if (policy == "ingress") == (zone == "z1") else (20, 10)

    with pytest.raises(ValueError, match="origin zone"):
        run(settings(), rates)


def test_incomplete_or_extra_grid_is_rejected() -> None:
    config = settings()
    runs, cells = report(config)
    missing = alt_run(runs)
    with pytest.raises(ValueError, match="1 missing"):
        plan_effects(
            runs[:missing] + runs[missing + 1 :], cells, plans=PLANS, groups=[], settings=config
        )
    with pytest.raises(ValueError, match="declared plans"):
        plan_effects(runs, cells, plans=("ref", "other"), groups=[], settings=config)
    stray = {**runs[0], "seed": 99, "tasks_sha256": DIGEST.format(99)}
    with pytest.raises(ValueError, match="unexpected"):
        plan_effects([*runs, stray], cells, plans=PLANS, groups=[], settings=config)
    with pytest.raises(ValueError, match="repeats"):
        plan_effects([*runs, runs[0]], cells, plans=PLANS, groups=[], settings=config)


@pytest.mark.parametrize(
    "plans", [("ref",), ("ref", "ref"), ("ref", "a", "b", "c", "d"), ("ref", "bad plan"), "ref"]
)
def test_plans_are_validated(plans: Sequence[str]) -> None:
    config = settings()
    runs, cells = report(config)
    with pytest.raises(ValueError):
        plan_effects(runs, cells, plans=plans, groups=[], settings=config)


def test_groups_must_cover_cell_zones_and_need_cells() -> None:
    config = settings()
    runs, cells = report(config)
    groups = parse_groups(b"zone_id,group_set,group\nz1,all,core\nz2,all,core\n", ZONES)
    with pytest.raises(ValueError, match="need cells"):
        plan_effects(runs, [], plans=PLANS, groups=groups, settings=config)
    with pytest.raises(ValueError, match="exactly the zones"):
        plan_effects(runs, cells, plans=PLANS, groups=groups[:-1], settings=config)
    bad = [*groups[:-1], {**groups[-1], "group": "core"}]
    with pytest.raises(ValueError, match="own group"):
        plan_effects(runs, cells, plans=PLANS, groups=bad, settings=config)
    result = plan_effects(runs, [], plans=PLANS, groups=[], settings=config)
    assert {r["scope"] for r in result["effects"]} == {"overall"}


@pytest.mark.parametrize(
    ("target", "change"),
    [
        ("runs", {"tasks_sha256": "NOT-A-DIGEST"}),
        ("runs", {"offered": "40"}),
        ("runs", {"outage": 0}),
        ("cells", {"bin_start_us": -1}),
        ("cells", {"zone_id": "bad zone"}),
        ("cells", {"plan": "other"}),
    ],
)
def test_malformed_rows_raise_value_error_without_values(
    target: str, change: dict[str, Any]
) -> None:
    config = settings()
    runs, cells = report(config)
    rows = runs if target == "runs" else cells
    rows[0] = {**rows[0], **change}
    with pytest.raises(ValueError) as caught:
        plan_effects(runs, cells, plans=PLANS, groups=[], settings=config)
    assert "NOT-A-DIGEST" not in str(caught.value) and "bad zone" not in str(caught.value)
    with pytest.raises(ValueError, match="Settings"):
        plan_effects(runs, cells, plans=PLANS, groups=[], settings={})  # type: ignore[arg-type]
