"""Recorded samples and SUMO inspector values stay bound to the displayed selection."""

from streamlit.testing.v1 import AppTest


def test_selected_point_keeps_its_own_time_and_missing_values() -> None:
    app = AppTest.from_string("""
import streamlit as st
from traffictwin.canonical.records import VehicleStateRecord
from traffictwin.canonical.tables import CanonicalTables
from traffictwin.ui.pages.operations import _render_player
from traffictwin.ui.replay_timeline import ReplayTimeline
from traffictwin.ui.state import ReplayClockState, ReplayFilters

point = VehicleStateRecord(source_file="vehicle_state.csv", source_row=1, vehicle_id="A&B",
                           timestamp_s=1.25, x=0, y=3, lane="L<1>")
later = point.model_copy(update={"timestamp_s": 2.0, "x": None, "speed_mps": 99.0})
future = point.model_copy(update={"timestamp_s": 4.0, "speed_mps": 25.0})
timeline = ReplayTimeline((1.25, 2.0, 4.0))
st.session_state["replay_clock"] = timeline.restore(ReplayClockState()).scrub(2.0).model_dump()
st.session_state["_replay_tick"] = 0.0
_render_player(CanonicalTables(vehicles=[point, later, future]), timeline,
               ReplayFilters(vehicle_id="A&B"), scheduled=False)
""").run(timeout=20)
    assert not app.exception
    assert any("Latest sample at 1.25 s" in item.value for item in app.markdown)
    assert any(item.value == "A&B" for item in app.text)
    reading = next(item.value for item in app.text if item.value.startswith("Speed"))
    assert "Speed unavailable" in reading and "Lane L<1>" in reading
    assert "Source x 0.0" in reading and "Tier unavailable" in reading


def test_sumo_readouts_follow_step_and_trip_filters() -> None:
    app = AppTest.from_string("""
from traffictwin.integration.sumo import SumoSummaryStep, SumoTripObservation, SumoTripStatus
from traffictwin.ui.pages.sumo_import import _network_results, _trip_results

step = SumoSummaryStep(source_file="summary.xml", source_record=1, time_s=0, running=1)
_network_results([step, step.model_copy(update={"source_record": 2, "time_s": 2, "waiting": 0})],
                 "run")
trip = SumoTripObservation(source_file="tripinfo.xml", source_record=1, vehicle_id="car.1",
                           reported_duration_s=3, status=SumoTripStatus.INCOMPLETE)
_trip_results([trip, trip.model_copy(update={"vehicle_id": "car.10", "source_record": 2,
               "status": SumoTripStatus.COMPLETED, "reported_arrival_time_s": 6})], "run")
""").run(timeout=20)
    assert not app.exception
    assert app.dataframe[0].value["Reported value"].iloc[0] == "—"
    app.button(key="sumo_last").click().run()
    assert app.dataframe[0].value["Reported value"].iloc[0] == "0"
    app.text_input(key="sumo_vehicle_run").set_value("CAR.1").run()
    assert not app.text
    app.selectbox(key="sumo_status_run").select("Incomplete").run()
    assert not app.exception
    assert "Vehicle car.1 · Incomplete · Record 1" in app.text[0].value
    assert "Reported arrival —" in app.text[1].value
    app.selectbox(key="sumo_status_run").select("Never departed").run()
    assert not app.exception and not app.text
