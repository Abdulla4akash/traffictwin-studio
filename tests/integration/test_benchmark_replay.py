"""Small, offline end-to-end checks for the benchmark launch and inspection path."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

from traffictwin import env
from traffictwin.benchmark_workspace import discover_runs, read_decisions, recorded_limitations
from traffictwin.cli import app
from traffictwin.env.bundle import DECISIONS_FILE, DECISIONS_MARKER, write_run_bundle
from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.ingestion.hashes import fingerprint_workspace, sha256_file


@pytest.fixture()
def output(tmp_path: Path) -> Path:
    root = tmp_path / "benchmark export"
    seen: dict[str, env.PlacementRequest] = {}

    class Forward:
        name = "forward"

        def reset(self, scenario: env.Scenario, seed: int) -> None:
            seen.clear()

        def place(self, request: env.PlacementRequest) -> str:
            seen[request.task.task_id] = request
            return "b"

    scenario = env.Scenario(
        name="tiny",
        description="Replay test",
        duration_s=1,
        state_age_ms=4,
        mobility=env.MobilityTrace(
            source="test",
            step_us=1000000,
            times_us={"v": (0,)},
            xs_m={"v": (0.0,)},
            ys_m={"v": (0.0,)},
        ),
        rsus=tuple(env.Rsu(rsu_id=name, x_m=0, y_m=0, waiting_spaces=0) for name in ("a", "b")),
        explicit_tasks=tuple(
            env.ExplicitTask(
                task_id=f"request-{i}",
                vehicle_id="v",
                arrival_us=10_000 + i,
                ingress="a",
                deadline_us=1,
                cycles=1000000,
                size_bytes=0,
            )
            for i in range(2)
        ),
    )

    def keep(policy: env.PolicySet, seed: int, result: env.RunResult) -> None:
        for outcome in result.outcomes:
            if outcome.ingress:
                assert outcome.placement_request == seen[outcome.task.task_id]
                assert outcome.observation_age_us == scenario.state_age_ms * 1000
        path = write_run_bundle(
            result, root / "runs" / policy.name / f"seed-{seed}", label=policy.name
        )
        copy = write_run_bundle(result, tmp_path / policy.name, label=policy.name)
        assert fingerprint_workspace(path) == fingerprint_workspace(copy)

    report = env.run_benchmark(
        scenario,
        [env.PolicySet("edge", placement=Forward), env.PolicySet("local", vehicle="always-local")],
        [7],
        on_run=keep,
    )
    (root / "benchmark.json").write_text(json.dumps(report))
    return root


def test_start_replays_exact_controller_input(
    output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = output / "benchmark.json"
    data = json.loads(report.read_bytes())
    data["policy_sets"][0]["placement"] = "uninstalled_plugin:Forward"
    report.write_text(json.dumps(data))
    before = fingerprint_workspace(output)
    with patch("traffictwin.cli.run_launch_plan") as launch:
        result = CliRunner().invoke(app, ["start", str(output), "--port", "8653", "--headless"])
    assert result.exit_code == 0, result.output
    assert "edge · seed 7" in result.output and "local · seed 7" in result.output
    assert env.EVIDENCE_LABEL in result.output
    plan = launch.call_args.args[0]
    assert "8653" in plan.command and "--server.headless" in plan.command
    monkeypatch.setenv("TRAFFICTWIN_BENCHMARK_ROOT", plan.environment["TRAFFICTWIN_BENCHMARK_ROOT"])
    script = plan.command[plan.command.index("run") + 1]
    ui = AppTest.from_file(script).run(timeout=20)
    assert not ui.exception and not ui.error, (ui.exception, ui.error)
    assert any("observation age 4,000" in t.value for t in ui.text)
    assert any("V2I via a" in t.value and "target · b" in t.value for t in ui.text)
    assert any(f"{env.EVIDENCE_LABEL} · {env.LIMITATIONS}" == t.value for t in ui.caption)
    assert any(
        list(frame.value["rsu_id"]) == ["a", "b"]
        for frame in ui.dataframe
        if "units" in frame.value
    )
    ui.selectbox(key="_task_outcome").select("Incomplete").run(timeout=20)
    ui.button(key="trace_next").click().run(timeout=20)
    assert any("Rejected · queue_full" in t.value and "Admitted" not in t.value for t in ui.text)
    ui.selectbox[0].select("local · seed 7").run(timeout=20)
    assert not ui.exception and not ui.error
    assert any("local execution" in t.value for t in ui.text)
    assert not any("observation age" in t.value for t in ui.text)
    assert fingerprint_workspace(output) == before


def test_replay_does_not_render_unknown_provenance(output: Path) -> None:
    manifest = discover_runs(output)[0].check()
    notes = manifest.provenance.notes
    assert notes and env.LIMITATIONS in notes
    altered = manifest.provenance.model_copy(
        update={"notes": notes.replace(env.LIMITATIONS, "![untrusted](https://example.invalid/)")}
    )
    caption = recorded_limitations(manifest.model_copy(update={"provenance": altered}))
    assert "unrecognised" in caption and "untrusted" not in caption


def test_tampered_or_missing_observations(output: Path) -> None:
    run = discover_runs(output)[0]
    path = run.path / DECISIONS_FILE
    path.write_bytes(
        path.read_bytes().replace(b'"observation_age_us":4000', b'"observation_age_us":0')
    )
    with pytest.raises(ValueError, match="checksum"):
        read_decisions(validate_bundle(run.path))
    runner = CliRunner()
    args = ["start", str(output), "--prepare-only"]
    assert runner.invoke(app, args).exit_code == 1
    path.unlink()
    assert runner.invoke(app, args).exit_code == 1
    manifest = run.path / "manifest.yaml"
    doc = yaml.safe_load(manifest.read_bytes())
    doc["provenance"]["notes"] = doc["provenance"]["notes"].partition(DECISIONS_MARKER)[0]
    manifest.write_text(yaml.safe_dump(doc))
    assert read_decisions(validate_bundle(run.path)) is None
    assert runner.invoke(app, args).exit_code == 0


@pytest.mark.parametrize(
    "attack", ["symlink", "traversal", "foreign", "missing", "evidence", "csv", "extra"]
)
def test_start_rejects_untrusted_inputs(output: Path, attack: str) -> None:
    run = discover_runs(output)[0]
    report = output / "benchmark.json"
    doc = json.loads(report.read_bytes())
    if attack == "symlink":
        run.path.rename(output.parent / "outside")
        run.path.symlink_to(output.parent / "outside")
    elif attack == "traversal":
        doc["policy_sets"][0]["name"] = "../edge"
    elif attack == "foreign":
        doc["scenario"]["fingerprint"] = "f" * 64
    elif attack == "missing":
        (run.path / "seed.yaml").unlink()
    elif attack == "evidence":
        doc["evidence"] = "observed"
    elif attack == "csv":
        (run.path / "tasks.csv").write_bytes(b"bad")
    else:
        (run.path / "unrelated").symlink_to(output.parent)
    report.write_text(json.dumps(doc))
    with patch("traffictwin.cli.run_launch_plan") as launch:
        result = CliRunner().invoke(app, ["start", str(output)])
    assert result.exit_code == 1 and "Could not start" in result.output
    launch.assert_not_called()
    assert not (output / "workspace.yaml").exists()


def test_rehashed_records_must_match_task_identity(output: Path) -> None:
    run = discover_runs(output)[0]
    path = run.path / DECISIONS_FILE
    header, first, second = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(header + second + first)
    manifest = run.path / "manifest.yaml"
    doc = yaml.safe_load(manifest.read_bytes())
    prefix, marker, _ = doc["provenance"]["notes"].partition(DECISIONS_MARKER)
    doc["provenance"]["notes"] = prefix + marker + sha256_file(path)
    manifest.write_text(yaml.safe_dump(doc))
    with pytest.raises(ValueError, match="does not match the task"):
        read_decisions(validate_bundle(run.path))
