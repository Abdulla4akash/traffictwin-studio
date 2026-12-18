"""The held-out placement example runs and its saved files reproduce the evaluation.

These are software checks on synthetic fixtures, not scientific results.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shlex
import sys
from pathlib import Path
from types import ModuleType

import pytest

from traffictwin.env.holdout import TrainingManifest, check_holdout, mobility_content_sha256
from traffictwin.env.study import FrozenStudy, run_study, study_markdown
from traffictwin.env.study_plan import materialise, read_record

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    path = ROOT / "examples/held_out_placement.py"
    spec = importlib.util.spec_from_file_location("held_out_placement_example", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


example = _load()


@pytest.fixture(scope="module")
def prepared() -> tuple[bytes, TrainingManifest]:
    """The exported table bytes and the training manifest, built once."""
    result = example.prepare()
    return result.artifact, result.manifest


def test_training_and_evaluation_inputs_are_truly_disjoint() -> None:
    train = {mobility_content_sha256(t) for t in example.training_traces()}
    held_out = {mobility_content_sha256(t) for t in materialise(example.EVALUATION, ())}
    assert len(train) == 2 and len(held_out) == 3 and not train & held_out
    plan = example.EVALUATION
    evaluation_seeds = set(range(plan.first_seed, plan.first_seed + 3 * plan.seeds_per_trace))
    assert not evaluation_seeds & set(example.TRAINING.workload_seeds)
    assert not set(plan.mobility_seeds) & set(example.TRAINING.mobility_seeds)


def test_manifest_is_bound_to_table_bytes_scenarios_traces_and_rates(
    prepared: tuple[bytes, TrainingManifest],
) -> None:
    artifact, manifest = prepared
    actions = json.loads(artifact)["actions"]
    assert set(actions) == {r.rsu_id for r in example.EVALUATION.rsus()}
    assert artifact == example.table_bytes(actions)
    assert manifest.artifact_sha256 == hashlib.sha256(artifact).hexdigest()
    traces = example.training_traces()
    assert [t.content_sha256 for t in manifest.training_traces] == [
        mobility_content_sha256(t) for t in traces
    ]
    assert manifest.scenario_fingerprints == tuple(
        s.fingerprint() for s in example.training_scenarios(traces)
    )
    assert manifest.training_workload_seeds == example.TRAINING.workload_seeds
    assert manifest.tuning_declared and not manifest.tuning_traces
    rates = example.trace_on_time_rates(
        actions, example.training_scenarios(traces), example.TRAINING.workload_seeds
    )
    assert manifest.training_on_time_rates == rates


def test_fit_never_scores_below_the_ingress_rule_on_training_data(
    prepared: tuple[bytes, TrainingManifest],
) -> None:
    traces = example.training_traces()
    scenarios = example.training_scenarios(traces)
    seeds = example.TRAINING.workload_seeds
    identity = {r.rsu_id: r.rsu_id for r in example.EVALUATION.rsus()}
    fitted = prepared[1].training_on_time_rates
    assert fitted is not None
    assert sum(fitted) >= sum(example.trace_on_time_rates(identity, scenarios, seeds))


def test_main_saves_files_once_and_prints_a_shell_safe_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "my study; $(touch nope)"
    assert example.main([str(directory)]) == 0
    printed = capsys.readouterr().out
    assert "No real traffic and no scientific result" in printed
    paths = {key: directory / name for key, name in example.FILE_NAMES.items()}
    assert sorted(p.name for p in directory.iterdir()) == sorted(example.FILE_NAMES.values())

    command = printed.strip().splitlines()[-1]
    words = shlex.split(command)
    assert words[:3] == ["traffictwin", "bench", "run"]
    options = dict(zip(words[3::2], words[4::2], strict=True))
    assert options == {
        "--protocol": str(paths["protocol"]),
        "--policy-artifact": str(paths["table"]),
        "--policy-manifest": str(paths["manifest"]),
        "--output": str(directory / "results"),
    }
    assert not (tmp_path / "nope").exists()

    before = {p: p.read_bytes() for p in paths.values()}
    assert example.main([str(directory)]) == 2
    assert "Refusing" in capsys.readouterr().err
    assert {p: p.read_bytes() for p in paths.values()} == before
    assert example.main([]) == 2

    settings = json.loads(paths["settings"].read_text())
    assert settings["workload_seeds"] == list(example.TRAINING.workload_seeds)
    assert settings["mobility_seeds"] == list(example.TRAINING.mobility_seeds)


def test_saved_files_evaluate_directly_in_python(tmp_path: Path) -> None:
    """Optional direct route. Read the saved files back and run the frozen study."""
    paths = example.write_example(tmp_path / "saved", example.prepare())
    protocol = read_record(FrozenStudy, paths["protocol"].read_bytes())
    artifact = paths["table"].read_bytes()
    manifest = read_record(TrainingManifest, paths["manifest"].read_bytes())

    report = run_study(protocol, artifact=artifact, manifest=manifest)
    holdout = report["holdout"]
    assert holdout["status"] == "NO_OVERLAP_DETECTED"
    assert holdout["declared"]["tuning"] == "declared_none"
    assert holdout["generalisation_gap"]["status"] == "available"
    assert holdout["generalisation_gap"]["training_traces"] == 2
    assert holdout["generalisation_gap"]["evaluation_traces"] == 3
    assert len(report["runs"]) == protocol.run_count == 12
    assert {row["policy"] for row in report["runs"]} == {"ingress", "learned"}
    assert protocol.protocol_sha256 in study_markdown(report)

    with pytest.raises(ValueError, match="artifact_mismatch"):
        run_study(protocol, artifact=artifact + b"\n", manifest=manifest)
    with pytest.raises(ValueError, match="differ"):
        run_study(protocol, artifact=artifact)


def test_evaluating_on_the_training_inputs_is_rejected(
    prepared: tuple[bytes, TrainingManifest],
) -> None:
    artifact, manifest = prepared
    leaky = check_holdout(
        manifest,
        policy_name="learned",
        artifact_sha256=manifest.artifact_sha256,
        traces=example.training_traces(),
        workload_seeds=example.TRAINING.workload_seeds,
    )
    assert leaky["status"] == "REJECTED"
    codes = {reason["code"] for reason in leaky["reasons"]}
    assert codes == {"duplicate_trace_content", "shared_workload_seed"}
    with pytest.raises(ValueError, match="shared_workload_seed"):
        example.freeze_study(
            example.EVALUATION,
            artifact=artifact,
            manifest=manifest.model_copy(update={"training_workload_seeds": (1, 2)}),
        )
