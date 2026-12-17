"""Small open-core verification fixtures. CI runs the full example separately."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from scripts import benchmark_checks as checks

from traffictwin import env
from traffictwin.env.simulator import generate_tasks


def test_check_reads_every_bundle_and_refuses_stale_examples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "out" / "checks.json"
    first_policy = tmp_path / "policy.md"
    first_policy.write_bytes(b"fixture")
    monkeypatch.setattr(checks, "FIRST_POLICY", first_policy)
    monkeypatch.setattr(checks, "_example", lambda: b"fixture")
    args = ["--check", "--report", str(report)]
    assert checks.main(args) == 0
    data = json.loads(report.read_bytes())
    assert data["status"] == "passed" and data["byte_identical"]
    assert data["benchmark"]["seeds"] == [1, 2, 3, 4, 5]
    assert data["bundles_per_pass"] == 10
    assert len(data["sha256"]) == 52
    assert sum(key.endswith("decisions.jsonl") for key in data["sha256"]) == 10
    assert data["benchmark"]["result_card"]["complete_seeds"] == 5
    first_policy.write_bytes(b"stale")
    assert checks.main(args) == 1
    assert json.loads(report.read_bytes())["status"] == "failed"
    assert first_policy.read_bytes() == b"stale"


@pytest.mark.parametrize("name", ["benchmark.json", "benchmark.md", "ingress/seed-1/tasks.csv"])
def test_repeat_mismatch_blocks_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    reference = tmp_path / "reference.md"
    monkeypatch.setattr(checks, "REFERENCE", reference)
    passes = iter([{name: b"one\n"}, {name: b"one\r\n"}])
    monkeypatch.setattr(checks, "_run", lambda root: next(passes))
    report = tmp_path / "checks.json"
    assert checks.main(["--write", "--report", str(report)]) == 1
    assert name in json.loads(report.read_bytes())["error"]
    assert not reference.exists()


@pytest.mark.parametrize("seed", range(16))
def test_random_small_grids_conserve_offers(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - deterministic test inputs
    duration = rng.randint(2, 6)
    mobility = env.grid_mobility(
        vehicles=rng.randint(8, 24),
        blocks=4,
        spacing_m=200,
        speed_m_s=10,
        duration_s=duration,
        seed=seed,
    )
    rsus = tuple(
        env.Rsu(
            rsu_id=node.rsu_id,
            x_m=node.x_m,
            y_m=node.y_m,
            units=rng.randint(1, 2),
            waiting_spaces=rng.randint(0, 3),
            unit_speed_mcycles_s=rng.randint(100, 800),
        )
        for node in env.grid_rsus(4, 200)
    )
    scenario = env.scenario_from_mobility(
        "conservation",
        mobility,
        rsus,
        duration_s=duration,
        arrival_rate_per_vehicle_s=rng.uniform(2, 8),
    )
    policy = env.PolicySet("mixed", "random-offload", "random", rng.choice(("fixed", "reactive")))
    offered = generate_tasks(scenario, seed)
    result = env.run_policy_set(scenario, policy, seed)
    assert tuple(item.task for item in result.outcomes) == offered
    local = admitted = rejected = forwarded = success = 0
    for item in result.outcomes:
        if item.decision == "local":
            local += 1
            assert item.admitted_us is None and item.target is None
        else:
            assert item.decision == "v2i" and item.target and item.ingress
            forwarded += item.target != item.ingress
            if item.admitted_us is None:
                rejected += 1
                assert item.drop_reason == "queue_full"
                assert item.started_us is None and item.finished_us is None
                assert not item.completed and not item.on_time
                continue
            admitted += 1
        assert item.drop_reason is None and item.started_us is not None
        assert item.finished_us is not None and item.completion_us is not None
        assert item.started_us < item.finished_us <= item.completion_us
        timely = item.completion_us <= item.task.arrival_us + item.task.deadline_us
        assert item.on_time == timely
        success += timely
    assert result.summary["tasks"] == len(offered) == local + admitted + rejected
    assert result.summary["drop_rate"] == rejected / len(offered)
    assert result.summary["on_time_rate"] == success / len(offered)
    assert result.summary["offload_share"] == (admitted + rejected) / len(offered)
    if admitted + rejected:
        assert result.summary["forward_share"] == forwarded / (admitted + rejected)


def test_report_cannot_overwrite_reference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "REFERENCE", tmp_path / "example.md")
    with pytest.raises(SystemExit) as exc:
        checks.main(["--check", "--report", str(checks.REFERENCE)])
    assert exc.value.code == 2


def test_identically_missing_bundles_cannot_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "write_run_bundle", lambda result, root, label: None)
    with pytest.raises(ValueError, match="missing or empty bundle file"):
        checks._verify(write=False)
