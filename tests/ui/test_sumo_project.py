"""Exercise the normal playback controls without SUMO or browser automation."""

from streamlit.testing.v1 import AppTest
from tests.ui.test_sumo_recording import _viewer, start
from tests.unit.test_sumo_project import SUMMARY, TRIPS


def test_save_reopen_and_advance() -> None:
    app = start()
    app.file_uploader(key="fcd_summary").set_value(
        ("summary.xml", SUMMARY, "application/xml")
    ).run()
    app.file_uploader(key="fcd_tripinfo").set_value(
        ("tripinfo.xml", TRIPS, "application/xml")
    ).run()
    assert not app.session_state["_fcd_project"].linked
    app.checkbox[1].check().run()
    app.button(key="fcd_peak").click().run()
    app.selectbox(key="fcd_vehicle_2").select("white").run()
    app.checkbox(key="fcd_prepare").check().run()
    assert not app.exception and app.get("download_button")
    data = app.session_state["_fcd_project"].download(2, "white")
    fresh = AppTest.from_function(_viewer, default_timeout=30).run()
    fresh.toggle(key="fcd_open").set_value(True).run()
    fresh.radio(key="fcd_source").set_value("Reopen project").run()
    fresh.file_uploader(key="fcd_reopen").set_value(("p.json", data, "application/json")).run()
    assert not fresh.exception and not any("Exact time" in t.value for t in fresh.text)
    fresh.checkbox[0].check().run()
    assert fresh.slider(key="fcd_frame").value == 2
    assert fresh.selectbox(key="fcd_vehicle_2").value == "white"
    assert any("Exact vehicle ID · white" in t.value for t in fresh.text)
    assert any("8 running" in t.value for t in fresh.text)
    fresh.button(key="fcd_next").click().run()
    assert fresh.slider(key="fcd_frame").value == 3
    assert any("No exact summary time" in t.value for t in fresh.caption)
    assert any("No exact vehicle ID" in t.value for t in fresh.caption)

    # Use the restored cursor as the start of a hypothetical interval.
    fresh.toggle(key="si_open").set_value(True).run()
    fresh.button(key="si_use_paused").click().run()
    assert not fresh.exception
    assert fresh.selectbox(key="si_start").value == 2
    assert fresh.slider(key="fcd_frame").value == 3
    assert any(m.label == "Selected frames" and m.value == "2" for m in fresh.metric)
