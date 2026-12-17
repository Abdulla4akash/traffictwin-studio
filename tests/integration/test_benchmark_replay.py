"""Small, offline end-to-end checks for the benchmark launch and inspection path."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner, Result

from traffictwin import env
from traffictwin.benchmark_workspace import discover_runs, read_decisions, recorded_limitations
from traffictwin.cli import app
from traffictwin.env.bundle import DECISIONS_FILE, DECISIONS_MARKER, write_run_bundle
from traffictwin.env.scenarios import scenario_from_mobility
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


@pytest.mark.parametrize(
    ("row", "original", "replacement"),
    [
        (0, b'"run_id":', b'"run_id":"another-run","run_id":'),
        (1, b'"target":', b'"target":"other","target":'),
        (1, b'"units":', rb'"\u0075nits":123,"units":'),
    ],
    ids=["header", "task", "nested-state"],
)
def test_duplicate_decision_keys_fail_even_with_matching_checksum(
    output: Path, row: int, original: bytes, replacement: bytes
) -> None:
    run = discover_runs(output)[0]
    path = run.path / DECISIONS_FILE
    lines = path.read_bytes().splitlines(keepends=True)
    assert original in lines[row]
    lines[row] = lines[row].replace(original, replacement, 1)
    path.write_bytes(b"".join(lines))
    manifest = run.path / "manifest.yaml"
    doc = yaml.safe_load(manifest.read_bytes())
    prefix, marker, _ = doc["provenance"]["notes"].partition(DECISIONS_MARKER)
    doc["provenance"]["notes"] = prefix + marker + sha256_file(path)
    manifest.write_text(yaml.safe_dump(doc))

    run.check()  # The directory listing does not open records.
    with pytest.raises(ValueError, match="duplicate key"):
        read_decisions(validate_bundle(run.path))
    with pytest.raises(ValueError, match="duplicate key"):
        run.check(verify_hashes=True)
    result = _prepare(output)
    assert result.exit_code == 1 and "duplicate key" in result.output


def _prepare(root: Path) -> Result:
    return CliRunner().invoke(app, ["start", str(root), "--prepare-only"])


def _write_with_token(report: Path, doc: dict[str, Any], token: str) -> None:
    report.write_text(json.dumps(doc).replace('"__TOKEN__"', token))


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999", "-1E400"])
@pytest.mark.parametrize("where", ["mean", "method", "extra"])
def test_replay_rejects_non_finite_numbers_in_unconsumed_keys(
    output: Path, token: str, where: str
) -> None:
    report = output / "benchmark.json"
    doc = json.loads(report.read_bytes())
    if where == "mean":
        assert "mean_latency_ms" in doc["policy_sets"][0]["mean"]
        doc["policy_sets"][0]["mean"]["mean_latency_ms"] = "__TOKEN__"
    elif where == "method":
        doc["method"]["confidence"] = "__TOKEN__"
    else:
        doc["unknown"] = [{"nested": "__TOKEN__"}]
    _write_with_token(report, doc, token)
    with pytest.raises(ValueError, match="non-finite number"):
        discover_runs(output)
    result = _prepare(output)
    assert result.exit_code == 1 and "non-finite number" in result.output


@pytest.mark.parametrize("token", ["nan", "inf", "infinity", "+1", ".5", "0x10", "NaNa"])
def test_replay_rejects_illegal_json_constants(output: Path, token: str) -> None:
    report = output / "benchmark.json"
    doc = json.loads(report.read_bytes())
    doc["method"]["confidence"] = "__TOKEN__"
    _write_with_token(report, doc, token)
    with pytest.raises(ValueError, match="^Invalid benchmark report"):
        discover_runs(output)
    assert _prepare(output).exit_code == 1


def test_replay_keeps_nulls_and_finite_extremes(output: Path) -> None:
    report = output / "benchmark.json"
    doc = json.loads(report.read_bytes())
    assert doc["policy_sets"][0]["versus_baseline"] is None
    doc["policy_sets"][0]["mean"]["mean_latency_ms"] = None
    doc["method"]["confidence"] = "__TOKEN__"
    doc["unknown"] = [None, 1.7976931348623157e308, -0.0, 10**30]
    _write_with_token(report, doc, "1e-999")
    assert [run.label for run in discover_runs(output)] == ["edge · seed 7", "local · seed 7"]
    result = _prepare(output)
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("seeds",), [True]),
        (("seeds",), [7.0]),
        (("seeds",), ["7"]),
        (("seeds",), [-7]),
        (("policy_sets", 0, "name"), 7),
        (("scenario", "name"), None),
        (("tasks_per_seed",), ["2"]),
    ],
)
def test_replay_keeps_strict_identifier_and_seed_types(
    output: Path, path: tuple[str | int, ...], value: object
) -> None:
    report = output / "benchmark.json"
    doc = json.loads(report.read_bytes())
    target: Any = doc
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    report.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="^Invalid benchmark report$"):
        discover_runs(output)
    assert _prepare(output).exit_code == 1


_DUPLICATES = {
    # A first-wins reader would pair seeds [4, 1] with counts [2, 8].
    "seeds": ('"seeds": [1, 4]', '"seeds": [4, 1], "seeds": [1, 4]'),
    "escaped": ('"seeds": [1, 4]', '"seeds": [4, 1], "\\u0073eeds": [1, 4]'),
    "counts": (
        '"tasks_per_seed": [2.0, 8.0]',
        '"tasks_per_seed": [8.0, 2.0], "tasks_per_seed": [2.0, 8.0]',
    ),
    "policy": ('{"name": "local"', '{"name": "decoy", "name": "local"'),
    "per_seed": ('"tasks": 2.0', '"tasks": 9.0, "tasks": 2.0'),
    "unconsumed": ('"method": {', '"method": {"x": 1, "x": 1, '),
}


@pytest.mark.parametrize("case", sorted(_DUPLICATES))
def test_replay_rejects_duplicate_keys(seeded: Path, case: str) -> None:
    report = seeded / "benchmark.json"
    old, new = _DUPLICATES[case]
    text = report.read_text()
    assert text.count(old) >= 1
    report.write_text(text.replace(old, new, 1))
    with pytest.raises(ValueError, match="^Invalid benchmark report: duplicate key '"):
        discover_runs(seeded)
    result = _prepare(seeded)
    assert result.exit_code == 1 and "duplicate key" in result.output


def test_replay_bounds_duplicate_key_errors_and_keeps_unique_escapes(seeded: Path) -> None:
    report = seeded / "benchmark.json"
    doc = json.loads(report.read_bytes())
    doc["unknown"] = {'é\n"\\': 1, "é": 2, "sEEds": [1], "": None}
    report.write_text(json.dumps(doc))
    assert [run.label for run in discover_runs(seeded)][:2] == ["local · seed 1", "local · seed 4"]
    assert _prepare(seeded).exit_code == 0
    key = "k" * 10_000
    report.write_text(
        json.dumps(doc).replace('"unknown": {', f'"unknown": {{"{key}": 0, "{key}": 0, ')
    )
    with pytest.raises(ValueError, match="duplicate key") as caught:
        discover_runs(seeded)
    assert len(str(caught.value)) < 120


@pytest.fixture()
def seeded(tmp_path: Path) -> Path:
    """Two seeds whose Poisson workloads have different task counts."""
    root = tmp_path / "seeded export"
    scenario = scenario_from_mobility(
        "poisson",
        env.MobilityTrace(
            source="test",
            step_us=1000000,
            times_us={"v": (0,)},
            xs_m={"v": (0.0,)},
            ys_m={"v": (0.0,)},
        ),
        (env.Rsu(rsu_id="a", x_m=0, y_m=0),),
        duration_s=4,
        arrival_rate_per_vehicle_s=3,
    )

    def keep(policy: env.PolicySet, seed: int, result: env.RunResult) -> None:
        write_run_bundle(result, root / "runs" / policy.name / f"seed-{seed}", label=policy.name)

    report = env.run_benchmark(
        scenario,
        [env.PolicySet("local", vehicle="always-local"), env.PolicySet("offload")],
        [1, 4],
        on_run=keep,
    )
    assert report["tasks_per_seed"] == [2.0, 8.0]
    (root / "benchmark.json").write_text(json.dumps(report))
    return root


def test_prepare_rejects_seeds_reordered_against_task_counts(seeded: Path) -> None:
    assert _prepare(seeded).exit_code == 0
    report = seeded / "benchmark.json"
    doc = json.loads(report.read_bytes())
    doc["seeds"] = doc["seeds"][::-1]
    report.write_text(json.dumps(doc))
    before = fingerprint_workspace(seeded)
    run = discover_runs(seeded)[0]
    assert (run.seed, run.tasks) == (4, 2)
    run.check()  # The cheap listing check does not read task rows.
    with pytest.raises(ValueError, match="row count differs"):
        run.check(verify_hashes=True)
    result = _prepare(seeded)
    assert result.exit_code == 1
    assert "row count differs" in result.output and "local · seed 4" in result.output
    assert fingerprint_workspace(seeded) == before


def test_prepare_accepts_consistent_reordering(seeded: Path) -> None:
    report = seeded / "benchmark.json"
    doc = json.loads(report.read_bytes())
    doc["seeds"] = doc["seeds"][::-1]
    doc["tasks_per_seed"] = doc["tasks_per_seed"][::-1]
    for policy in doc["policy_sets"]:
        policy["per_seed"] = policy["per_seed"][::-1]
    report.write_text(json.dumps(doc))
    assert [(run.seed, run.tasks) for run in discover_runs(seeded)][:2] == [(4, 8), (1, 2)]
    result = _prepare(seeded)
    assert result.exit_code == 0, result.output
    assert "local · seed 4" in result.output and "offload · seed 1" in result.output


def test_prepare_rejects_matching_report_counts_with_missing_rows(seeded: Path) -> None:
    report = seeded / "benchmark.json"
    doc = json.loads(report.read_bytes())
    doc["tasks_per_seed"][1] = 9.0
    for policy in doc["policy_sets"]:
        policy["per_seed"][1]["tasks"] = 9.0
    report.write_text(json.dumps(doc))
    result = _prepare(seeded)
    assert result.exit_code == 1 and "row count differs" in result.output
