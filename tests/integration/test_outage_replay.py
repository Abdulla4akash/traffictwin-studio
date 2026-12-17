"""Single-scenario benchmarks with scheduled roadside outages, replayed end to end."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

from traffictwin import env
from traffictwin.benchmark_workspace import discover_runs, read_decisions, recorded_limitations
from traffictwin.cli import app
from traffictwin.config.seed_io import load_seed
from traffictwin.demo.launcher import benchmark_plan
from traffictwin.env.analysis import _digest
from traffictwin.env.bench import benchmark_markdown, outage_counts, outage_union
from traffictwin.env.bundle import OUTAGE_NOTE, outage_note, parse_outage_windows, write_run_bundle
from traffictwin.env.model import LIMITATIONS, OUTAGE_LIMITATION, Outage
from traffictwin.ingestion.bundle import validate_bundle

# Unit a is blacked out over [100, 300) and b over [50, 120): union [50, 300).
WINDOWS = (
    Outage(rsu_id="a", start_us=100, end_us=300),
    Outage(rsu_id="b", start_us=50, end_us=120),
)
ARRIVALS = (0, 60, 150, 160, 400)


def tiny(*, outages: tuple[Outage, ...] = WINDOWS) -> env.Scenario:
    """Two co-located units; every offloaded task enters and runs at a in 10 us."""
    return env.Scenario(
        name="tiny-outage",
        description="Outage replay test",
        duration_s=1,
        mobility=env.MobilityTrace("test", 1_000_000, {"v": (0,)}, {"v": (0.0,)}, {"v": (0.0,)}),
        rsus=tuple(
            env.Rsu(rsu_id=name, x_m=0, y_m=0, waiting_spaces=0, unit_speed_mcycles_s=10)
            for name in ("a", "b")
        ),
        explicit_tasks=tuple(
            env.ExplicitTask(
                task_id=f"t{i}",
                vehicle_id="v",
                cycles=100,
                size_bytes=0,
                arrival_us=t,
                deadline_us=100_000,
                ingress="a",
            )
            for i, t in enumerate(ARRIVALS)
        ),
        link=env.Link(model="fixed", fixed_uplink_mbps=8, return_ms=0, backhaul_ms=1),
        outages=outages,
    )


POLICIES = [env.PolicySet("edge"), env.PolicySet("local", vehicle="always-local")]


def benchmark(root: Path, scenario: env.Scenario) -> dict[str, Any]:
    def keep(policy: env.PolicySet, seed: int, result: env.RunResult) -> None:
        write_run_bundle(result, root / "runs" / policy.name / f"seed-{seed}", label=policy.name)

    report = env.run_benchmark(
        scenario, POLICIES, [0, 1], on_run=keep, rank_metric="on_time_rate", repetitions=1000
    )
    (root / "benchmark.json").write_text(json.dumps(report), encoding="utf-8")
    (root / "benchmark.md").write_text(benchmark_markdown(report), encoding="utf-8")
    return report


@pytest.fixture()
def output(tmp_path: Path) -> Path:
    root = tmp_path / "outage benchmark"
    benchmark(root, tiny())
    return root


def edit_notes(path: Path, change: Any) -> None:  # noqa: ANN401
    manifest_file = path / "manifest.yaml"
    manifest = yaml.safe_load(manifest_file.read_text(encoding="utf-8"))
    manifest["provenance"]["notes"] = change(manifest["provenance"]["notes"])
    manifest_file.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")


def test_report_records_windows_semantics_and_per_seed_denominators(output: Path) -> None:
    report = json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
    outages = report["outages"]
    assert outages["windows"] == [
        {"rsu_id": "a", "start_us": 100, "end_us": 300},
        {"rsu_id": "b", "start_us": 50, "end_us": 120},
    ]
    assert outages["union_us"] == [[50, 300]] and outages["recovery_start_us"] == 300
    assert "not a permanent RSU failure" in outages["kind"]
    assert "rsu_unavailable" in outages["admission"] and "not redirected" in outages["admission"]
    assert "queued and running work continues" in outages["drain"]
    assert "creation time" in outages["denominators"]["outage_window"]
    assert report["limitations"] == f"{LIMITATIONS} {OUTAGE_LIMITATION}"
    edge, local = report["policy_sets"]
    # t1 is created inside the union but reaches a before a's window, so it is served.
    expected_edge = {
        "rsu_unavailable_drops": 2,
        "outage_window": {"offered": 3, "on_time": 1, "on_time_rate": 1 / 3},
        "recovery": {"offered": 1, "on_time": 1, "on_time_rate": 1.0},
    }
    assert edge["outage_per_seed"] == [{"seed": s, **expected_edge} for s in (0, 1)]
    assert [row["rsu_unavailable_drops"] for row in local["outage_per_seed"]] == [0, 0]
    assert [row["outage_window"]["offered"] for row in local["outage_per_seed"]] == [3, 3]
    # The ranked checksum covers the outage record.
    card = report.pop("result_card")
    assert card["report_without_card_sha256"] == _digest(report)
    report["outages"]["windows"][0]["end_us"] = 301
    assert card["report_without_card_sha256"] != _digest(report)


def test_markdown_states_windows_semantics_and_labelled_denominators(output: Path) -> None:
    text = (output / "benchmark.md").read_text(encoding="utf-8")
    assert "## Scheduled outages" in text
    assert "`a` [100, 300), `b` [50, 120)" in text and "[50, 300)" in text
    assert "Recovery starts at 300 us" in text and "not a permanent RSU failure" in text
    assert "| `edge` | 0 | 2 | 1 / 3 | 0.333 | 1 / 1 | 1.000 |" in text
    assert "Outage window denominator: offered tasks created inside the union" in text
    assert text.index("## Scheduled outages") < text.index("## Ranking by on_time_rate")


def test_replay_reproduces_report_and_studio_reads_every_record(
    output: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    again = benchmark(tmp_path / "again", tiny())
    assert again == json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
    runs = discover_runs(output)
    assert [run.label for run in runs] == [
        "edge · seed 0",
        "edge · seed 1",
        "local · seed 0",
        "local · seed 1",
    ]
    for run in runs:
        assert run.outages == WINDOWS
        manifest = run.check(verify_hashes=True)
        assert recorded_limitations(manifest) == (
            f"{LIMITATIONS} {OUTAGE_LIMITATION} Outage windows in simulation microseconds: "
            "`a` [100, 300), `b` [50, 120)."
        )
        # Temporary blackouts are not recorded as permanently failed units.
        assert load_seed(run.path / "seed.yaml").infrastructure.failed_rsus == []
        bundle = validate_bundle(run.path)
        assert bundle.report.may_import
        decisions = read_decisions(bundle)
        assert decisions is not None and list(decisions) == ["t0", "t1", "t2", "t3", "t4"]
        dropped = [k for k, row in decisions.items() if row.drop_reason == "rsu_unavailable"]
        assert dropped == (["t2", "t3"] if run.policy == "edge" else [])
    result = CliRunner().invoke(app, ["start", str(output), "--prepare-only"])
    assert result.exit_code == 0, result.output
    assert "edge · seed 0" in result.output and env.EVIDENCE_LABEL in result.output
    plan = benchmark_plan(output, port=8654, headless=True)
    monkeypatch.setenv("TRAFFICTWIN_BENCHMARK_ROOT", plan.environment["TRAFFICTWIN_BENCHMARK_ROOT"])
    ui = AppTest.from_file(plan.command[plan.command.index("run") + 1]).run(timeout=20)
    assert not ui.exception and not ui.error, (ui.exception, ui.error)
    assert any(OUTAGE_LIMITATION in c.value and "`a` [100, 300)" in c.value for c in ui.caption)


def test_report_and_bundle_windows_must_agree(output: Path) -> None:
    report_file = output / "benchmark.json"
    original = report_file.read_text(encoding="utf-8")
    data = json.loads(original)
    data["outages"]["windows"][0]["end_us"] = 299
    report_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="disagree"):
        discover_runs(output)[0].check()
    data["outages"]["windows"].reverse()
    report_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="outage windows"):
        discover_runs(output)
    data = json.loads(original)
    del data["outages"]
    report_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="outage windows"):
        discover_runs(output)
    report_file.write_text(original, encoding="utf-8")
    run = discover_runs(output)[0]
    edit_notes(run.path, lambda notes: notes.replace("a:100-300", "a:100-301"))
    with pytest.raises(ValueError, match="disagree"):
        run.check()


def test_decisions_must_match_the_recorded_windows(output: Path) -> None:
    run = discover_runs(output)[0]
    edit_notes(run.path, lambda notes: notes.replace("a:100-300", "a:155-300"))
    with pytest.raises(ValueError, match="outside the recorded windows"):
        read_decisions(validate_bundle(run.path))
    edit_notes(run.path, lambda notes: notes.replace("a:155-300", "a:0-300"))
    with pytest.raises(ValueError, match="admitted during"):
        read_decisions(validate_bundle(run.path))
    # Stripping the outage disclosure must not leave unexplained rejections.
    edit_notes(
        run.path,
        lambda notes: (
            notes.replace(f" {OUTAGE_LIMITATION}", "").split(OUTAGE_NOTE)[0]
            + "Scenario fingerprint="
            + notes.split("Scenario fingerprint=")[1]
        ),
    )
    bundle = validate_bundle(run.path)
    assert bundle.manifest is not None and recorded_limitations(bundle.manifest) == LIMITATIONS
    with pytest.raises(ValueError, match="outside the recorded windows"):
        read_decisions(bundle)


@pytest.mark.parametrize(
    "text",
    ["a:300-100", "b:0-1,a:0-1", "a:0-10,a:5-20", "a:01-10", "a:0-10,", "a:0-10. x", "a 0-10"],
)
def test_outage_note_accepts_only_its_canonical_form(text: str) -> None:
    with pytest.raises(ValueError):
        parse_outage_windows(text)
    assert parse_outage_windows("a:0-10,a:10-20,b.c_d-1:0-5") == (
        Outage(rsu_id="a", start_us=0, end_us=10),
        Outage(rsu_id="a", start_us=10, end_us=20),
        Outage(rsu_id="b.c_d-1", start_us=0, end_us=5),
    )
    assert outage_note(()) == ""


def test_union_and_zero_denominators() -> None:
    assert outage_union(
        (
            Outage(rsu_id="b", start_us=10, end_us=20),
            Outage(rsu_id="a", start_us=0, end_us=10),
            Outage(rsu_id="a", start_us=30, end_us=40),
            Outage(rsu_id="c", start_us=35, end_us=38),
        )
    ) == [(0, 20), (30, 40)]
    late = (Outage(rsu_id="b", start_us=900_000, end_us=1_000_000),)
    result = env.run_policy_set(tiny(outages=late), POLICIES[0], 0)
    assert outage_counts(result, outage_union(late)) == {
        "seed": 0,
        "rsu_unavailable_drops": 0,
        "outage_window": {"offered": 0, "on_time": 0, "on_time_rate": None},
        "recovery": {"offered": 0, "on_time": 0, "on_time_rate": None},
    }


def test_runs_without_outages_gain_no_outage_fields(tmp_path: Path) -> None:
    report = benchmark(tmp_path / "plain", tiny(outages=()))
    assert "outages" not in report and report["limitations"] == LIMITATIONS
    assert all("outage_per_seed" not in row for row in report["policy_sets"])
    assert "Scheduled outages" not in benchmark_markdown(report)
    run = discover_runs(tmp_path / "plain")[0]
    manifest = run.check(verify_hashes=True)
    assert run.outages == () and OUTAGE_NOTE not in (manifest.provenance.notes or "")
    assert recorded_limitations(manifest) == LIMITATIONS
    decisions = read_decisions(validate_bundle(run.path))
    assert decisions is not None and len(decisions) == len(ARRIVALS)
