"""In-memory playback of lane geometry and floating car data, separate from import."""

from __future__ import annotations

import hashlib
from time import monotonic

import plotly.graph_objects as go
import streamlit as st

from traffictwin.integration.sumo_project import MAX_PROJECT_MIB, SumoProject, open_project
from traffictwin.integration.sumo_recording import (
    MAX_MIB,
    Frame,
    Recording,
    read_recording,
)
from traffictwin.rendering.task_timeline import seconds
from traffictwin.ui.components.queue_lab import render_burst
from traffictwin.ui.components.sumo_hotspots import render_hotspots, reset_hotspots
from traffictwin.ui.components.sumo_interval import render_interval
from traffictwin.ui.components.sumo_project import PROJECT, attach_outputs, render_project
from traffictwin.ui.components.vehicle_selection import vehicle_hit

_DATA = "_fcd_recording"
_FRAME = "_fcd_cursor"
_FOLLOW = "_fcd_selection"
_SLIDER = "fcd_frame"
_PLAYING = "_fcd_playing"
_LAST = "_fcd_last_tick"


def map_figure(recording: Recording, frame: Frame, selected: str | None) -> go.Figure:
    """Pin aspect and extent to lane geometry. Avoid connecting disjoint lanes."""

    x: list[float | None] = []
    y: list[float | None] = []
    for lane in recording.lanes:
        for a, b in lane.points:
            x.append(a)
            y.append(b)
        x.append(None)
        y.append(None)
    chart = go.Figure()
    chart.add_trace(
        go.Scatter(
            x=x,
            y=y,
            mode="lines",
            line={"color": "#8092a7", "width": 6},
            connectgaps=False,
            hoverinfo="skip",
            name="Lane centre",
        )
    )
    if frame.vehicles:
        chart.add_trace(
            go.Scatter(
                x=[v.x for v in frame.vehicles],
                y=[v.y for v in frame.vehicles],
                mode="markers",
                marker={
                    "size": [19 if v.name == selected else 13 for v in frame.vehicles],
                    "color": [
                        "#ea841a" if v.name == selected else "#008776" for v in frame.vehicles
                    ],
                    "line": {"color": "#ffffff", "width": 2},
                },
                customdata=[[v.name, v.lane, v.speed_mps] for v in frame.vehicles],
                hovertemplate=(
                    "%{customdata[0]}<br>%{customdata[1]} · %{customdata[2]} m/s"
                    "<br>x %{x} m · y %{y} m<extra></extra>"
                ),
                unselected={"marker": {"opacity": 1}},
                name="Recorded vehicle",
            )
        )

    def extent(values: list[float | None]) -> list[float]:
        finite = [v for v in values if v is not None]
        lo, hi = min(finite), max(finite)
        pad = max(6.0, (hi - lo) * 0.10)
        return [lo - pad, hi + pad]

    chart.update_layout(
        height=390,
        showlegend=False,
        clickmode="event+select",
        hovermode="closest",
        dragmode="pan",
        margin={"l": 6, "r": 6, "t": 6, "b": 6},
        xaxis={"visible": False, "range": extent(x)},
        yaxis={"visible": False, "range": extent(y), "scaleanchor": "x", "scaleratio": 1},
        uirevision=recording.fingerprint,
    )
    return chart


def _reset() -> None:
    for key in ("fcd_prepare", PROJECT, _DATA, _FRAME, _FOLLOW, _PLAYING, _LAST, _SLIDER):
        st.session_state.pop(key, None)
    reset_hotspots()


def _seek(number: int | None = None) -> None:
    st.session_state[_PLAYING] = False
    if number is not None:
        st.session_state[_FRAME] = number


def _jump_to(fingerprint: str, number: int, vehicle: str) -> bool:
    """Pause on a recorded frame and select a vehicle only if both still exist."""

    recording = st.session_state.get(_DATA)
    if not isinstance(recording, Recording) or recording.fingerprint != fingerprint:
        return False
    if type(number) is not int or not 1 <= number <= len(recording.frames):
        return False
    if all(v.name != vehicle for v in recording.frames[number - 1].vehicles):
        return False
    st.session_state[_FOLLOW] = vehicle
    _seek(number)
    return True


def _scrub() -> None:
    _seek(int(st.session_state[_SLIDER]))


def _select(key: str) -> None:
    st.session_state[_FOLLOW] = st.session_state[key]
    _seek()


def _pick(key: str, names: tuple[str, ...]) -> None:
    name = vehicle_hit(st.session_state.get(key), names)
    if name is not None:
        st.session_state[_FOLLOW] = name
        _seek()


def _toggle_play(length: int) -> None:
    playing = not st.session_state.get(_PLAYING, False)
    if playing and st.session_state.get(_FRAME) == length:
        st.session_state[_FRAME] = 1
    st.session_state[_PLAYING] = playing
    st.session_state[_LAST] = monotonic()


def _player(recording: Recording, *, scheduled: bool) -> None:
    total = len(recording.frames)
    state = st.session_state
    number = int(state.get(_FRAME, 1))
    playing = state.get(_PLAYING, False)
    now = monotonic()
    if playing and now - state.get(_LAST, now) >= 0.42:
        number = min(total, number + 1)
        state[_FRAME] = number
        state[_LAST] = now
        if number == total:
            state[_PLAYING] = playing = False
    if bool(playing) != scheduled:
        st.rerun()
    if total > 1:
        # Keep the cursor independent of widget cleanup when a timer starts or stops.
        state[_SLIDER] = number
        st.slider("Recorded frame", 1, total, key=_SLIDER, on_change=_scrub)
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.button(
                "Pause" if playing else "Play",
                key="fcd_play",
                on_click=_toggle_play,
                args=(total,),
                type="primary",
            )
            st.button(
                "Previous frame",
                key="fcd_back",
                on_click=_seek,
                args=(number - 1,),
                disabled=number == 1,
            )
            st.button(
                "Next frame",
                key="fcd_next",
                on_click=_seek,
                args=(number + 1,),
                disabled=number == total,
            )
            st.button(
                "Busiest frame",
                key="fcd_peak",
                on_click=_seek,
                args=(recording.busiest + 1,),
                help="First frame containing the largest number of recorded vehicles.",
            )
            st.caption("Playback advances one recorded frame per tick.")
    frame = recording.frames[number - 1]
    names = tuple(v.name for v in frame.vehicles)
    if state.get(_FOLLOW) not in names:
        state.pop(_FOLLOW, None)
    left, right = st.columns([3, 2], vertical_alignment="center")
    with right:
        st.subheader(f"{seconds(frame.time_s)} · {len(names):,} observed")
        if names:
            choice = f"fcd_vehicle_{number}"
            selected = state.get(_FOLLOW, names[0])
            state[_FOLLOW] = state[choice] = selected
            st.selectbox("Vehicle on the map", names, key=choice, on_change=_select, args=(choice,))
            vehicle = next(v for v in frame.vehicles if v.name == selected)
            st.text(f"Lane {vehicle.lane} · {vehicle.pos_m:g} m along lane")
            st.text(f"x {vehicle.x:g} m · y {vehicle.y:g} m")
            st.metric("Vehicle speed", f"{vehicle.speed_mps:g} m/s")
            st.caption(
                "Click a marker or choose a vehicle above. Orange marks the selection. "
                "When it leaves the frame, the first available vehicle is selected."
            )
        else:
            selected = None
            st.info("No vehicles in this frame. Positions are never interpolated.")
    key = f"fcd_map_{recording.fingerprint}_{number}"
    with left:
        st.plotly_chart(
            map_figure(recording, frame, selected),
            width="stretch",
            key=key,
            on_select=lambda: _pick(key, names),
            selection_mode="points",
            config={"displayModeBar": False, "scrollZoom": False},
        )
    if playing:
        st.caption("Pause on a vehicle to compare hypothetical computing requests.")
    else:
        render_project(recording, number, selected)
        render_interval(recording, number - 1)
    if not playing and selected is not None:
        render_burst(recording, number - 1, selected)


def render_recording(recording: Recording) -> None:
    """Use the same player on every frame, including those without positions."""

    with st.expander("Recording details and file hashes"):
        st.text(f"{len(recording.frames):,} frames · {len(recording.lanes):,} lanes")
        st.text(f"Network SHA-256 {recording.network_sha256}")
        st.text(f"Positions SHA-256 {recording.positions_sha256}")
        st.caption(
            "The viewer checks lane names and compares positions with lane geometry. "
            "These checks cannot establish that the files came from the same simulation."
        )
    # The ranking and CSV depend on the selected window, not the playback tick.
    render_hotspots(recording, _jump_to)
    scheduled = bool(st.session_state.get(_PLAYING, False))
    st.fragment(_player, run_every=0.6 if scheduled else None)(recording, scheduled=scheduled)


def show_recording_viewer() -> bool:
    """Leave the existing trip and summary importer in its own view."""

    if not st.toggle("Replay SUMO trajectories", key="fcd_open", on_change=_reset):
        return False
    st.subheader("Vehicle map")
    st.caption(
        "Choose a matching SUMO network and a vehicle-only floating car data (FCD) export. "
        "The viewer reads both files in this session. It saves nothing to the registry "
        "and does not use the trip results folder."
    )
    if (
        st.radio(
            "Playback source",
            ["XML files", "Reopen project"],
            horizontal=True,
            key="fcd_source",
            on_change=_reset,
        )
        == "Reopen project"
    ):
        upload = st.file_uploader(
            "SUMO playback project (.json)",
            type=["json"],
            key="fcd_reopen",
            max_upload_size=MAX_PROJECT_MIB,
            on_change=_reset,
        )
        if upload is None:
            return True
        project = st.session_state.get(PROJECT)
        if not isinstance(project, SumoProject):
            try:
                project, cursor, active = open_project(upload.getvalue())
            except ValueError as exc:
                st.error(str(exc))
                return True
            st.session_state[PROJECT] = project
            st.session_state[_DATA] = project.recording
            st.session_state[_FRAME] = cursor
            if active is not None:
                st.session_state[_FOLLOW] = active
        st.caption("Cartesian metres confirmed at save. SHA-256 checks integrity only.")
        if project.linked and not st.checkbox(
            "I confirm the embedded optional outputs came from this same run.",
            key="fcd_reconfirm_" + hashlib.sha256(upload.getvalue()).hexdigest(),
        ):
            _seek()
            return True
        render_recording(project.recording)
        return True
    with st.expander("File requirements and a local example"):
        st.write(
            "Use two-dimensional lane shapes and the default Cartesian x, y, lane, pos "
            "and speed fields in metres and seconds. Geographic coordinates are unsupported. "
            "Each file can be up to 8 MiB. Use up to 50,000 lane vertices, 20,000 frames, "
            "2,000 vehicles per frame and 50,000 vehicle observations in total."
        )
        st.write(
            "In a copy of the project’s synthetic square folder, run the command below "
            "with Eclipse SUMO. Choose square.net.xml and the resulting positions.xml."
        )
        st.code(
            "sumo -c square.sumocfg --seed 42 --begin 0 --end 120 --fcd-output positions.xml",
            language="bash",
        )
    left, right = st.columns(2)
    network = left.file_uploader(
        "Network (.net.xml)", type=["xml"], key="fcd_net", max_upload_size=MAX_MIB, on_change=_reset
    )
    positions = right.file_uploader(
        "Vehicle positions (.xml)",
        type=["xml"],
        key="fcd_positions",
        max_upload_size=MAX_MIB,
        on_change=_reset,
    )
    if network is None or positions is None:
        return True
    net, fcd = network.getvalue(), positions.getvalue()
    net_hash, fcd_hash = hashlib.sha256(net).hexdigest(), hashlib.sha256(fcd).hexdigest()
    if not st.checkbox(
        "These positions use this network’s Cartesian coordinates in metres.",
        key=f"fcd_confirm_{net_hash}_{fcd_hash}",
    ):
        st.session_state.pop(_DATA, None)
        st.session_state[_PLAYING] = False
        return True
    recording = st.session_state.get(_DATA)
    if (
        not isinstance(recording, Recording)
        or recording.network_sha256 != net_hash
        or recording.positions_sha256 != fcd_hash
    ):
        try:
            recording = read_recording(net, fcd)
        except ValueError as exc:
            st.error(str(exc))
            return True
        st.session_state[_DATA] = recording
    attach_outputs(net, fcd, recording)
    render_recording(recording)
    return True
