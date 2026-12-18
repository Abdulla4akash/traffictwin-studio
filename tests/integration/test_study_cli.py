"""``traffictwin bench plan freeze``, ``bench run --protocol`` and ``bench sweep`` on tiny cases."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import secrets
import shlex
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from traffictwin.cli import app
from traffictwin.env import study, study_cli
from traffictwin.env.mobility import load_fcd
from traffictwin.env.study_cli import RUN_COLUMNS, STUDY_FILES, runs_csv
from traffictwin.env.study_plan import FrozenStudy, read_record

# One generated grid trace, one task seed, two state ages and the two default rules.
TINY: dict[str, Any] = {
    "mobility_seeds": [0],
    "seeds_per_trace": 1,
    "vehicles": 2,
    "duration_s": 10,
    "rate": 0.05,
    "ages_ms": [0, 50],
}
TINY_FLAGS = (
    *("--mobility-seeds", "1", "--seeds", "1", "--vehicles", "2"),
    *("--duration", "10", "--rate", "0.05", "--axis", "state_age_ms=0,50"),
)
FCD_FLAGS = ("--seeds", "1", "--duration", "10", "--rate", "0.05", "--axis", "state_age_ms=0,50")


def _bench(*arguments: str | Path) -> Result:
    return CliRunner().invoke(app, ["bench", *(str(item) for item in arguments)])


def _settings(tmp_path: Path, name: str = "plan-settings.json", **changes: object) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({**TINY, **changes}), encoding="utf-8")
    return path


def _freeze(tmp_path: Path, name: str = "plan.json") -> Path:
    plan = tmp_path / name
    result = _bench("plan", "freeze", "--config", _settings(tmp_path), "--output", plan)
    assert result.exit_code == 0, result.output
    return plan


def _fcd(tmp_path: Path, name: str, offset: int) -> Path:
    steps = "".join(
        f'<timestep time="{second}">'
        + "".join(
            f'<vehicle id="v{n}" x="{offset + 5 * second + 20 * n}" y="{10 * n}"/>'
            for n in range(3)
        )
        + "</timestep>"
        for second in range(11)
    )
    path = tmp_path / name
    path.write_text(f"<fcd-export>{steps}</fcd-export>", encoding="utf-8")
    return path


def _leftovers(tmp_path: Path) -> list[str]:
    return sorted(item.name for item in tmp_path.iterdir() if item.name.startswith("."))


def _report(output: Path) -> dict[str, Any]:
    report: dict[str, Any] = json.loads((output / "study.json").read_text(encoding="utf-8"))
    return report


def test_freeze_then_run_publishes_the_study(tmp_path: Path) -> None:
    plan = _freeze(tmp_path)
    frozen = read_record(FrozenStudy, plan.read_bytes())
    output = tmp_path / "study"
    result = _bench("run", "--protocol", plan, "--output", output)
    assert result.exit_code == 0, result.output
    assert sorted(item.name for item in output.iterdir()) == sorted(STUDY_FILES)
    assert (output / "protocol.json").read_text(encoding="utf-8") == plan.read_text("utf-8")
    report = _report(output)
    assert report["evidence"] == "SIMULATED_EXPLORATORY"
    assert report["protocol"] == frozen.model_dump(mode="json")
    assert (output / "study.md").read_text(encoding="utf-8") == study.study_markdown(report)
    assert (output / "runs.csv").read_text(encoding="utf-8") == runs_csv(report)
    rows = list(csv.DictReader(io.StringIO((output / "runs.csv").read_text("utf-8"))))
    assert len(rows) == len(report["runs"]) == 1 * 1 * 1 * 2 * 2
    assert {(row["age_ms"], row["policy"]) for row in rows} == {
        (age, policy) for age in ("0", "50") for policy in ("ingress", "least-loaded")
    }
    for row, run in zip(rows, report["runs"], strict=True):
        assert int(row["offered"]) == run["offered"]
        assert float(row["on_time_rate"]) == run["on_time_rate"]
        assert int(row["T2_on_time"]) == run["classes"]["T2"]["on_time"]
        assert row["outage"] == "false" and row["window_offered"] == ""
        assert row["recovery_offered"] == row["recovery_on_time"] == ""
        assert row["status"] == run["status"] in {"complete", "no_offers"}
        assert row["scenario_sha256"] == run["scenario_sha256"]
        assert row["tasks_sha256"] == run["tasks_sha256"]
        macro = run["macro_on_time_rate"]
        assert row["macro_on_time_rate"] == ("" if macro is None else repr(macro))
    assert _leftovers(tmp_path) == []


def test_sweep_flags_match_the_same_settings_file(tmp_path: Path) -> None:
    by_file, by_flags = tmp_path / "file", tmp_path / "flags"
    settings = _settings(tmp_path)
    result = _bench("sweep", "--config", settings, "--output", by_file)
    assert result.exit_code == 0, result.output
    result = _bench("sweep", "--output", by_flags, *TINY_FLAGS)
    assert result.exit_code == 0, result.output
    for name in STUDY_FILES:
        assert (by_file / name).read_bytes() == (by_flags / name).read_bytes(), name
    # Freezing the same settings gives the protocol that the sweep ran.
    plan = _freeze(tmp_path)
    assert (by_file / "protocol.json").read_bytes() == plan.read_bytes()


def test_fcd_sweep_keeps_trace_order_and_refuses_a_repeated_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _fcd(tmp_path, "a.xml", 0), _fcd(tmp_path, "b.xml", 40)
    given: list[str] = []
    real_run_study = study.run_study

    def spy(frozen: FrozenStudy, **inputs: Any) -> dict[str, Any]:  # noqa: ANN401
        given.extend(trace.fingerprint() for trace in inputs["traces"])
        return real_run_study(frozen, **inputs)

    monkeypatch.setattr(study, "run_study", spy)
    sites = ("--rsu", "0,0", "--rsu", "100,0")
    output = tmp_path / "study"
    traces = ("--fcd", first, "--fcd", second)
    result = _bench("sweep", "--output", output, *traces, *sites, *FCD_FLAGS)
    assert result.exit_code == 0, result.output
    plan = json.loads((output / "protocol.json").read_text(encoding="utf-8"))["plan"]
    assert plan["mobility_seeds"] == []
    assert plan["sites"] == [[0.0, 0.0], [100.0, 0.0]]
    assert sorted({run["trace"] for run in _report(output)["runs"]}) == [1, 2]
    assert given == [load_fcd(first).fingerprint(), load_fcd(second).fingerprint()]

    copy = tmp_path / "copy.xml"
    copy.write_bytes(first.read_bytes())
    again = tmp_path / "again"
    result = _bench("sweep", "--output", again, "--fcd", first, "--fcd", copy, *sites, *FCD_FLAGS)
    assert result.exit_code == 1
    assert "repeats" in result.output
    assert not again.exists() and _leftovers(tmp_path) == []


def test_settings_file_with_fcd_needs_no_mobility_seeds(tmp_path: Path) -> None:
    trace = _fcd(tmp_path, "a.xml", 0)
    settings = {key: value for key, value in TINY.items() if key != "mobility_seeds"}
    config = tmp_path / "fcd-settings.json"
    config.write_text(json.dumps({**settings, "sites": [[0, 0]]}), encoding="utf-8")
    output = tmp_path / "study"
    result = _bench("sweep", "--config", config, "--fcd", trace, "--output", output)
    assert result.exit_code == 0, result.output
    plan = json.loads((output / "protocol.json").read_text("utf-8"))["plan"]
    assert plan["mobility_seeds"] == [] and plan["vehicles"] == TINY["vehicles"]

    # The sweep runs exactly the protocol that freezing the same file and trace gives.
    frozen = tmp_path / "plan.json"
    result = _bench("plan", "freeze", "--config", config, "--fcd", trace, "--output", frozen)
    assert result.exit_code == 0, result.output
    assert (output / "protocol.json").read_bytes() == frozen.read_bytes()


def test_freeze_hint_is_a_runnable_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "my plans"
    folder.mkdir()
    trace = _fcd(folder, "it's a trace.xml", 0)
    settings = {key: value for key, value in TINY.items() if key != "mobility_seeds"}
    config = folder / "settings.json"
    config.write_text(json.dumps({**settings, "sites": [[0, 0]]}), encoding="utf-8")
    plan = folder / "plan $1.json"
    result = _bench("plan", "freeze", "--config", config, "--fcd", trace, "--output", plan)
    assert result.exit_code == 0, result.output
    hint = result.output.split("Run it with: ", 1)[1].strip()
    assert "<" not in hint and hint.endswith(" --output study-results")
    command = shlex.split(hint)
    assert command[:3] == ["traffictwin", "bench", "run"]
    assert command[command.index("--protocol") + 1] == str(plan)
    assert command[command.index("--fcd") + 1] == str(trace)
    monkeypatch.chdir(tmp_path)
    result = _bench(*command[2:])
    assert result.exit_code == 0, result.output
    assert sorted(item.name for item in (tmp_path / "study-results").iterdir()) == sorted(
        STUDY_FILES
    )


def test_too_many_traces_are_refused_before_any_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*arguments: object, **options: object) -> None:
        raise AssertionError("a trace was read")

    monkeypatch.setattr(study_cli, "load_fcd", never)
    monkeypatch.setattr(hashlib, "file_digest", never)
    plan = _freeze(tmp_path)
    traces = [item for n in range(41) for item in ("--fcd", tmp_path / f"missing-{n}.xml")]
    output = tmp_path / "study"
    for arguments in (
        ("sweep", "--rsu", "0,0", *FCD_FLAGS),
        ("run", "--protocol", plan),
        ("plan", "freeze", "--config", _settings(tmp_path, "other.json")),
    ):
        result = _bench(*arguments, *traces, "--output", output)
        assert result.exit_code == 1
        assert "give at most 40 --fcd traces, not 41" in result.output
        assert not output.exists() and _leftovers(tmp_path) == []


def test_traces_share_one_sample_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Each tiny trace holds 3 vehicles x 11 time steps = 33 samples.
    first, second = _fcd(tmp_path, "a.xml", 0), _fcd(tmp_path, "b.xml", 40)
    limits: list[int] = []

    def spy(path: Path, *, max_samples: int) -> object:
        limits.append(max_samples)
        return load_fcd(path, max_samples=max_samples)

    monkeypatch.setattr(study_cli, "load_fcd", spy)
    monkeypatch.setattr(study_cli, "MAX_FCD_SAMPLES", 66)
    sites = ("--rsu", "0,0")
    output = tmp_path / "study"
    traces = ("--fcd", first, "--fcd", second)
    result = _bench("sweep", "--output", output, *traces, *sites, *FCD_FLAGS)
    assert result.exit_code == 0, result.output
    assert limits == [66, 33]

    limits.clear()
    monkeypatch.setattr(study_cli, "MAX_FCD_SAMPLES", 65)
    refused = tmp_path / "refused"
    result = _bench("sweep", "--output", refused, *traces, *sites, *FCD_FLAGS)
    assert result.exit_code == 1 and limits == [65, 32]
    assert "more than 32 vehicle samples" in result.output
    assert "share 65 vehicle samples and earlier traces hold 33" in result.output
    assert not refused.exists() and _leftovers(tmp_path) == []


def test_freeze_never_removes_a_file_it_did_not_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(secrets, "token_hex", lambda size: "0" * 2 * size)
    plan = tmp_path / "plan.json"
    theirs = tmp_path / f".plan.json-{'0' * 16}"
    theirs.write_text("theirs", encoding="utf-8")
    result = _bench("plan", "freeze", "--config", _settings(tmp_path), "--output", plan)
    assert result.exit_code == 1 and "Error:" in result.output
    assert theirs.read_text(encoding="utf-8") == "theirs"
    assert not plan.exists() and _leftovers(tmp_path) == [theirs.name]

    theirs.unlink()
    result = _bench("plan", "freeze", "--config", _settings(tmp_path), "--output", plan)
    assert result.exit_code == 0, result.output
    assert plan.exists() and _leftovers(tmp_path) == []


@pytest.mark.parametrize(
    "extra",
    [
        ["--seeds", "3"],
        ["--rate", "0.5"],  # The default value, but given explicitly.
        ["--policy", "mine=always-offload/ingress/fixed"],
        ["--model-config", "model.json"],
        ["--no-bundles"],
        ["--scenario", "grid-small"],
        ["--rsu", "1,1"],
    ],
)
def test_protocol_run_refuses_overrides(tmp_path: Path, extra: list[str]) -> None:
    plan = _freeze(tmp_path)
    output = tmp_path / "study"
    result = _bench("run", "--protocol", plan, "--output", output, *extra)
    assert result.exit_code == 1
    assert "cannot be combined with --protocol" in result.output and extra[0] in result.output
    assert not output.exists() and _leftovers(tmp_path) == []


def test_sweep_settings_file_refuses_flags(tmp_path: Path) -> None:
    output = tmp_path / "study"
    result = _bench("sweep", "--config", _settings(tmp_path), "--seeds", "3", "--output", output)
    assert result.exit_code == 1
    assert "--seeds cannot be combined with --config" in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    "body",
    [
        '{"seeds_per_trace": 1, "seeds_per_trace": 2}',
        '{"policy_module": "os:system"}',
        '{"policies": ["ingress", "os:system"]}',
        '{"fcd": "/etc/passwd"}',
        "[",
    ],
)
def test_bad_settings_write_nothing(tmp_path: Path, body: str) -> None:
    config = tmp_path / "plan-settings.json"
    config.write_text(body, encoding="utf-8")
    plan, output = tmp_path / "plan.json", tmp_path / "study"
    assert _bench("plan", "freeze", "--config", config, "--output", plan).exit_code == 1
    assert _bench("sweep", "--config", config, "--output", output).exit_code == 1
    assert not plan.exists() and not output.exists() and _leftovers(tmp_path) == []


def test_existing_outputs_are_never_replaced(tmp_path: Path) -> None:
    plan = tmp_path / "plan.json"
    plan.write_text("keep", encoding="utf-8")
    result = _bench("plan", "freeze", "--config", _settings(tmp_path), "--output", plan)
    assert result.exit_code == 1 and "already exists" in result.output
    assert plan.read_text(encoding="utf-8") == "keep"

    good = _freeze(tmp_path, "good.json")
    output = tmp_path / "study"
    output.mkdir()
    (output / "mine.txt").write_text("keep", encoding="utf-8")
    for arguments in (("run", "--protocol", good), ("sweep", *TINY_FLAGS)):
        result = _bench(*arguments, "--output", output)
        assert result.exit_code == 1 and "already exists" in result.output
        assert [item.name for item in output.iterdir()] == ["mine.txt"]
    assert _leftovers(tmp_path) == []


def test_amendment_needs_a_parent_and_changes_the_protocol(tmp_path: Path) -> None:
    parent = _freeze(tmp_path)
    changed = _settings(tmp_path, "changed.json", ages_ms=[0, 200])
    child = tmp_path / "child.json"
    arguments = ("plan", "freeze", "--config", changed, "--output", child)
    result = _bench(*arguments, "--amendment", "add a longer age")
    assert result.exit_code == 1 and "--parent and --amendment" in result.output
    result = _bench(*arguments, "--parent", parent)
    assert result.exit_code == 1 and not child.exists()
    result = _bench(*arguments, "--parent", parent, "--amendment", "add a longer age")
    assert result.exit_code == 0, result.output
    before = read_record(FrozenStudy, parent.read_bytes())
    after = read_record(FrozenStudy, child.read_bytes())
    assert after.protocol_sha256 != before.protocol_sha256
    assert after.protocol_sha256 in result.output


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--rsu", "0,0"], "--fcd"),
        (["--axis", "speed=1"], "cannot read --axis"),
        (["--axis", "state_age_ms=0,x"], "whole milliseconds"),
        (["--axis", "state_age_ms=0", "--axis", "state_age_ms=0,50"], "given twice"),
        (["--placement", "ingress", "--placement", "ingress"], "--placement repeats ingress"),
        (["--variant", "shared", "--variant", "shared"], "--variant repeats shared"),
        (["--policy-manifest", "manifest.json"], "give both"),
        (["--fcd", "TRACE"], "--rsu"),
        (["--fcd", "TRACE", "--rsu", "0,0", "--mobility-seeds", "2"], "--mobility-seeds"),
        (["--fcd", "TRACE", "--rsu", "0,0", "--vehicles", "24"], "--vehicles sizes generated"),
        (["--fcd", "TRACE", "--rsu", "nan,0"], "cannot read --rsu"),
        (["--fcd", "TRACE", "--rsu", "0,0", "--rsu", "0,0"], "--rsu repeats"),
    ],
)
def test_sweep_flag_errors(tmp_path: Path, arguments: list[str], message: str) -> None:
    trace = str(_fcd(tmp_path, "trace.xml", 0))
    output = tmp_path / "study"
    result = _bench("sweep", "--output", output, *(trace if a == "TRACE" else a for a in arguments))
    assert result.exit_code == 1
    assert message in result.output
    assert not output.exists() and _leftovers(tmp_path) == []


def test_plain_run_is_unchanged_and_keeps_study_options_out(tmp_path: Path) -> None:
    output = tmp_path / "bench"
    result = _bench("run", "--seeds", "1", "--no-bundles", "--output", output)
    assert result.exit_code == 0, result.output
    assert sorted(item.name for item in output.iterdir()) == ["benchmark.json", "benchmark.md"]

    first, second = _fcd(tmp_path, "a.xml", 0), _fcd(tmp_path, "b.xml", 40)
    for extra, message in (
        (["--policy-artifact", "table.json"], "need --protocol"),
        (["--fcd", str(first), "--fcd", str(second), "--rsu", "0,0"], "give one --fcd"),
    ):
        refused = tmp_path / "refused"
        result = _bench("run", "--seeds", "1", "--output", refused, *extra)
        assert result.exit_code == 1 and message in result.output
        assert not refused.exists()


def test_failure_inside_the_study_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*arguments: object, **options: object) -> dict[str, Any]:
        raise ValueError("study budget exceeded")

    monkeypatch.setattr(study, "run_study", fail)
    output = tmp_path / "study"
    result = _bench("sweep", "--output", output, *TINY_FLAGS)
    assert result.exit_code == 1
    assert "Error: study budget exceeded" in result.output
    assert not output.exists() and _leftovers(tmp_path) == []


def _row(**changes: object) -> dict[str, object]:
    counts = {"offered": 3, "on_time": 2}
    row = {
        "trace": 1,
        "seed": 1,
        "variant": "independent",
        "outage": True,
        "age_ms": 50,
        "policy": "ingress",
        "offered": 9,
        "on_time": 6,
        "dropped": 1,
        "on_time_rate": 2 / 3,
        "classes": {"T1": counts, "T2": counts, "T3": counts},
        "window": {"offered": 4, "on_time": 1},
        "outage_drops": 2,
        "recovery": {"offered": 5, "on_time": 4},
        "macro_on_time_rate": 0.5,
        "status": "complete",
        "scenario_sha256": "a" * 64,
        "tasks_sha256": "b" * 64,
    }
    return {**row, **changes}


def test_runs_csv_is_flat_and_neutralises_formulas() -> None:
    hostile_row = _row(
        policy="=HYPERLINK(1)",
        variant="@x",
        window=None,
        recovery=None,
        macro_on_time_rate=None,
        status="-no_offers",
    )
    text = runs_csv({"runs": [_row(), hostile_row]})
    header, plain, hostile = csv.reader(io.StringIO(text))
    assert tuple(header) == RUN_COLUMNS
    assert plain == ["1", "1", "independent", "true", "50", "ingress", "9", "6", "1"] + [
        repr(2 / 3),
        *("3", "2") * 3,
        "4",
        "1",
        "2",
        "5",
        "4",
        "0.5",
        "complete",
        "a" * 64,
        "b" * 64,
    ]
    assert hostile[RUN_COLUMNS.index("policy")] == "'=HYPERLINK(1)"
    assert hostile[RUN_COLUMNS.index("variant")] == "'@x"
    assert hostile[RUN_COLUMNS.index("status")] == "'-no_offers"
    window_to_macro = slice(RUN_COLUMNS.index("window_offered"), RUN_COLUMNS.index("status"))
    assert hostile[window_to_macro] == ["", "", "2", "", "", ""]
    with pytest.raises(ValueError, match="flat values"):
        runs_csv({"runs": [_row(policy={"nested": "json"})]})
    for missing in ("classes", "recovery", "status", "tasks_sha256"):
        with pytest.raises(ValueError, match="incomplete run row"):
            runs_csv({"runs": [{key: v for key, v in _row().items() if key != missing}]})


def test_help_names_the_study_commands() -> None:
    assert {"sweep", "plan"} <= set(_bench("--help").output.replace("│", " ").split())
    assert "--protocol" in _bench("run", "--help").output
    assert "--amendment" in _bench("plan", "freeze", "--help").output
    sweep_help = _bench("sweep", "--help").output
    for flag in ("--axis", "--variant", "--placement", "--mobility-seeds", "--rsu", "--fcd"):
        assert flag in sweep_help
