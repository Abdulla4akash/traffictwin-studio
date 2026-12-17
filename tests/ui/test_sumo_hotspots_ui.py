"""Low-speed lane explorer inside the recording viewer, using handwritten XML."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest
from tests.support.recording_pair import NETWORK, POSITIONS


def _viewer() -> None:
    from traffictwin.ui.components.sumo_recording import show_recording_viewer

    show_recording_viewer()


def _start() -> AppTest:
    app = AppTest.from_function(_viewer, default_timeout=30).run()
    app.toggle(key="fcd_open").set_value(True).run()
    app.file_uploader[0].set_value(("net.xml", NETWORK, "application/xml")).run()
    app.file_uploader[1].set_value(("fcd.xml", POSITIONS, "application/xml")).run()
    app.checkbox[0].check().run()
    assert not app.exception
    return app


def test_opt_in_ranking_jumps_to_a_matching_frame_and_pauses_playback() -> None:
    app = _start()
    assert app.toggle(key="hs_open").value is False
    assert not app.dataframe and not app.download_button
    app.toggle(key="hs_open").set_value(True).run()
    assert not app.exception
    assert app.number_input(key="hs_threshold").label == "Slow below (m/s)"
    assert any("7.2 km/h" in c.value for c in app.caption)
    assert any("Each sample counts once" in c.value for c in app.caption)
    app.number_input(key="hs_threshold").set_value(12.0).run()
    app.number_input(key="hs_min").set_value(1).run()
    table = app.dataframe[0].value
    assert list(table["Lane"]) == ["L0", "L1"]
    assert list(table["Slow / samples"]) == ["2 / 4", "1 / 2"]
    assert app.download_button and not app.exception

    app.button(key="fcd_play").click().run()
    finding = next(s for s in app.selectbox if s.key and s.key.startswith("hs_finding_"))
    sample = next(s for s in app.selectbox if s.key and s.key.startswith("hs_sample_"))
    sample.select(1).run()
    app.button(key="hs_jump").click().run()
    assert not app.exception
    assert finding.value == 0
    assert app.session_state["_fcd_playing"] is False
    assert app.slider(key="fcd_frame").value == 2
    assert app.selectbox(key="fcd_vehicle_2").value == "white"
    assert any("366 m along lane" in t.value for t in app.text)


def test_window_without_findings_and_source_switch_resets_explorer() -> None:
    app = _start()
    app.toggle(key="hs_open").set_value(True).run()
    app.number_input(key="hs_start").set_value(4.0).run()
    app.number_input(key="hs_end").set_value(5.0).run()
    assert any("No lane in this window" in i.value for i in app.info)
    app.number_input(key="hs_end").set_value(4.5).run()
    app.number_input(key="hs_start").set_value(5.0).run()
    assert any("must not be later" in w.value for w in app.warning)

    other = POSITIONS.replace(b'speed="8"', b'speed="0.5"')
    app.file_uploader[1].set_value(("fcd.xml", other, "application/xml")).run()
    app.checkbox[0].check().run()
    assert not app.exception
    assert app.toggle(key="hs_open").value is False
    assert "_hs_cache" not in app.session_state
