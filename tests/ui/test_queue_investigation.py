"""The queue-peak panel chooses a run, unit and peak sample and returns one exact task."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config


def _script(baseline: str, variation: str) -> None:
    import streamlit as st

    from traffictwin.ui.components.queue_investigation import render_queue_investigation
    from traffictwin.ui.services import validate_bundle_for_ui

    pair = st.session_state.get("pair", (baseline, variation))
    result = render_queue_investigation(
        validate_bundle_for_ui(pair[0]), validate_bundle_for_ui(pair[1]), key="peaks"
    )
    st.session_state["result"] = (
        None if result is None else (result[0], result[1] and result[1].task_id, result[2])
    )


@pytest.fixture(scope="module")
def bundles(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("peaks_ui")
    return (
        write_synthetic_bundle(preset_config("baseline"), root / "baseline"),
        write_synthetic_bundle(preset_config("stressed_demand"), root / "stressed_demand"),
    )


def test_peak_sample_window_and_task_selection(bundles: tuple[Path, Path]) -> None:
    baseline, stressed = bundles
    app = AppTest.from_function(
        _script, args=(str(baseline), str(stressed)), default_timeout=25
    ).run()
    assert not app.exception
    assert app.radio(key="peaks_run").value == "variation"
    assert app.selectbox(key="peaks_rsu_variation").value == "rsu-1"
    peak = app.selectbox(key="peaks_peak_variation")
    assert len(peak.options) == 11 and peak.value == 0.0
    assert any("Tied at 11 timestamps" in c.value for c in app.caption)
    # The sample time is returned before any task is chosen and with no match.
    assert app.session_state["result"] == ("variation", None, 0.0)
    assert any("No infrastructure task" in i.value for i in app.info)

    peak.set_value(120.0).run()
    assert not app.exception
    assert app.session_state["result"] == ("variation", None, 120.0)
    assert any("2 infrastructure tasks executing at rsu-1" in c.value for c in app.caption)
    assert any("does not mean a task was in the sampled queue" in c.value for c in app.caption)
    task = app.selectbox(key="peaks_task_variation")
    assert task.options[0].startswith("90.156 s (−29.844 s) · veh-017")
    task.select_index(1).run()
    assert app.session_state["result"] == ("variation", "task-stressed_demand-0019", 120.0)

    # Narrowing the window drops a selection that is no longer listed.
    app.number_input(key="peaks_before").set_value(10.0).run()
    assert not app.exception
    assert app.session_state["result"] == ("variation", None, 120.0)

    # The other run has its own peaks and selections.
    app.radio(key="peaks_run").set_value("baseline").run()
    assert not app.exception
    assert app.selectbox(key="peaks_peak_baseline").options == [
        "60 s",
        "90 s",
        "180 s",
        "210 s",
        "300 s",
    ]
    assert app.session_state["result"] == ("baseline", None, 60.0)


def test_changed_pair_resets_stale_selection(bundles: tuple[Path, Path]) -> None:
    baseline, stressed = bundles
    app = AppTest.from_function(
        _script, args=(str(baseline), str(stressed)), default_timeout=25
    ).run()
    app.selectbox(key="peaks_peak_variation").set_value(120.0).run()
    app.selectbox(key="peaks_task_variation").select_index(0).run()
    assert app.session_state["result"] == ("variation", "task-stressed_demand-0017", 120.0)

    app.session_state["pair"] = (str(stressed), str(baseline))
    app.run()
    assert not app.exception
    assert app.selectbox(key="peaks_peak_variation").value == 60.0
    assert app.session_state["result"] == ("variation", None, 60.0)

    app.session_state["pair"] = (str(baseline), str(baseline))
    app.run()
    assert not app.exception
    assert any("same recorded run" in c.value for c in app.caption)
    assert app.session_state["result"] == ("variation", None, 60.0)
