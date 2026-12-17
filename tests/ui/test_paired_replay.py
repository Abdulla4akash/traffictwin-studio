"""Linked baseline/variation replay: shared clock, per-side counts and explicit gaps."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from streamlit.testing.v1 import AppTest

from traffictwin.canonical.records import (
    IncidentRecord,
    InfrastructureRecord,
    TaskRecord,
    VehicleStateRecord,
)
from traffictwin.canonical.tables import CanonicalTables
from traffictwin.domain.enums import Decision, TaskClass
from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.ingestion.manifest import FileDeclaration
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.paired_replay import (
    UNAVAILABLE_NO_FRAMES,
    UNAVAILABLE_TIME_CONTRACT,
    PairedReplay,
    PairedReplayUnavailable,
    build_paired_replay,
    first_large_gap,
    side_frame,
)
from traffictwin.ui.state import ReplayClockState

FIXTURES = Path("tests/fixtures/bundles")


def _task(index: int, arrival: float, completion: float | None) -> TaskRecord:
    return TaskRecord(
        source_file="tasks.csv",
        source_row=index + 1,
        task_id=f"t{index}",
        vehicle_id=f"veh-{index % 2}",
        task_class=TaskClass.T1,
        arrival_time_s=arrival,
        deadline_ms=100,
        decision=Decision.V2I,
        completed=completion is not None,
        completion_time_s=completion,
    )


def _vehicle(time: float, vehicle: str, x: float) -> VehicleStateRecord:
    return VehicleStateRecord(
        source_file="vehicle_state.csv",
        source_row=1,
        timestamp_s=time,
        vehicle_id=vehicle,
        x=x,
        y=0.0,
    )


def _analysis(
    name: str, tables: CanonicalTables, *, environment: str = "synthetic", units: bool = True
) -> BundleAnalysis:
    validation = validate_bundle(FIXTURES / name)
    manifest = validation.manifest
    assert manifest is not None
    files = dict(manifest.files)
    files["vehicle_state"] = FileDeclaration(
        path="vehicle_state.csv", units={"x": "m", "y": "m"} if units else {}
    )
    manifest = manifest.model_copy(
        update={
            "files": files,
            "environment": manifest.environment.model_copy(update={"name": environment}),
        }
    )
    validation = replace(validation, manifest=manifest, canonical=tables)
    return BundleAnalysis(FIXTURES / name, validation, None, None, None)


def _purpose_pair() -> tuple[BundleAnalysis, BundleAnalysis]:
    base_tasks = [_task(i, 95.0 + i * 5, 96.0 + i * 5) for i in range(7)]
    stressed = [_task(i, 92.0 + i * 5, 150.0 if i < 3 else None) for i in range(11)]
    stressed.append(_task(99, 20.0, 30.0))  # outside the window
    incident = IncidentRecord(
        source_file="incidents.csv",
        source_row=1,
        incident_id="i1",
        timestamp_s=120.0,
        incident_type="lane_closure",
        duration_s=60.0,
    )
    queue = [
        InfrastructureRecord(
            source_file="infra_state.csv",
            source_row=n,
            timestamp_s=t,
            rsu_id="rsu-1",
            queue_length=q,
        )
        for n, (t, q) in enumerate(((100.0, 2.0), (130.0, 9.0), (140.0, 9.0)), start=1)
    ]
    base = CanonicalTables(
        tasks=base_tasks,
        vehicles=[_vehicle(t, "veh-a", t / 10) for t in (100.0, 110.0, 120.0, 150.0)],
    )
    variation = CanonicalTables(
        tasks=stressed,
        incidents=[incident],
        infrastructure=queue,
        vehicles=[_vehicle(t, "veh-a", 50.0 + t) for t in (100.0, 105.0, 110.0, 115.0, 150.0)],
    )
    return _analysis("baseline_valid", base), _analysis("variation_valid", variation)


def test_purpose_window_counts_are_per_side_at_150_seconds() -> None:
    replay = build_paired_replay(*_purpose_pair())
    assert isinstance(replay, PairedReplay)
    base = side_frame(replay.baseline, 150.0, vehicle_id=None)
    stressed = side_frame(replay.variation, 150.0, vehicle_id=None)
    assert (base.task_arrivals, base.task_completions) == (7, 7)
    assert (stressed.task_arrivals, stressed.task_completions) == (11, 3)
    assert base.incidents is None and stressed.incidents == 1
    assert stressed.active_incidents


def test_single_clock_steps_only_to_recorded_times_of_either_run() -> None:
    replay = build_paired_replay(*_purpose_pair())
    assert isinstance(replay, PairedReplay)
    clock = replay.timeline.restore(ReplayClockState())
    assert clock.current_timestamp_s == replay.timeline.timestamps[0]
    stepped = replay.timeline.step(clock.scrub(100.0), forward=True)
    assert stepped.current_timestamp_s == 101.0  # baseline completion, not interpolated
    assert set(replay.baseline.events.timestamps) <= set(replay.timeline.timestamps)
    assert set(replay.variation.events.timestamps) <= set(replay.timeline.timestamps)


def test_positions_use_source_sample_times_and_independent_vehicles() -> None:
    replay = build_paired_replay(*_purpose_pair())
    assert isinstance(replay, PairedReplay)
    base = side_frame(replay.baseline, 135.0, vehicle_id="veh-a")
    variation = side_frame(replay.variation, 135.0, vehicle_id="veh-a")
    assert base.latest_position_s == 120.0 and variation.latest_position_s == 115.0
    assert side_frame(replay.baseline, 95.0, vehicle_id=None).latest_position_s is None
    assert replay.coordinates_comparable
    assert replay.x_range is not None and replay.x_range[0] < 10.0 and replay.x_range[1] > 200.0


def test_shortcuts_cover_incident_peak_queue_and_first_large_gap() -> None:
    replay = build_paired_replay(*_purpose_pair())
    assert isinstance(replay, PairedReplay)
    found = {(s.side, s.kind): s.timestamp_s for s in replay.shortcuts}
    assert found[("variation", "incident")] == 120.0
    assert found[("variation", "peak_queue")] == 130.0  # first of the tied peaks
    assert found[("variation", "large_gap")] == 115.0
    assert ("baseline", "incident") not in found
    assert first_large_gap((0.0, 1.0)) is None
    assert first_large_gap((0.0, 1.0, 2.0, 3.0)) is None


def test_incompatible_or_empty_pairs_are_explicitly_unavailable() -> None:
    base, variation = _purpose_pair()
    other = _analysis("variation_valid", variation.validation.canonical, environment="sumo")
    result = build_paired_replay(base, other)
    assert isinstance(result, PairedReplayUnavailable)
    assert result.reason_codes == (UNAVAILABLE_TIME_CONTRACT,)
    empty = _analysis("variation_valid", CanonicalTables())
    result = build_paired_replay(base, empty)
    assert isinstance(result, PairedReplayUnavailable)
    assert result.reason_codes == (UNAVAILABLE_NO_FRAMES,)
    undeclared = _analysis("variation_valid", variation.validation.canonical, units=False)
    replay = build_paired_replay(base, undeclared)
    assert isinstance(replay, PairedReplay)
    assert not replay.coordinates_comparable and replay.x_range is None


def _app() -> None:
    import streamlit as st
    from tests.ui.test_paired_replay import _purpose_pair

    from traffictwin.ui.components.paired_replay import render_paired_replay

    base, variation = _purpose_pair()
    if st.session_state.get("swap"):
        base, variation = variation, base
    render_paired_replay(base, variation, key="pr")


def test_component_is_opt_in_and_resets_state_when_pair_changes() -> None:
    app = AppTest.from_function(_app).run()
    assert not app.exception
    assert not app.button and not app.number_input
    app.toggle(key="pr_enabled").set_value(True).run()
    assert not app.exception
    assert app.number_input(key="pr_jump").value == 20.0
    app.number_input(key="pr_jump").set_value(150.0).run()
    labels = {m.label: m.value for m in app.metric}
    assert labels["Arrivals (60 s)"] in {"7", "11"}
    app.button(key="pr_back").click().run()
    earlier = app.number_input(key="pr_jump").value
    assert earlier is not None and earlier < 150.0
    app.selectbox(key="pr_variation_vehicle").set_value("veh-a").run()
    app.session_state["swap"] = True
    app.run()
    assert not app.exception
    assert app.number_input(key="pr_jump").value == 20.0
    assert app.selectbox(key="pr_variation_vehicle").value == "All vehicles"
