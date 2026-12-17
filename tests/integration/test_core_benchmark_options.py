"""A recorded trace through the same CLI, bundle and replay paths an installed user sees."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

import traffictwin.env as env
from traffictwin.benchmark_workspace import discover_runs, read_decisions
from traffictwin.entrypoint import core_app
from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.ui.workbench import benchmark_replay


def test_recording_to_ranked_bundles_with_peers_and_channel_drops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fcd = tmp_path / "trace.xml"
    positions = '<vehicle id="a" x="0" y="0"/><vehicle id="b" x="1" y="0"/>'
    fcd.write_text(
        "<fcd-export>"
        + "".join(f'<timestep time="{t}">{positions}</timestep>' for t in range(3))
        + "</fcd-export>"
    )
    options = tmp_path / "model.json"
    options.write_text(
        json.dumps(
            {
                "state_age_ms": 40,
                "split_streams": True,
                "peer": {"range_m": 20, "mbps": 200},
                "link": {
                    "model": "measured",
                    "source": "test fixture",
                    "samples": [{"time_us": 0, "mbps": 1}],
                    "shared_wait_limit_us": 0,
                },
                "energy": {"transmit_mw": 5, "vehicle_mw": 10, "rsu_mw": 30},
            }
        )
    )
    output = tmp_path / "out"
    run = CliRunner().invoke(
        core_app(),
        [
            "bench",
            "run",
            "-o",
            str(output),
            "--fcd",
            str(fcd),
            "--rsu",
            "0,1",
            "--rate",
            "6",
            "--seeds",
            "5",
            "--model-config",
            str(options),
            "--rank-metric",
            "on_time_rate",
            "--equivalence-margin",
            "0.02",
            "--power-effect",
            "0.04",
            "--target-power",
            "0.9",
            "--policy",
            "direct=always-offload/ingress/proactive",
            "--policy",
            "peer=peer-if-available/ingress/fixed",
        ],
    )
    assert run.exit_code == 0, (run.exception, run.output)
    report = json.loads((output / "benchmark.json").read_bytes())
    card = json.loads((output / "result-card.json").read_bytes())
    assert card == report["result_card"]
    assert report["scenario"]["mobility_sha256"] == env.load_fcd(fcd).fingerprint()
    unsigned = {key: value for key, value in report.items() if key != "result_card"}
    canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert card["report_without_card_sha256"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert card["seeds"] == [1, 2, 3, 4, 5] and len(card["ranking"]) == 2
    assert card["scenario_sha256"] == report["scenario"]["fingerprint"]
    assert card["target_power"] == 0.9 and card["equivalence_margin"] == 0.02
    assert card["unit"] == "matched seed" and card["versus_baseline"]["peer"]["pairs"] == 5
    assert "Ranking by on_time_rate" in (output / "benchmark.md").read_text()
    assert "active energy" in report["limitations"]
    runs = discover_runs(output)
    assert len(runs) == 10
    saw_peer = saw_drop = saw_state = False
    for unit in runs:
        unit.check(verify_hashes=True)
        bundle = validate_bundle(unit.path)
        assert bundle.report.may_import, bundle.report
        decisions = read_decisions(bundle)
        assert decisions and len(decisions) == len(bundle.canonical.tasks)
        for record in bundle.canonical.tasks:
            row = decisions[record.task_id]
            assert row.compute_energy_nj is not None and row.transmit_energy_nj is not None
            assert record.energy_j == (row.compute_energy_nj + row.transmit_energy_nj) / 1e9
            if row.drop_reason == "channel_busy":
                assert row.target is None and row.state is None and record.energy_j == 0
                saw_drop = True
            if row.decision == "v2v":
                assert row.target in {"a", "b"} and row.target != record.vehicle_id
                assert row.ingress is None and row.state is None
                saw_peer = True
            if row.state is not None:
                assert row.observation_age_us == 40_000
                saw_state = True
    assert saw_peer and saw_drop and saw_state

    monkeypatch.setenv("TRAFFICTWIN_BENCHMARK_ROOT", str(output))
    ui = AppTest.from_file(benchmark_replay.__file__).run(timeout=20)
    assert not ui.exception and not ui.error, (ui.exception, ui.error)
    assert any(report["limitations"] in item.value for item in ui.caption)
    assert not any(env.LIMITATIONS in item.value for item in ui.caption)


@pytest.mark.parametrize(
    "settings",
    [
        {"state_age_ms": -1},
        {"split_streams": "false"},
        {"peer": {"range_m": 0}},
        {"link": {"model": "custom", "source": "requires Python"}},
        {"link": {"model": "measured", "samples": []}},
        {"energy": {"transmit_mw": 42}},
        {"unsafe_key": "ignored"},
    ],
)
def test_invalid_model_options_leave_no_directory(
    tmp_path: Path, settings: dict[str, object]
) -> None:
    model = tmp_path / "options.json"
    model.write_text(json.dumps(settings))
    output = tmp_path / "invalid"
    result = CliRunner().invoke(
        core_app(),
        [
            "bench",
            "run",
            "-o",
            str(output),
            "--model-config",
            str(model),
            "--seeds",
            "1",
        ],
    )
    assert result.exit_code == 1 and "Error:" in result.output
    assert not output.exists()


def test_original_benchmark_limitations_remain_reproducible() -> None:
    grid = env.SCENARIOS["grid-small"]()
    assert grid.limitations == env.LIMITATIONS and "no radio contention" in grid.limitations
    assert env.Link().model == "log_distance"
