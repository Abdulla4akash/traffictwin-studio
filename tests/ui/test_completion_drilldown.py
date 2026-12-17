"""The drill-down opens lazily, filters tasks and hands one exact task to Replay."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from tests.support.workspace_navigation import open_workspace_tool

from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.ui.workbench import ENTRYPOINT

_HANDOFF_KEYS = (
    "selected_bundle_path",
    "replay_selected_bundle_path",
    "replay_bundle_path",
    "replay_active_bundle_path",
    "replay_clock",
    "replay_filters",
    "_task_seek",
    "_replay_time_range",
)


def _script(baseline: str, variation: str) -> None:
    from traffictwin.ui.components.completion_drilldown import render_completion_drilldown
    from traffictwin.ui.services import validate_bundle_for_ui

    render_completion_drilldown(
        validate_bundle_for_ui(baseline), validate_bundle_for_ui(variation), key="drill"
    )


def test_drilldown_filters_and_opens_the_exact_task_in_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "bundles"
    stressed = write_synthetic_bundle(preset_config("stressed_demand"), root / "stressed_demand")
    baseline = write_synthetic_bundle(preset_config("baseline"), root / "baseline")
    app = AppTest.from_function(
        _script, args=(str(baseline), str(stressed)), default_timeout=25
    ).run()
    assert not app.exception
    opener = app.toggle(key="drill_open")
    assert opener.label == "Inspect 42 incomplete tasks · 12 of 54 completed"
    assert opener.value is False and not app.dataframe  # Nothing is listed until opened.

    opener.set_value(True).run()
    assert not app.exception
    assert app.radio(key="drill_run").value == "variation"
    assert app.session_state["drill_outcomes"] == ["Incomplete"]
    assert any("42 of 54 tasks match" in c.value for c in app.caption)

    app.text_input(key="drill_search").set_value("veh-007").run()
    app.selectbox(key="drill_class").select("T2").run()
    app.slider(key="drill_time").set_range(145.0, 145.2).run()
    assert any("1 of 54 tasks match" in c.value for c in app.caption)
    task = app.selectbox(key="drill_task_variation")
    assert task.options and task.options[0].startswith("145.174 s · veh-007")
    task.select_index(0).run()
    assert not app.exception and app.button(key="drill_replay").label.endswith("145.174 s")

    app.text_input(key="drill_search").set_value("nobody").run()
    assert any("No tasks match" in i.value for i in app.info)
    app.button(key="drill_clear").click().run()
    assert any("54 of 54 tasks match" in c.value for c in app.caption)

    # Switching runs drops filters and selections that belong to the other source.
    app.radio(key="drill_run").set_value("baseline").run()
    assert not app.exception and app.selectbox(key="drill_task_baseline").value is None

    app.radio(key="drill_run").set_value("variation").run()
    app.text_input(key="drill_search").set_value("veh-007").run()
    app.selectbox(key="drill_class").select("T2").run()
    app.slider(key="drill_time").set_range(145.0, 145.2).run()
    app.selectbox(key="drill_task_variation").select_index(0).run()
    app.button(key="drill_replay").click().run()
    assert not app.exception
    assert app.session_state["_task_seek"][1:] == (26, True)
    handoff = {k: app.session_state[k] for k in _HANDOFF_KEYS if k in app.session_state}

    monkeypatch.setenv("TRAFFICTWIN_FIXTURE_PATH", str(root))
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setenv("TRAFFICTWIN_REGISTRY_PATH", str(tmp_path / "registry.sqlite"))
    studio = AppTest.from_file(str(ENTRYPOINT), default_timeout=25).run()
    # Replay previously showed another dataset. The handoff must survive the switch.
    open_workspace_tool(studio, "replay", timeout=25)
    studio.selectbox(key="replay_bundle_path").select(str(baseline)).run()
    for name, value in handoff.items():
        studio.session_state[name] = value
    studio.run()
    assert not studio.exception
    assert studio.selectbox(key="replay_bundle_path").value == str(stressed)
    assert studio.selectbox(key="_task_on_clock").value == 26
    assert studio.number_input(key="_replay_jump").value == 145.174
    assert studio.session_state["replay_clock"]["playing"] is False
    assert studio.session_state["replay_filters"]["vehicle_id"] == "veh-007"
    assert "_task_seek" not in studio.session_state
