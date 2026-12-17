"""The arrival pace sweep is opt-in, cached, and applies only tested paces."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from tests.support.workspace_navigation import open_workspace_tool

from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.queue_capacity import CapacitySweep
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.ui.workbench import ENTRYPOINT


def test_pace_sweep_runs_on_demand_and_applies_a_tested_pace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundles = tmp_path / "bundles"
    write_synthetic_bundle(preset_config("stressed_demand"), bundles / "stressed_demand")
    write_synthetic_bundle(preset_config("baseline"), bundles / "baseline")
    monkeypatch.setenv("TRAFFICTWIN_FIXTURE_PATH", str(bundles))
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setenv("TRAFFICTWIN_REGISTRY_PATH", str(tmp_path / "registry.sqlite"))
    files = {p: p.read_bytes() for p in bundles.rglob("*") if p.is_file()}
    app = AppTest.from_file(str(ENTRYPOINT), default_timeout=25).run()
    open_workspace_tool(app, "replay", timeout=25)
    app.number_input(key="_replay_jump").set_value(150.0).run()
    app.toggle(key="ql_open").set_value(True).run()
    assert not app.toggle(key="ql_cap_open").value
    assert "ql_cap_result" not in app.session_state

    app.toggle(key="ql_cap_open").set_value(True).run()
    assert not app.exception and "ql_cap_result" not in app.session_state
    app.button(key="ql_cap_run").click().run()
    assert not app.exception
    sweep = app.session_state["ql_cap_result"]
    assert isinstance(sweep, CapacitySweep) and sweep.which == 2
    assert any("fastest tested pace meeting 90%" in s.value for s in app.success)
    assert any("Reference ·" in t.value and "first failed pace 1×" in t.value for t in app.text)

    # Apply the fastest passing pace; the cached sweep stays valid and is not recomputed.
    assert app.selectbox(key="ql_cap_pick").value == 200
    app.button(key="ql_cap_apply").click().run()
    assert not app.exception and app.selectbox(key="ql_pace").value == 200
    assert app.session_state["ql_cap_result"] is sweep
    assert app.button(key="ql_cap_apply").disabled

    # A stricter target re-evaluates the same counts without a new run.
    app.number_input(key="ql_target").set_value(100).run()
    assert app.session_state["ql_cap_result"] is sweep
    assert any("first failed pace 500×" in s.value for s in app.success)

    # A different plan invalidates the sweep instead of showing stale counts.
    app.selectbox(key="ql_choice").select(1).run()
    assert not app.exception and "ql_cap_result" not in app.session_state
    assert any("earlier sweep was cleared" in c.value for c in app.caption)
    assert files == {p: p.read_bytes() for p in bundles.rglob("*") if p.is_file()}
