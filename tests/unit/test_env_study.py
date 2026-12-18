"""Contract tests on short, first-party examples. These are software checks."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import replace
from typing import Any

import pytest

from traffictwin.env import Outage, grid_mobility
from traffictwin.env.holdout import build_training_manifest
from traffictwin.env.model import MobilityTrace
from traffictwin.env.study import FrozenStudy, StudyPlan, freeze_study, run_study, study_markdown
from traffictwin.env.study_analysis import analyse
from traffictwin.env.study_plan import canonical, digest, read_record


def _plan(**options: object) -> StudyPlan:
    defaults = {"vehicles": 4, "duration_s": 10, "ages_ms": (0, 200), "repetitions": 1000}
    return read_record(StudyPlan, canonical({**defaults, **options}))


def _trace(seed: int, seconds: int = 10) -> MobilityTrace:
    return grid_mobility(
        vehicles=4, blocks=4, spacing_m=200, speed_m_s=10, duration_s=seconds, seed=seed
    )


def test_seeds_are_nested_and_every_comparison_matches_the_input_tasks() -> None:
    plan = _plan(variants=("independent", "shared"), margin=0.05)
    lock = freeze_study(plan)
    report = run_study(lock)
    assert lock.run_count == 3 * 2 * 2 * 2 * 2
    assert len(report["runs"]) == lock.run_count
    streams: dict[int, set[int]] = defaultdict(set)
    tasks: dict[tuple[int, int], set[str]] = defaultdict(set)
    for row in report["runs"]:
        streams[row["trace"]].add(row["seed"])
        tasks[row["trace"], row["seed"]].add(row["tasks_sha256"])
        assert row["offered"] == sum(c["offered"] for c in row["classes"].values())
        assert row["on_time"] == sum(c["on_time"] for c in row["classes"].values())
        assert row["on_time_rate"] == row["on_time"] / row["offered"]
        assert 0 <= row["max_age_us"] <= row["age_ms"] * 1000
    assert streams == {1: {1, 2}, 2: {3, 4}, 3: {5, 6}}
    assert len(tasks) == 6 and all(len(ids) == 1 for ids in tasks.values())
    assert report["primary_tests"] == 3
    assert all(c["n_traces"] == 3 for c in report["contrasts"])
    assert all(
        c["holm_p_value"] is None for c in report["contrasts"] if c["family"] == "exploratory"
    )
    effect = next(c for c in report["contrasts"] if c["age_ms"] and c["family"] == "primary")
    fresh = report["contrasts"][0]
    assert effect["interaction"]["mean"] == pytest.approx(effect["mean"] - fresh["mean"])
    assert effect["equivalence"]["margin"] == 0.05
    assert report["robustness"][0]["rank_agreement"] == 1
    assert report["report_sha256"] == digest(
        {k: v for k, v in report.items() if k != "report_sha256"}
    )
    assert lock.protocol_sha256 in study_markdown(report)
    assert "Agree with first" in study_markdown(report)
    assert study_markdown(json.loads(canonical(report))) == study_markdown(report)
    assert report == run_study(read_record(FrozenStudy, lock.model_dump_json().encode()))


@pytest.mark.parametrize(
    "settings",
    [
        {"mobility_seeds": (1, 1)},
        {"ages_ms": (20,)},
        {"ages_ms": (0, 50, 1)},
        {"policies": ("ingress", "mod:MyCode")},
        {"mobility_seeds": ()},
        {"first_seed": False},
        {"sites": ((1, 2),), "mobility_seeds": (0,)},
        {"variants": ("shared", "shared")},
        {"rate": 0},
        {"duration_s": 500},
        {"primary": "made-up"},
        {"unrecognised": 1},
        {"margin": 0},
        {"seeds_per_trace": True},
        {"policies": ("random", "random")},
        {"outages": ({"rsu_id": "rsu-05", "start_us": 1, "end_us": 200},)},
    ],
)
def test_refuse_ambiguous_or_invalid_plans(settings: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _plan(**settings)


def test_protocol_tampering_and_amendments() -> None:
    lock = freeze_study(_plan())
    obj = lock.model_dump(mode="json")
    obj["plan"]["ages_ms"] = [0, 200, 300]
    with pytest.raises(ValueError, match="fingerprint"):
        read_record(FrozenStudy, canonical(obj))
    with pytest.raises(ValueError, match="duplicate"):
        read_record(StudyPlan, b'{"rate":0.3,"rate":0.5}')
    with pytest.raises(ValueError):
        read_record(StudyPlan, b'{"rate":1e500}')
    with pytest.raises(ValueError, match="budget"):
        freeze_study(_plan(vehicles=300, duration_s=300, rate=2))
    with pytest.raises(ValueError, match="reason"):
        freeze_study(_plan(), parent=lock)
    amended = freeze_study(_plan(margin=0.02), parent=lock, amendment="New margin")
    assert amended.protocol_sha256 != lock.protocol_sha256
    assert amended.parent_sha256 == lock.protocol_sha256
    report = run_study(amended)
    assert report["protocol"]["amendment"] == "New margin"
    assert "post-evidence deviation" in report["protocol_status"]
    assert lock.protocol_sha256 in study_markdown(report)
    assert "90% interval" in study_markdown(report)


def test_trace_identity_and_recorded_prefix_are_checked_before_execution() -> None:
    plan = _plan(mobility_seeds=(), sites=((100, 100), (200, 200)))
    assert _plan(sites=((100, 100), (200, 200))) == plan
    a, b = _trace(0), _trace(1)
    lock = freeze_study(plan, traces=[a, b])
    assert run_study(lock, traces=[a, b])["protocol"]["run_count"] == 16
    with pytest.raises(ValueError, match="duplicate"):
        freeze_study(plan, traces=[a, replace(a, source="copy.xml")])
    with pytest.raises(ValueError, match="duplicate"):
        altered = replace(
            a,
            step_us=a.step_us,
            times_us={k: (*v, 10_000_000) for k, v in a.times_us.items()},
            xs_m={k: (*v, 2.0) for k, v in a.xs_m.items()},
            ys_m={k: (*v, 3.0) for k, v in a.ys_m.items()},
        )
        freeze_study(plan, traces=[a, altered])
    renamed = replace(
        b,
        times_us={"x" + k: v for k, v in b.times_us.items()},
        xs_m={"x" + k: v for k, v in b.xs_m.items()},
        ys_m={"x" + k: v for k, v in b.ys_m.items()},
    )
    with pytest.raises(ValueError, match="differ"):
        run_study(lock, traces=[a, renamed])
    with pytest.raises(ValueError, match="differ"):
        run_study(lock, traces=[b, a])
    with pytest.raises(ValueError):
        run_study(lock)


def test_outages_include_same_arrival_cohorts_and_all_unavailable_denominators() -> None:
    plan = _plan(
        ages_ms=(0,),
        outages=[
            Outage(rsu_id=f"rsu-{i:02d}", start_us=0, end_us=10_000_000).model_dump()
            for i in range(1, 5)
        ],
    )
    report = run_study(freeze_study(plan))
    assert any(row["outage_drops"] for row in report["runs"] if row["outage"])
    for row in report["runs"]:
        assert row["window"]["offered"] == row["offered"]
        assert row["recovery"]["offered"] == 0
        assert row["recovery"]["on_time_rate"] is None
        if not row["outage"]:
            assert row["outage_drops"] == 0
    effects = report["outage_effects"]
    assert len(effects) == 6
    assert all(row["mean"] is None for row in effects if row["metric"] == "recovery")
    assert "Outage minus uninterrupted service" in study_markdown(report)


def test_declared_held_out_table_is_bound_and_fit_overlap_blocks_even_before_run() -> None:
    plan = _plan(policies=("ingress", "learned"), ages_ms=(0,))
    data = canonical(
        {"format": "traffictwin.placement.v1", "actions": {r.rsu_id: r.rsu_id for r in plan.rsus()}}
    )
    sha = hashlib.sha256(data).hexdigest()
    lock = freeze_study(plan, artifact=data)
    result = run_study(lock, artifact=data)
    assert result["holdout"]["status"] == "unverified"
    assert result["contrasts"][0]["mean"] == 0
    with pytest.raises(ValueError):
        run_study(lock, artifact=data + b" ")
    with pytest.raises(ValueError, match="each ingress"):
        freeze_study(
            plan,
            artifact=canonical({"format": "traffictwin.placement.v1", "actions": {"x": "rsu-02"}}),
        )
    manifest = build_training_manifest(
        policy_name="learned",
        artifact_sha256=sha,
        scenario_fingerprints=["a" * 64],
        training_traces=[_trace(95, 40)],
        training_workload_seeds=[1041],
        tuning_traces=(),
        tuning_workload_seeds=(),
        training_on_time_rates=[0.75],
    )
    valid = freeze_study(plan, artifact=data, manifest=manifest)
    assert valid.training_sha256 and valid.protocol_sha256 != lock.protocol_sha256
    with pytest.raises(ValueError, match="differ"):
        run_study(valid, artifact=data)
    evaluation = run_study(valid, artifact=data, manifest=manifest)
    check = evaluation["holdout"]
    assert check["status"] == "NO_OVERLAP_DETECTED"
    assert check["generalisation_gap"]["evaluation_traces"] == 3
    markdown = study_markdown(evaluation)
    assert "Training overlap" in markdown
    assert "Evaluation minus training" in markdown
    assert "No interval" in markdown
    assert check["unchecked"][0] in markdown
    assert "Tuning history · declared_none" in markdown
    assert "self-reported and unverified" in markdown
    with pytest.raises(ValueError, match="rejected"):
        freeze_study(
            plan,
            artifact=data,
            manifest=manifest.model_copy(update={"training_workload_seeds": (plan.first_seed,)}),
        )
    with pytest.raises(ValueError, match="artifact_mismatch"):
        freeze_study(plan, artifact=data + b" ", manifest=manifest)


def _row(
    trace: int,
    *,
    age: int,
    policy: str,
    counts: tuple[int, int, int],
    missing: bool = False,
    variant: str = "independent",
) -> dict[str, Any]:
    sizes = (50, 30, 20)
    rates = [n / d for n, d in zip(counts, sizes, strict=True)]
    return {
        "trace": trace,
        "seed": trace,
        "age_ms": age,
        "policy": policy,
        "outage": False,
        "variant": variant,
        "on_time_rate": sum(counts) / 100,
        "macro_on_time_rate": None if missing else sum(rates) / 3,
        "classes": {
            f"T{i + 1}": {"on_time_rate": None if missing and i == 2 else v}
            for i, v in enumerate(rates)
        },
    }


def test_class_reversal_and_unavailable_class_are_not_hidden_by_overall_mean() -> None:
    plan = _plan(ages_ms=(0,), seeds_per_trace=1)
    rows = [
        item
        for i in (1, 2, 3)
        for item in (
            _row(i, age=0, policy="ingress", counts=(45, 12, 4)),
            _row(i, age=0, policy="least-loaded", counts=(35, 15, 10)),
        )
    ]
    report = analyse(plan, rows)
    by_metric = {c["metric"]: c for c in report["contrasts"]}
    assert by_metric["on_time_rate"]["mean"] == pytest.approx(-0.01)
    assert by_metric["macro_on_time_rate"]["mean"] == pytest.approx(0.2 / 3)
    assert by_metric["T1"]["mean"] == pytest.approx(-0.2)
    rows[-1] = _row(3, age=0, policy="least-loaded", counts=(35, 15, 0), missing=True)
    unavailable = analyse(plan, rows)["contrasts"][1]
    assert unavailable["status"] == "missing_data"
    assert unavailable["mean"] is None and unavailable["interval"] is None


def test_uncertain_and_supported_reversals_and_variant_disagreement() -> None:
    def evaluate(n: int) -> dict[str, Any]:
        plan = _plan(
            mobility_seeds=tuple(range(n)), variants=("independent", "shared"), seeds_per_trace=1
        )
        rows = []
        for trace in range(1, n + 1):
            for age in plan.ages_ms:
                for variant in plan.variants:
                    rows.append(
                        _row(trace, age=age, variant=variant, policy="ingress", counts=(20, 15, 10))
                    )
                    gain = bool(age) == (variant == "shared")
                    rows.append(
                        _row(
                            trace,
                            age=age,
                            variant=variant,
                            policy="least-loaded",
                            counts=(40 if gain else 10, 15, 10),
                        )
                    )
        return analyse(plan, rows)

    small = evaluate(2)
    assert small["crossovers"][0]["brackets"] == [[0, 200]]
    assert small["crossovers"][0]["supported_brackets"] == []
    assert small["robustness"][2]["rank_agreement"] == -1
    assert small["robustness"][2]["sign_agreement"] == 0
    full = evaluate(9)
    assert full["crossovers"][0]["supported_brackets"] == [[0, 200]]
    assert full["crossovers"][1]["supported_brackets"] == []
    assert full["contrasts"][0]["holm_p_value"] == pytest.approx(3 * 2 / 512)


def test_empty_task_draws_remain_in_study_with_unavailable_endpoints() -> None:
    plan = _plan(
        mobility_seeds=(0,),
        seeds_per_trace=4,
        vehicles=1,
        rate=0.05,
        policies=("ingress", "learned"),
    )
    table = canonical(
        {"format": "traffictwin.placement.v1", "actions": {r.rsu_id: r.rsu_id for r in plan.rsus()}}
    )
    declared = build_training_manifest(
        policy_name="learned",
        artifact_sha256=hashlib.sha256(table).hexdigest(),
        scenario_fingerprints=["1" * 64],
        training_traces=[_trace(92)],
        training_workload_seeds=[410],
        training_on_time_rates=[0.4],
    )
    lock = freeze_study(plan, artifact=table, manifest=declared)
    report = run_study(lock, artifact=table, manifest=declared)
    empty = [row for row in report["runs"] if row["offered"] == 0]
    assert len(report["runs"]) == lock.run_count
    assert empty and all(r["status"] == "no_offers" and r["on_time_rate"] is None for r in empty)
    assert all(c["mean"] is None and c["status"] == "missing_data" for c in report["contrasts"])
    assert report["holdout"]["generalisation_gap"]["status"] == "unavailable"
    assert all(row["ranking"] == [] for row in report["robustness"])
    assert "Missing comparisons" in study_markdown(report)


def test_post_horizon_mobility_does_not_hide_training_overlap() -> None:
    plan = _plan(sites=((5, 5),), policies=("ingress", "learned"))
    table = canonical({"format": "traffictwin.placement.v1", "actions": {"rsu-01": "rsu-01"}})
    training = _trace(421)
    declared = build_training_manifest(
        policy_name="learned",
        artifact_sha256=hashlib.sha256(table).hexdigest(),
        scenario_fingerprints=["9" * 64],
        training_traces=[training],
        training_workload_seeds=[420],
    )
    late = {str(i): (11_000_000,) for i in range(7)}
    coords = dict.fromkeys(late, (0.0,))
    evaluation = replace(
        training,
        times_us={**training.times_us, **late},
        xs_m={**training.xs_m, **coords},
        ys_m={**training.ys_m, **coords},
    )
    with pytest.raises(ValueError, match="held-out evaluation rejected"):
        freeze_study(plan, traces=(evaluation,), artifact=table, manifest=declared)


def test_freeze_canonicalises_outage_order_and_checks_parent() -> None:
    windows = [
        {"rsu_id": "rsu-02", "start_us": 100, "end_us": 5000},
        {"rsu_id": "rsu-01", "start_us": 1000, "end_us": 5000},
    ]
    lock = freeze_study(_plan(outages=windows))
    assert lock == freeze_study(_plan(outages=windows[::-1]))
    altered = lock.model_copy(update={"expected_tasks": -1})
    with pytest.raises(ValueError, match="fingerprint"):
        freeze_study(_plan(), parent=altered, amendment="Update listed outages")


@pytest.mark.parametrize("middle", [0.01, -0.01, 0.0, None])
def test_resolved_reversal_survives_unresolved_or_missing_middle_age(middle: float | None) -> None:
    from traffictwin.env.study_analysis import _crossing

    def point(age: int, mean: float | None, significant: bool) -> dict[str, Any]:
        return {
            "age_ms": age,
            "mean": mean,
            "family": "primary",
            "interval": (None if mean is None else [mean - 0.1, mean + 0.1]),
            "holm_p_value": 0.01 if significant else None,
        }

    points = [point(0, 0.2, True), point(50, middle, False), point(200, -0.2, True)]
    result = _crossing(points)
    assert result["supported_brackets"] == [[0, 200]]
    assert result["missing_ages_ms"] == ([50] if middle is None else [])
    exploratory = _crossing(
        [{**row, "family": "exploratory", "holm_p_value": None} for row in points]
    )
    assert exploratory["supported_brackets"] == [] and "Exploratory" in exploratory["status"]


def test_preflight_cost_precedes_grid_allocation(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_early(**kwargs: object) -> None:
        raise AssertionError("attempted to allocate a rejected study")

    monkeypatch.setattr("traffictwin.env.study_plan.grid_mobility", too_early)
    with pytest.raises(ValueError, match="budget"):
        freeze_study(_plan(mobility_seeds=tuple(range(40)), seeds_per_trace=40))
