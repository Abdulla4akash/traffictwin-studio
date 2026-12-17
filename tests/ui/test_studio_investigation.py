"""Exercise the investigation controls together in a real starter workspace."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from typer.testing import CliRunner

from traffictwin.cli import app
from traffictwin.demo.launcher import launch_workspace
from traffictwin.ui.workbench import ENTRYPOINT


def test_task_to_paired_replay_and_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "studio"
    result = CliRunner().invoke(app, ["start", str(workspace), "--prepare-only"])
    assert result.exit_code == 0, result.output
    for key, value in launch_workspace(workspace, dry_run=True).environment.items():
        monkeypatch.setenv(key, value)

    ui = AppTest.from_file(str(ENTRYPOINT), default_timeout=40).run()
    assert not ui.exception
    ui.toggle(key="home_drill_open").set_value(True).run()
    ui.selectbox(key="home_drill_task_variation").select(28).run()
    assert ui.button(key="home_paired_task_jump").label == "Replay both at 145.174 s"
    ui.button(key="home_paired_task_jump").click().run()
    assert not ui.exception
    clock = ui.session_state["home_paired_clock"]
    assert not clock["playing"] and clock["current_timestamp_s"] == 145.174
    assert ui.selectbox(key="home_paired_variation_vehicle").value == "veh-007"
    assert ui.selectbox(key="home_paired_baseline_vehicle").value == "All vehicles"

    ui.toggle(key="ql_open").set_value(True).run()
    ui.toggle(key="ql_alloc_open").set_value(True).run()
    ui.number_input(key="ql_alloc_0").set_value(2).run()
    assert any("Custom 2/0 · 10 credits · 0 left" in msg.value for msg in ui.success)
    ui.number_input(key="ql_budget").set_value(5).run()
    ui.selectbox(key="ql_case").select(1).run()
    assert any("Custom 2/0 · 10 credits · over by 5" in msg.value for msg in ui.warning)
    assert any("Workload variation 1 · 5 credits available" in msg.value for msg in ui.caption)
    assert ui.number_input(key="home_paired_jump").value == 145.174
    assert not ui.exception


def test_investigate_latency_and_queue_without_carrying_stale_selections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "analysis"
    result = CliRunner().invoke(app, ["start", str(workspace), "--prepare-only"])
    assert result.exit_code == 0, result.output
    for key, value in launch_workspace(workspace, dry_run=True).environment.items():
        monkeypatch.setenv(key, value)
    ui = AppTest.from_file(str(ENTRYPOINT), default_timeout=40).run()
    assert not ui.exception
    ui.toggle(key="home_drill_open").set_value(True).run()
    ui.segmented_control(key="home_drill_measure").set_value("Latency percentiles").run()
    assert not ui.exception
    assert not ui.toggle(key="home_drill_open").value
    ui.selectbox(key="home_latency_task_variation").select_index(0).run()
    ui.button(key="home_paired_task_jump").click().run()
    assert not ui.exception
    assert ui.number_input(key="home_paired_jump").value == 241.128
    assert ui.selectbox(key="home_paired_variation_vehicle").value == "veh-004"

    ui.segmented_control(key="home_drill_measure").set_value("Queue peaks").run()
    assert not ui.exception
    ui.selectbox(key="home_queue_peak_variation").set_value(120.0).run()
    ui.button(key="home_paired_peak_jump").click().run()
    assert ui.number_input(key="home_paired_jump").value == 120.0
    assert ui.selectbox(key="home_paired_variation_vehicle").value == "All vehicles"
    ui.selectbox(key="home_queue_task_variation").select_index(1).run()
    ui.button(key="home_paired_task_jump").click().run()
    assert ui.number_input(key="home_paired_jump").value == 102.759
    assert ui.selectbox(key="home_paired_variation_vehicle").value == "veh-019"
    ui.toggle(key="home_drill_open").set_value(True).run()
    assert not ui.exception
    assert ui.segmented_control(key="home_drill_measure").value is None

    ui.toggle(key="ql_open").set_value(True).run()
    ui.toggle(key="ql_alloc_open").set_value(True).run()
    ui.button(key="ql_opt_run").click().run()
    ui.button(key="ql_opt_apply_1").click().run()
    assert not ui.exception
    assert [ui.number_input(key=f"ql_alloc_{i}").value for i in (0, 1)] == [1, 1]
    assert ui.number_input(key="home_paired_jump").value == 102.759
