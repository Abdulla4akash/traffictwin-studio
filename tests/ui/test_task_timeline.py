"""Verify that the task picker controls the real player and follows its filters."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from tests.support.workspace_navigation import open_workspace_tool

from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.ui.workbench import ENTRYPOINT


def test_replay_tracks_the_chosen_arrival_and_resets_the_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "bundles"
    write_synthetic_bundle(preset_config("stressed_demand"), root / "stressed_demand")
    baseline = write_synthetic_bundle(preset_config("baseline"), root / "baseline")
    monkeypatch.setenv("TRAFFICTWIN_FIXTURE_PATH", str(root))
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setenv("TRAFFICTWIN_REGISTRY_PATH", str(tmp_path / "registry.sqlite"))
    app = AppTest.from_file(str(ENTRYPOINT), default_timeout=25).run()
    open_workspace_tool(app, "replay", timeout=25)

    def selected() -> int | None:
        assert not app.exception
        value = app.selectbox(key="_task_on_clock").value
        assert isinstance(value, (int, type(None)))
        return value

    def seek() -> float:
        assert not app.exception
        assert app.session_state["replay_clock"]["playing"] is False
        value = app.number_input(key="_replay_jump").value
        assert value is not None
        return float(value)

    assert selected() is None
    app.button(key="trace_next").click().run()
    assert selected() == 0 and seek() == 0.419
    app.number_input(key="_replay_jump").set_value(150.0).run()
    assert selected() == 26
    app.selectbox(key="_task_on_clock").select(23).run()
    assert selected() == 23 and seek() == 130.178
    app.button(key="trace_vehicle").click().run()
    assert app.session_state["replay_filters"]["vehicle_id"] == "veh-004"
    assert selected() == 23
    app.button(key="trace_back").click().run()
    assert selected() == 3 and seek() < 30
    app.button(key="trace_fleet").click().run()
    assert app.session_state["replay_filters"]["vehicle_id"] is None
    app.selectbox(key="_task_outcome").select("Late").run()
    assert not app.exception and any("No matching tasks" in msg.value for msg in app.info)
    app.selectbox(key="replay_bundle_path").select(str(baseline)).run()
    assert app.selectbox(key="_task_outcome").value == "All outcomes"
    assert selected() is None and seek() == 0
