"""Inspect a user-supplied RSU observation window."""

from hashlib import sha256

import plotly.graph_objects as go
import streamlit as st

from traffictwin.ui.components.badges import badge_row
from traffictwin.ui.rsu_monitor_services import (
    EXAMPLE,
    RsuLoadProfile,
    RsuMonitorView,
    build_rsu_monitor_view,
)
from traffictwin.ui.state import UiConfig


def render(config: UiConfig) -> None:
    st.title("RSU Monitor")
    badge_row(["READ-ONLY", "NOT LIVE"])
    st.caption(
        "Paste one run with one row per RSU at each timestamp (up to 10,000 rows). "
        "Pressure divides active tasks by the RSU’s fixed concurrency limit. "
        "It does not measure CPU utilisation or waiting-room capacity. "
        "Each sample has equal weight regardless of time between samples."
    )
    with st.expander("Synthetic CSV example"):
        st.code(EXAMPLE, language=None)
        st.caption(
            "Use IDs of 1–64 letters or digits (ASCII), with dots, underscores or hyphens "
            "allowed after the first character. Use nonnegative numbers and a decimal point "
            "for fractions. Limit input to 1,000,000 characters."
        )
    text = st.text_area("RSU observations CSV", key="rsu_monitor_csv")
    if not text.strip():
        return
    try:
        view = build_rsu_monitor_view(text)
    except ValueError as exc:
        st.error(str(exc))
        return
    source = "Synthetic example" if text.strip() == EXAMPLE.strip() else "User input"
    identity = view.identity
    st.text(f"{source} · {identity.run_key} · SHA-256 {sha256(text.encode()).hexdigest()}")
    columns = st.columns(3)
    columns[0].metric("RSUs in window", identity.rsu_count)
    columns[1].metric("Sampled points", identity.point_count)
    columns[2].metric("Window (s)", identity.window_duration_s)
    st.caption(f"Time range {identity.first_timestamp_s}–{identity.last_timestamp_s} seconds.")
    _render_asymmetry(view)
    _render_selected_rsu(view)
    st.caption("Per-RSU energy and completed task counts are unavailable from these observations.")


def _render_asymmetry(view: RsuMonitorView) -> None:
    asymmetry = view.asymmetry
    st.subheader("Load asymmetry across all RSUs")
    share = asymmetry.busiest_observation_share
    if share is None:
        st.caption("All samples are idle. Active task shares are undefined.")
    else:
        st.text(
            f"{asymmetry.busiest_rsu_reference} has the highest mean pressure "
            f"({asymmetry.highest_mean_pressure:.3f}) and accounts for {share:.1%} "
            f"of sampled active tasks. {asymmetry.saturated_rsu_count} of "
            f"{asymmetry.rsu_count} RSUs reached capacity at least once."
        )
    st.dataframe(
        [
            {
                "RSU": profile.rsu_reference,
                "mean pressure": round(profile.mean_pressure, 6),
                "peak pressure": round(profile.peak_pressure, 6),
                "mean in-flight tasks": round(profile.mean_active_task_count, 4),
                "peak in-flight tasks": profile.peak_active_task_count,
                "mean backlog (ms)": round(profile.mean_backlog_ms, 3),
                "peak backlog (ms)": round(profile.peak_backlog_ms, 3),
                "saturated share": round(profile.saturated_share, 6),
                "max concurrent": profile.max_concurrent_tasks,
            }
            for profile in view.profiles
        ],
        hide_index=True,
        width="stretch",
    )


def _render_selected_rsu(view: RsuMonitorView) -> None:
    st.subheader("One RSU over the window")
    reference = st.selectbox(
        "RSU (listed busiest first)",
        view.rsu_references,
        key="rsu_monitor_selected",
    )
    profile = view.profile_for(str(reference))
    if profile is None:
        st.info("That RSU is not present in this window.")
        return
    columns = st.columns(4)
    columns[0].metric("Mean pressure", f"{profile.mean_pressure:.3f}")
    columns[1].metric("Peak pressure", f"{profile.peak_pressure:.3f}")
    columns[2].metric("Peak backlog (ms)", f"{profile.peak_backlog_ms}")
    columns[3].metric("Peak in-flight tasks", profile.peak_active_task_count)
    st.caption(
        f"Peak pressure at second {profile.peak_pressure_timestamp_s}; "
        f"peak backlog at {profile.peak_backlog_timestamp_s}. "
        f"{profile.saturated_observation_count} of {profile.observation_count} sampled "
        f"points sat at the recorded maximum of {profile.max_concurrent_tasks} "
        "concurrent tasks."
    )
    st.plotly_chart(_queue_figure(profile), width="stretch")
    st.plotly_chart(_backlog_figure(profile), width="stretch")


def _queue_figure(profile: RsuLoadProfile) -> go.Figure:
    timestamps = [point.timestamp_s for point in profile.points]
    figure = go.Figure()
    figure.add_trace(
        go.Scatter(
            x=timestamps,
            y=[point.active_task_count for point in profile.points],
            mode="lines+markers",
            name="In-flight tasks",
        )
    )
    figure.add_trace(
        go.Scatter(
            x=timestamps,
            y=[profile.max_concurrent_tasks] * len(profile.points),
            mode="lines+markers",
            name="Recorded maximum concurrent",
            line={"dash": "dash"},
        )
    )
    figure.update_layout(
        title=f"{profile.rsu_reference}: in-flight tasks against recorded capacity",
        xaxis_title="Time (s)",
        yaxis_title="Tasks",
        height=320,
    )
    return figure


def _backlog_figure(profile: RsuLoadProfile) -> go.Figure:
    figure = go.Figure(
        go.Scatter(
            x=[point.timestamp_s for point in profile.points],
            y=[point.remaining_compute_backlog_ms for point in profile.points],
            mode="lines+markers",
            name="Remaining compute backlog",
        )
    )
    figure.update_layout(
        title=f"{profile.rsu_reference}: remaining compute backlog",
        xaxis_title="Time (s)",
        yaxis_title="Backlog (ms)",
        height=320,
    )
    return figure
