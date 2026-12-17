"""Focused UI tests for the hypothetical multi-frame SUMO interval component."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest
from tests.support.recording_pair import NETWORK, POSITIONS

from traffictwin.integration.sumo_recording import read_recording


def _render_host(frame_index: int = 0) -> None:
    from tests.support.recording_pair import NETWORK as NET
    from tests.support.recording_pair import POSITIONS as FCD

    from traffictwin.integration.sumo_recording import read_recording as load
    from traffictwin.ui.components.sumo_interval import render_interval

    render_interval(load(NET, FCD), frame_index)


def test_interval_controls_hidden_by_default_and_render_when_toggled() -> None:
    app = AppTest.from_function(_render_host, default_timeout=30).run()
    assert not app.exception
    toggle = app.toggle(key="si_open")
    assert toggle.label == "Model a time interval"
    assert toggle.value is False
    assert not app.metric
    assert not app.dataframe

    app.toggle(key="si_open").set_value(True).run()
    assert not app.exception
    assert len(app.metric) == 5
    assert len(app.dataframe) == 2
    assert any("HYPOTHETICAL_INTERVAL_MODEL" in c.value for c in app.caption)

    # Increase sampling interval to 1.6 s on irregular timestamps (0.5, 2.0, 3.75, 5.0) -> 2 frames.
    app.number_input(key="si_step_s").set_value(1.6).run()
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Selected frames"] == "2"

    # Switch to 2 hypothetical RSUs and move RSU 1 far away to force out-of-coverage counts.
    app.selectbox(key="si_rsu_count").select(2).run()
    assert not app.exception
    assert app.number_input(key="si_rsu_2_x") is not None

    app.selectbox(key="si_rsu_count").select(1).run()
    app.number_input(key="si_rsu_1_x").set_value(5000.0).run()
    app.number_input(key="si_rsu_1_r").set_value(10.0).run()
    assert not app.exception
    metrics_out = {m.label: m.value for m in app.metric}
    assert metrics_out["Out of coverage"] == "2"


def test_start_from_paused_empty_frame_renders_cleanly() -> None:
    def _empty_frame_host() -> None:
        from tests.support.recording_pair import NETWORK as NET
        from tests.support.recording_pair import POSITIONS as FCD

        from traffictwin.integration.sumo_recording import read_recording as load
        from traffictwin.ui.components.sumo_interval import render_interval

        # Frame index 3 (Frame 4, t=5.0 s) has zero vehicles in POSITIONS.
        render_interval(load(NET, FCD), 3)

    app = AppTest.from_function(_empty_frame_host, default_timeout=30).run()
    app.toggle(key="si_open").set_value(True).run()
    assert not app.exception
    app.button(key="si_use_paused").click().run()
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Selected frames"] == "1"
    assert metrics["On time"] == "0"
    assert metrics["Out of coverage"] == "0"
    assert read_recording(NETWORK, POSITIONS).frames[3].vehicles == ()
