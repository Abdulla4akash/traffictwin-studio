"""Exercise the matched replay inside the real Streamlit player."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from tests.support.workspace_navigation import open_workspace_tool

from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.queue_lab import QueueSettings, compare_plans
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.task_timeline import TaskTimeline
from traffictwin.ui.workbench import ENTRYPOINT


def test_model_is_optional_and_keeps_the_original_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundles = tmp_path / "bundles"
    write_synthetic_bundle(preset_config("stressed_demand"), bundles / "stressed_demand")
    baseline = write_synthetic_bundle(preset_config("baseline"), bundles / "baseline")
    monkeypatch.setenv("TRAFFICTWIN_FIXTURE_PATH", str(bundles))
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setenv("TRAFFICTWIN_REGISTRY_PATH", str(tmp_path / "registry.sqlite"))
    files = {p: p.read_bytes() for p in bundles.rglob("*") if p.is_file()}
    app = AppTest.from_file(str(ENTRYPOINT), default_timeout=25).run()
    open_workspace_tool(app, "replay", timeout=25)
    assert not app.toggle(key="ql_open").value
    app.number_input(key="_replay_jump").set_value(150.0).run()
    app.toggle(key="ql_open").set_value(True).run()
    assert not app.exception
    assert app.selectbox(key="ql_pace").value == 100
    assert len(app.selectbox(key="ql_choice").options) == 13
    assert "veh-007" in app.selectbox(key="ql_task").format_func(app.selectbox(key="ql_task").value)
    app.toggle(key="ql_branch").set_value(True).run()
    assert not app.exception and any("task-stressed_demand-0027" in t.value for t in app.text)
    app.number_input(key="ql_budget").set_value(0).run()
    app.number_input(key="ql_target").set_value(100).run()
    assert any("No tested plan" in t.value for t in app.info)
    app.selectbox(key="ql_case").select(2).run()
    app.selectbox(key="ql_choice").select(1).run()
    assert not app.exception and app.number_input(key="_replay_jump").value == 150.0
    receipt = compare_plans(
        TaskTimeline(validate_bundle(bundles / "stressed_demand")), QueueSettings()
    ).export(2)
    app.file_uploader[0].set_value(("queue.json", receipt.encode(), "application/json")).run()
    app.button(key="ql_verify").click().run()
    assert any("Exact match" in s.value for s in app.success)
    app.button(key="trace_back").click().run()
    assert app.toggle(key="ql_open").value
    assert app.number_input(key="ql_budget").value == 0
    assert app.selectbox(key="ql_case").value == 2 and app.selectbox(key="ql_choice").value == 1
    app.selectbox(key="replay_bundle_path").select(str(baseline)).run()
    assert not app.exception and not app.toggle(key="ql_open").value
    assert files == {p: p.read_bytes() for p in bundles.rglob("*") if p.is_file()}
