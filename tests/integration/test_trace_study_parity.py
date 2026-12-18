"""A one-trace study agrees with the legacy single-trace benchmark and with the simulator."""

from __future__ import annotations

import json
from pathlib import Path
from statistics import fmean
from typing import Any

from typer.testing import CliRunner

from traffictwin.cli import app
from traffictwin.env import grid_mobility
from traffictwin.env.bench import PolicySet, run_policy_set
from traffictwin.env.model import Link
from traffictwin.env.scenarios import scenario_from_mobility
from traffictwin.env.simulator import TaskOutcome, generate_tasks
from traffictwin.env.study import _task_digest, freeze_study, run_study
from traffictwin.env.study_plan import StudyPlan

SITES = ("--rsu", "0,0", "--rsu", "100,0")
SHARED = ("--seeds", "2", "--duration", "10", "--rate", "2", *SITES)


def _fcd(path: Path) -> Path:
    steps = "".join(
        f'<timestep time="{second}">'
        + "".join(f'<vehicle id="v{n}" x="{5 * second + 30 * n}" y="{10 * n}"/>' for n in range(4))
        + "</timestep>"
        for second in range(11)
    )
    path.write_text(f"<fcd-export>{steps}</fcd-export>", encoding="utf-8")
    return path


def _bench(*arguments: str | Path) -> None:
    result = CliRunner().invoke(app, ["bench", *(str(item) for item in arguments)])
    assert result.exit_code == 0, result.output


def test_fresh_one_trace_study_matches_the_deterministic_legacy_benchmark(tmp_path: Path) -> None:
    trace = _fcd(tmp_path / "trace.xml")
    _bench("sweep", "--fcd", trace, *SHARED, "--axis", "state_age_ms=0", "--output", tmp_path / "s")
    legacy = []
    for name in ("a", "b"):
        _bench(
            "run",
            *("--fcd", trace, *SHARED, "--no-bundles", "--output", tmp_path / name),
            *("--policy", "ingress=always-offload/ingress/fixed"),
            *("--policy", "least-loaded=always-offload/least-loaded/fixed"),
        )
        assert sorted(p.name for p in (tmp_path / name).iterdir()) == [
            "benchmark.json",
            "benchmark.md",
        ]
        legacy.append((tmp_path / name / "benchmark.json").read_bytes())
    assert legacy[0] == legacy[1]
    report = json.loads(legacy[0])
    assert report["schema"] == "traffictwin.env.benchmark.v1"
    assert not {"protocol", "runs", "report_sha256", "format"} & set(report)

    study: dict[str, Any] = json.loads((tmp_path / "s" / "study.json").read_text("utf-8"))
    runs = {(row["policy"], row["seed"]): row for row in study["runs"]}
    assert len(runs) == len(study["runs"]) == 4 and report["seeds"] == [1, 2]
    rates = set()
    for policy_set in report["policy_sets"]:
        for seed, summary in zip(report["seeds"], policy_set["per_seed"], strict=True):
            row = runs.pop((policy_set["name"], seed))
            assert (row["trace"], row["age_ms"], row["outage"]) == (1, 0, False)
            assert row["offered"] == summary["tasks"] > 0
            assert row["on_time_rate"] == summary["on_time_rate"]
            assert row["dropped"] == round(summary["drop_rate"] * summary["tasks"])
            rates.add(row["on_time_rate"])
    assert not runs and len(rates) > 1


# The shared-link variant drops some tasks before any placement request.
LINKS = {"independent": Link(), "fixed-shared": Link(model="fixed", shared_wait_limit_us=100_000)}


def test_ages_and_task_digests_match_the_simulator_outcomes() -> None:
    plan = StudyPlan(
        mobility_seeds=(3,),
        seeds_per_trace=1,
        vehicles=6,
        duration_s=10,
        rate=1.0,
        ages_ms=(0, 50, 2000),
        variants=("independent", "fixed-shared"),
        repetitions=1000,
    )
    report = run_study(freeze_study(plan))
    mobility = grid_mobility(
        vehicles=6, blocks=4, spacing_m=200, speed_m_s=10, duration_s=10, seed=3
    )
    base = scenario_from_mobility(
        "study", mobility, plan.rsus(), duration_s=10, arrival_rate_per_vehicle_s=1.0
    )
    truncated = forwarded = unobserved = 0
    digests = set()
    for row in report["runs"]:
        age_us = row["age_ms"] * 1000
        update = {"state_age_ms": row["age_ms"], "link": LINKS[row["variant"]]}
        scenario = base.model_copy(update=update)
        assert row["scenario_sha256"] == scenario.fingerprint()
        policy = PolicySet(row["policy"], placement=row["policy"])
        outcomes = run_policy_set(scenario, policy, row["seed"]).outcomes
        observed = [o for o in outcomes if o.placement_request is not None]
        ages = [o.observation_age_us for o in outcomes if o.observation_age_us is not None]
        assert len(ages) == len(observed) == row["observations"] > 0
        assert row["mean_age_us"] == fmean(ages)
        assert row["max_age_us"] == max(ages) == age_us
        unobserved += row["offered"] - row["observations"]
        assert row["dropped"] == sum(o.drop_reason is not None for o in outcomes)
        for item in observed:
            # One observation per task, taken at the ingress request and truncated
            # at the start of the run. A forward does not observe the state again.
            assert item.placement_request is not None and item.uploaded_us is not None
            assert item.placement_request.time_us == item.uploaded_us
            assert item.observation_age_us == min(age_us, item.uploaded_us)
            truncated += item.observation_age_us < age_us
            forwarded += item.target != item.ingress and age_us > 0
        # The digest binds the generated inputs only, independent of age, link and policy.
        inputs = [TaskOutcome(task=task) for task in generate_tasks(scenario, row["seed"])]
        assert [o.task for o in outcomes] == [o.task for o in inputs]
        assert row["tasks_sha256"] == _task_digest(inputs)
        digests.add(row["tasks_sha256"])
    assert truncated and forwarded and unobserved and len(digests) == 1
