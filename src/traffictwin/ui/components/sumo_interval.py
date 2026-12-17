"""Compact native Streamlit UI for multi-frame hypothetical SUMO interval workloads."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, TypedDict

import plotly.graph_objects as go
import streamlit as st
from pydantic import ValidationError

from traffictwin.integration.sumo_recording import Recording
from traffictwin.rendering.task_timeline import seconds
from traffictwin.synthetic.sumo_interval import (
    EVIDENCE_LABEL,
    LIMITATIONS,
    MAX_RSUS,
    MAX_TOTAL_REQUESTS,
    MIN_RSUS,
    HypotheticalRsu,
    IntervalSettings,
    IntervalSimulation,
    default_rsus,
    simulate_interval,
)

_STATUS_COLOURS: dict[str, str] = {
    "On time": "#008776",
    "Late": "#d97706",
    "Rejected": "#c62828",
    "Out of coverage": "#64748b",
}


class _Binding(TypedDict):
    key: str
    on_change: Callable[[str], None]
    args: tuple[str]


def _defaults(recording: Recording) -> dict[str, Any]:
    last_frame = max(0, len(recording.frames) - 1)
    presets = default_rsus(recording, MAX_RSUS)
    single = default_rsus(recording, 1)[0]
    values: dict[str, Any] = {
        "si_open": False,
        "si_start": 0,
        "si_end": last_frame,
        "si_step_s": 0.0,
        "si_size": 100_000,
        "si_cycles": 1_000_000,
        "si_deadline": 200,
        "si_speed": 12,
        "si_slots": 2,
        "si_up": 20,
        "si_down": 10,
        "si_rsu_count": 1,
        "si_rsu_1_x": single.x_m,
        "si_rsu_1_y": single.y_m,
        "si_rsu_1_r": single.radius_m,
    }
    for idx in range(2, MAX_RSUS + 1):
        preset = presets[idx - 1]
        values[f"si_rsu_{idx}_x"] = preset.x_m
        values[f"si_rsu_{idx}_y"] = preset.y_m
        values[f"si_rsu_{idx}_r"] = preset.radius_m
    return values


def _switch_source(recording: Recording) -> None:
    identity = recording.fingerprint
    if st.session_state.get("_si_source") != identity:
        for key in list(st.session_state):
            if str(key).startswith("si_"):
                st.session_state.pop(key, None)
        st.session_state.pop("_si_inputs", None)
        st.session_state["_si_source"] = identity
    inputs = st.session_state.setdefault("_si_inputs", _defaults(recording))
    for key, value in inputs.items():
        st.session_state[key] = value


def _remember(key: str) -> None:
    st.session_state["_si_inputs"][key] = st.session_state[key]


def _binding(key: str) -> _Binding:
    return {"key": key, "on_change": _remember, "args": (key,)}


def _set_start_from_frame(frame_index: int) -> None:
    inputs = st.session_state["_si_inputs"]
    inputs["si_start"] = frame_index
    if int(inputs["si_end"]) < frame_index:
        inputs["si_end"] = frame_index


def _circle_points(
    x_m: float, y_m: float, radius_m: float, steps: int = 48
) -> tuple[list[float], list[float]]:
    xs: list[float] = []
    ys: list[float] = []
    for i in range(steps + 1):
        angle = 2.0 * math.pi * i / steps
        xs.append(x_m + radius_m * math.cos(angle))
        ys.append(y_m + radius_m * math.sin(angle))
    return xs, ys


def coverage_figure(recording: Recording, simulation: IntervalSimulation) -> go.Figure:
    """Compact Cartesian plot of lanes, hypothetical RSU coverage, and recorded positions."""

    chart = go.Figure()

    lane_x: list[float | None] = []
    lane_y: list[float | None] = []
    for lane in recording.lanes:
        for px, py in lane.points:
            lane_x.append(px)
            lane_y.append(py)
        lane_x.append(None)
        lane_y.append(None)
    if lane_x:
        chart.add_trace(
            go.Scatter(
                x=lane_x,
                y=lane_y,
                mode="lines",
                line={"color": "#94a3b8", "width": 3},
                connectgaps=False,
                hoverinfo="skip",
                name="Recorded lanes",
            )
        )

    for rsu in simulation.settings.rsus:
        cx, cy = _circle_points(rsu.x_m, rsu.y_m, rsu.radius_m)
        chart.add_trace(
            go.Scatter(
                x=cx,
                y=cy,
                mode="lines",
                line={"color": "#2563eb", "width": 1.5, "dash": "dot"},
                hoverinfo="skip",
                showlegend=False,
            )
        )

    chart.add_trace(
        go.Scatter(
            x=[rsu.x_m for rsu in simulation.settings.rsus],
            y=[rsu.y_m for rsu in simulation.settings.rsus],
            mode="markers+text",
            text=[rsu.rsu_id for rsu in simulation.settings.rsus],
            textposition="top center",
            marker={
                "symbol": "diamond",
                "size": 11,
                "color": "#1d4ed8",
                "line": {"color": "#ffffff", "width": 1.5},
            },
            customdata=[[rsu.rsu_id, rsu.radius_m] for rsu in simulation.settings.rsus],
            hovertemplate=(
                "%{customdata[0]} (hypothetical)<br>"
                "x %{x:g} m · y %{y:g} m<br>Radius %{customdata[1]:g} m<extra></extra>"
            ),
            name="Hypothetical RSU",
        )
    )

    for status, colour in _STATUS_COLOURS.items():
        group = [o for o in simulation.outcomes if o.status == status]
        if not group:
            continue
        chart.add_trace(
            go.Scatter(
                x=[o.x_m for o in group],
                y=[o.y_m for o in group],
                mode="markers",
                marker={
                    "size": 8,
                    "color": colour,
                    "opacity": 0.85,
                    "line": {"color": "#ffffff", "width": 1},
                },
                customdata=[
                    [
                        o.vehicle,
                        o.frame_number,
                        seconds(o.time_s),
                        o.rsu_id or "None",
                        o.status,
                    ]
                    for o in group
                ],
                hovertemplate=(
                    "%{customdata[0]} · Frame %{customdata[1]} (%{customdata[2]})<br>"
                    "x %{x:g} m · y %{y:g} m<br>"
                    "RSU: %{customdata[3]} · %{customdata[4]}<extra></extra>"
                ),
                name=status,
            )
        )

    chart.update_layout(
        height=300,
        margin={"l": 44, "r": 12, "t": 12, "b": 40},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        hovermode="closest",
        xaxis={"title": "x (m)", "zeroline": False},
        yaxis={"title": "y (m)", "zeroline": False, "scaleanchor": "x", "scaleratio": 1},
        uirevision=recording.fingerprint,
    )
    return chart


def render_interval(recording: Recording, frame_index: int) -> None:
    """Render compact hypothetical multi-frame interval controls for a paused SUMO recording."""

    if not recording.frames:
        st.info("This recording has no frames to model.")
        return

    clamped_frame = max(0, min(frame_index, len(recording.frames) - 1))
    _switch_source(recording)

    if not st.toggle(
        "Model a time interval",
        **_binding("si_open"),
        help="Run a hypothetical multi-frame FIFO queue simulation on recorded vehicle positions.",
    ):
        return

    total_frames = len(recording.frames)
    with st.container(border=True):
        st.subheader("Interval workload model")
        st.badge("Hypothetical · separate from observation", color="blue")
        st.caption(LIMITATIONS)

        def _frame_label(idx: int) -> str:
            frame = recording.frames[idx]
            return f"Frame {idx + 1} · {seconds(frame.time_s)} ({len(frame.vehicles)})"

        inputs = st.session_state["_si_inputs"]
        start_val = max(0, min(int(inputs["si_start"]), total_frames - 1))
        end_val = max(start_val, min(int(inputs["si_end"]), total_frames - 1))
        inputs["si_start"] = st.session_state["si_start"] = start_val
        inputs["si_end"] = st.session_state["si_end"] = end_val

        c1, c2, c3 = st.columns([2, 2, 1.5])
        start_frame = int(
            c1.selectbox(
                "Start frame",
                range(total_frames),
                format_func=_frame_label,
                **_binding("si_start"),
            )
        )
        if int(st.session_state["si_end"]) < start_frame:
            inputs["si_end"] = st.session_state["si_end"] = start_frame
        end_frame = int(
            c2.selectbox(
                "End frame",
                range(start_frame, total_frames),
                format_func=_frame_label,
                **_binding("si_end"),
            )
        )
        sample_interval_s = float(
            c3.number_input(
                "Sample every (s)",
                min_value=0.0,
                max_value=86_400.0,
                step=0.5,
                format="%.2f",
                help=(
                    "0 selects every recorded frame. "
                    "Irregular timestamps are preserved without interpolation."
                ),
                **_binding("si_step_s"),
            )
        )

        if clamped_frame != start_frame:
            st.button(
                f"Start at paused frame (Frame {clamped_frame + 1})",
                key="si_use_paused",
                on_click=_set_start_from_frame,
                args=(clamped_frame,),
            )

        r1, r2, r3 = st.columns(3)
        size_bytes = int(
            r1.number_input("Bytes per request", 1, 1_000_000_000, **_binding("si_size"))
        )
        cycles = int(
            r2.number_input("Cycles per request", 1, 1_000_000_000, **_binding("si_cycles"))
        )
        deadline_ms = int(r3.number_input("Deadline (ms)", 1, 60_000, **_binding("si_deadline")))

        q1, q2 = st.columns(2)
        waiting_spaces = int(
            q1.number_input("Waiting spaces per RSU", 0, 1_000, **_binding("si_slots"))
        )
        server_mcycles_s = int(
            q2.number_input("RSU speed (million cycles/s)", 1, 10_000, **_binding("si_speed"))
        )
        with st.expander("Link rate and return delay"):
            l1, l2 = st.columns(2)
            uplink_mbps = int(
                l1.number_input("Upload rate (Mbit/s)", 1, 10_000, **_binding("si_up"))
            )
            return_ms = int(l2.number_input("Return time (ms)", 0, 10_000, **_binding("si_down")))

        rsu_count = int(
            st.selectbox(
                "Hypothetical RSUs",
                list(range(MIN_RSUS, MAX_RSUS + 1)),
                **_binding("si_rsu_count"),
            )
        )
        rsus: list[HypotheticalRsu] = []
        for idx in range(1, rsu_count + 1):
            x_col, y_col, rad_col = st.columns(3)
            rx = float(
                x_col.number_input(
                    f"RSU {idx} x (m)",
                    min_value=-1e9,
                    max_value=1e9,
                    step=10.0,
                    format="%.1f",
                    **_binding(f"si_rsu_{idx}_x"),
                )
            )
            ry = float(
                y_col.number_input(
                    f"RSU {idx} y (m)",
                    min_value=-1e9,
                    max_value=1e9,
                    step=10.0,
                    format="%.1f",
                    **_binding(f"si_rsu_{idx}_y"),
                )
            )
            rr = float(
                rad_col.number_input(
                    f"RSU {idx} radius (m)",
                    min_value=1.0,
                    max_value=1_000_000.0,
                    step=10.0,
                    format="%.1f",
                    **_binding(f"si_rsu_{idx}_r"),
                )
            )
            rsus.append(HypotheticalRsu(rsu_id=f"rsu-{idx}", x_m=rx, y_m=ry, radius_m=rr))

        try:
            settings = IntervalSettings(
                start_frame=start_frame,
                end_frame=end_frame,
                sample_interval_s=sample_interval_s,
                size_bytes=size_bytes,
                cycles=cycles,
                deadline_ms=deadline_ms,
                server_mcycles_s=server_mcycles_s,
                waiting_spaces=waiting_spaces,
                uplink_mbps=uplink_mbps,
                return_ms=return_ms,
                rsus=tuple(rsus),
            )
            simulation = simulate_interval(recording, settings)
        except (ValueError, ValidationError) as exc:
            st.warning(str(exc))
            return

        totals = simulation.totals
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Selected frames", f"{totals.selected_frames:,}")
        m2.metric("On time", f"{totals.on_time:,}")
        m3.metric("Late", f"{totals.late:,}")
        m4.metric("Rejected", f"{totals.rejected:,}")
        m5.metric("Out of coverage", f"{totals.out_of_coverage:,}")

        st.caption(
            f"{totals.observed_vehicles:,} recorded vehicle observations "
            f"(cap {MAX_TOTAL_REQUESTS:,}) · {totals.covered_offers:,} covered offers · "
            f"{totals.empty_frames:,} empty frames · "
            "continuous FIFO backlog across frames (pace 1×)."
        )

        st.plotly_chart(
            coverage_figure(recording, simulation),
            width="stretch",
            key=f"si_plot_{recording.fingerprint}",
            config={"displayModeBar": False, "scrollZoom": False},
        )

        st.markdown("**Per-RSU summary (hypothetical)**")
        st.dataframe(
            [
                {
                    "RSU": rsu.rsu_id,
                    "x (m)": rsu.x_m,
                    "y (m)": rsu.y_m,
                    "Radius (m)": rsu.radius_m,
                    "Offered": rsu.offered,
                    "On time": rsu.on_time,
                    "Late": rsu.late,
                    "Rejected": rsu.rejected,
                    "Max waiting": rsu.max_waiting_ahead,
                    "Work (Mcycles)": round(rsu.offered_cycles / 1_000_000, 3),
                }
                for rsu in simulation.rsus
            ],
            hide_index=True,
            width="stretch",
        )

        st.markdown("**Frame-level summary (hypothetical)**")
        st.dataframe(
            [
                {
                    "Frame": frame.frame_number,
                    "Time (s)": frame.time_s,
                    "Vehicles": frame.observed_vehicles,
                    "Covered": frame.covered_offers,
                    "Out of coverage": frame.out_of_coverage,
                    "On time": frame.on_time,
                    "Late": frame.late,
                    "Rejected": frame.rejected,
                    "Work (Mcycles)": round(frame.offered_cycles / 1_000_000, 3),
                }
                for frame in simulation.frames
            ],
            hide_index=True,
            width="stretch",
        )

        payload = simulation.export()
        st.download_button(
            "Download hypothetical interval export",
            data=payload,
            file_name="sumo-interval-hypothetical.json",
            mime="application/json",
            key="si_export",
            icon=":material/download:",
            on_click="ignore",
            help=f"Labelled {EVIDENCE_LABEL} with settings and source SHA-256 hashes.",
        )
        with st.expander("Inspect hypothetical export"):
            st.caption(
                f"Evidence label: {EVIDENCE_LABEL} · "
                f"Network SHA-256: {simulation.network_sha256[:12]}… · "
                f"Positions SHA-256: {simulation.positions_sha256[:12]}…"
            )
            st.code(payload, language="json")
