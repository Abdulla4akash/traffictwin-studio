"""Exercise real file uploader widgets and the player in a separate session."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest
from tests.support.recording_pair import NETWORK, POSITIONS


def _viewer() -> None:
    import streamlit as st

    from traffictwin.ui.components.sumo_recording import show_recording_viewer

    if not show_recording_viewer():
        st.text("Results view")


def start(network: bytes = NETWORK, positions: bytes = POSITIONS) -> AppTest:
    app = AppTest.from_function(_viewer, default_timeout=30).run()
    assert any(t.value == "Results view" for t in app.text)
    app.toggle(key="fcd_open").set_value(True).run()
    assert not app.text and not app.checkbox
    app.file_uploader[0].set_value(("net.xml", network, "application/xml")).run()
    app.file_uploader[1].set_value(("fcd.xml", positions, "application/xml")).run()
    assert not app.slider and not app.checkbox[0].value
    app.checkbox[0].check().run()
    assert not app.exception
    return app


def test_playback_or_empty_frames_never_relabel_a_vehicle() -> None:
    app = start()
    assert app.slider(key="fcd_frame").value == 1
    app.button(key="fcd_peak").click().run()
    assert app.slider(key="fcd_frame").value == 2
    app.selectbox(key="fcd_vehicle_2").select("white").run()
    assert any("366 m along lane" in t.value for t in app.text)
    app.toggle(key="ql_burst").set_value(True).run()
    assert not app.exception and any("burst-white" in t.value for t in app.text)
    assert not any(s.label == "Arrival rate" for s in app.selectbox)
    app.button(key="fcd_next").click().run()
    assert app.selectbox(key="fcd_vehicle_3").value == "red"
    assert any("burst-red" in t.value for t in app.text)
    app.button(key="fcd_next").click().run()
    assert not app.selectbox and any("No vehicles" in t.value for t in app.info)
    assert not any("burst-" in t.value for t in app.text)
    app.button(key="fcd_back").click().run()
    assert app.slider(key="fcd_frame").value == 3
    app.slider(key="fcd_frame").set_value(1).run()
    assert app.selectbox(key="fcd_vehicle_1").value == "blue"
    app.toggle(key="fcd_open").set_value(False).run()
    assert not app.exception and any(t.value == "Results view" for t in app.text)
    assert "_fcd_recording" not in app.session_state


def test_replacing_fcd_requires_fresh_confirmation_and_rejects_another_network() -> None:
    app = start()
    app.button(key="fcd_peak").click().run()
    bad = POSITIONS.replace(b'lane="L1"', b'lane="other"')
    app.file_uploader[1].set_value(("fcd.xml", bad, "application/xml")).run()
    assert not app.exception and not app.checkbox[0].value and not app.slider
    app.checkbox[0].check().run()
    assert any("missing from the supplied network" in t.value for t in app.error)
    assert not app.slider and "_fcd_recording" not in app.session_state
