"""Opt-in linked baseline/variation replay on one source clock."""

from __future__ import annotations

from time import monotonic

import streamlit as st

from traffictwin.ui.charts import corridor_figure
from traffictwin.ui.components.replay_bookmarks import BOOKMARK_STATE, render_replay_bookmarks
from traffictwin.ui.components.unavailable import render_unavailable_panel
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.paired_replay import (
    LARGE_GAP_FACTOR,
    WINDOW_S,
    PairedReplay,
    PairedReplayUnavailable,
    PairedSide,
    Side,
    build_paired_replay,
    pair_fingerprint,
    side_frame,
)
from traffictwin.ui.services.task_drilldown import DrilldownTask
from traffictwin.ui.state import ReplayClockState

ALL_VEHICLES = "All vehicles"
_SPEEDS = (0.5, 1.0, 2.0, 5.0)
# Pair-specific state. Cleared whenever the selected baseline/variation pair changes.
_PAIR_STATE = (
    "clock",
    "tick",
    "jump",
    "speed",
    "baseline_vehicle",
    "variation_vehicle",
    *BOOKMARK_STATE,
)


def render_paired_replay(
    baseline: BundleAnalysis,
    variation: BundleAnalysis,
    *,
    key: str,
    selected: tuple[Side, DrilldownTask] | None = None,
    peak_time: float | None = None,
) -> float | None:
    """Open a linked replay and return the current clock for an optional export."""

    seek = selected is not None and st.button(
        f"Replay both at {selected[1].arrival_s:.12g} s",
        key=f"{key}_task_jump",
        icon=":material/compare_arrows:",
        help="Follow this vehicle only on the side where the task was recorded.",
    )
    show_peak = peak_time is not None and st.button(
        f"Replay both at peak · {peak_time:.12g} s",
        key=f"{key}_peak_jump",
        icon=":material/my_location:",
        help="Pause on the roadside observation and show the whole fleet in both runs.",
    )
    if seek or show_peak:
        st.session_state[f"{key}_enabled"] = True
    if not st.toggle(
        "Replay both",
        key=f"{key}_enabled",
        help="Step both runs on one clock in recorded source seconds. Nothing is interpolated.",
    ):
        return None
    _discard_stale_state(key, pair_fingerprint(baseline, variation))
    replay = build_paired_replay(baseline, variation)
    if isinstance(replay, PairedReplayUnavailable):
        render_unavailable_panel(
            replay.title, list(replay.missing_evidence), list(replay.reason_codes)
        )
        return None
    clock_key = f"{key}_clock"
    stored = ReplayClockState.model_validate(st.session_state.get(clock_key, {}))
    clock = replay.timeline.restore(stored)
    if show_peak and peak_time is not None:
        if clock.min_timestamp_s <= peak_time <= clock.max_timestamp_s:
            clock = clock.scrub(peak_time).pause()
            for role in ("baseline", "variation"):
                st.session_state[f"{key}_{role}_vehicle"] = ALL_VEHICLES
        else:
            st.info("This peak falls outside the shared replay range.")
    elif seek and selected is not None:
        side, task = selected
        if clock.min_timestamp_s <= task.arrival_s <= clock.max_timestamp_s:
            clock = clock.scrub(task.arrival_s).pause()
            st.session_state[f"{key}_{side}_vehicle"] = task.vehicle_id
        else:
            st.info("Outside the paired time range. Open Replay for all task events.")
    st.session_state[clock_key] = clock.model_dump(mode="json")
    st.session_state[f"{key}_tick"] = monotonic()
    render_replay_bookmarks(baseline, variation, replay, key=key, all_vehicles=ALL_VEHICLES)

    def player() -> None:
        with st.container(key=f"{key}_player", gap="small"):
            _render_player(replay, key, scheduled=clock.playing)

    st.fragment(player, run_every=0.6 if clock.playing else None)()
    return _load(key).current_timestamp_s


def _discard_stale_state(key: str, fingerprint: str) -> None:
    pair_key = f"{key}_pair"
    if st.session_state.get(pair_key) == fingerprint:
        return
    for suffix in _PAIR_STATE:
        st.session_state.pop(f"{key}_{suffix}", None)
    st.session_state[pair_key] = fingerprint


def _load(key: str) -> ReplayClockState:
    return ReplayClockState.model_validate(st.session_state[f"{key}_clock"])


def _save(key: str, clock: ReplayClockState) -> None:
    st.session_state[f"{key}_clock"] = clock.model_dump(mode="json")


def _step(key: str, replay: PairedReplay, forward: bool) -> None:
    _save(key, replay.timeline.step(_load(key), forward=forward))


def _jump(key: str, timestamp_s: float) -> None:
    _save(key, _load(key).scrub(timestamp_s).pause())


def _seek(key: str) -> None:
    _jump(key, float(st.session_state[f"{key}_jump"]))


def _render_player(replay: PairedReplay, key: str, *, scheduled: bool) -> None:
    timeline = replay.timeline
    clock = _load(key)
    now = monotonic()
    clock = timeline.tick(clock, now - st.session_state.get(f"{key}_tick", now))
    st.session_state[f"{key}_tick"] = now
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if timeline.rate:
            if clock.playing:
                if st.button("Pause", key=f"{key}_pause", icon=":material/pause:"):
                    clock = clock.pause()
            elif st.button("Play", key=f"{key}_play", icon=":material/play_arrow:"):
                clock = (
                    clock.restart()
                    if clock.current_timestamp_s >= clock.max_timestamp_s
                    else clock.play()
                )
        st.button(
            "Previous time",
            key=f"{key}_back",
            on_click=_step,
            args=(key, replay, False),
            icon=":material/skip_previous:",
            disabled=clock.current_timestamp_s <= clock.min_timestamp_s,
        )
        st.button(
            "Next time",
            key=f"{key}_forward",
            on_click=_step,
            args=(key, replay, True),
            icon=":material/skip_next:",
            disabled=clock.current_timestamp_s >= clock.max_timestamp_s,
        )
        if timeline.rate:
            speed = st.selectbox(
                "Playback speed",
                _SPEEDS,
                index=_SPEEDS.index(clock.playback_speed) if clock.playback_speed in _SPEEDS else 1,
                format_func=lambda value: f"{value:g}×",
                key=f"{key}_speed",
                width=90,
                label_visibility="collapsed",
            )
            clock = clock.model_copy(update={"playback_speed": speed})
        st.session_state[f"{key}_jump"] = clock.current_timestamp_s
        st.number_input(
            "Jump to time (s)",
            min_value=clock.min_timestamp_s,
            max_value=clock.max_timestamp_s,
            step=0.001,
            format="%.3f",
            key=f"{key}_jump",
            on_change=_seek,
            args=(key,),
            width=170,
        )
    _save(key, clock)
    if scheduled != clock.playing:
        st.rerun()

    state = "Playing" if clock.playing else "Paused"
    st.caption(
        f"**{clock.current_timestamp_s:,.3f} s** · {state} · shared source clock "
        f"{clock.min_timestamp_s:g}–{clock.max_timestamp_s:g} s · "
        f"{len(timeline.timestamps):,} recorded times across both runs · "
        "steps land on recorded times only"
    )
    if replay.shortcuts:
        with st.container(horizontal=True, gap="small"):
            for index, shortcut in enumerate(replay.shortcuts):
                st.button(
                    shortcut.label,
                    key=f"{key}_shortcut_{index}",
                    on_click=_jump,
                    args=(key, shortcut.timestamp_s),
                    help=shortcut.detail,
                    icon=":material/my_location:",
                    type="tertiary",
                )
        if any(shortcut.kind == "large_gap" for shortcut in replay.shortcuts):
            st.caption(
                f"A large gap is the first wait between position samples over "
                f"{LARGE_GAP_FACTOR:g}× that run's median sampling interval."
            )

    columns = st.columns(2, gap="medium")
    for column, side in zip(columns, replay.sides, strict=True):
        with column:
            _render_side(replay, side, key, clock.current_timestamp_s)
    st.caption(
        f"Counts include both ends of the {WINDOW_S:g}-second window. Each run shows only its "
        "own records at or before the shared time; vehicles are not matched between runs. "
        + replay.coordinate_note
    )


def _render_side(replay: PairedReplay, side: PairedSide, key: str, timestamp_s: float) -> None:
    st.markdown(f"**{side.title}** · `{side.run_label}`")
    vehicle_key = f"{key}_{side.side}_vehicle"
    options = (ALL_VEHICLES, *side.vehicle_ids)
    if st.session_state.get(vehicle_key) not in options:
        st.session_state[vehicle_key] = ALL_VEHICLES
    vehicle_id: str | None = None
    if side.vehicle_ids:
        choice = st.selectbox(
            f"{side.title} vehicle",
            options,
            key=vehicle_key,
            help="Selection applies to this run only.",
        )
        vehicle_id = None if choice == ALL_VEHICLES else choice
    frame = side_frame(side, timestamp_s, vehicle_id=vehicle_id)
    if vehicle_id is not None:
        st.caption("Arrivals and completions follow the selected vehicle. Incidents cover the run.")
    counts = st.container(horizontal=True, gap="small")
    for label, value in (
        ("Incidents", frame.incidents),
        ("Arrivals", frame.task_arrivals),
        ("Completions", frame.task_completions),
    ):
        counts.metric(
            f"{label} (60 s)",
            "—" if value is None else value,
            help=f"{frame.window_start_s:g}–{frame.timestamp_s:g} s"
            if value is not None
            else "This run has no records for this stream.",
        )
    if frame.active_incidents:
        st.badge(
            "Active incident: " + " · ".join(frame.active_incidents),
            icon=":material/warning:",
            color="orange",
        )
    if not side.has_positions:
        render_unavailable_panel(
            f"{side.title} positions unavailable",
            ["vehicle_state.csv with x and y fields"],
            ["EVIDENCE_VEHICLE_COORDINATES_UNAVAILABLE"],
        )
        return
    figure = corridor_figure(
        side.tables, timestamp_s, vehicle_id=vehicle_id, annotate_incidents=False
    )
    if figure is None or frame.latest_position_s is None:
        first = frame.first_position_s
        st.info(
            f"No position sample yet. The first is recorded at {first:g} s."
            if first is not None
            else "No position samples for this selection."
        )
        return
    st.caption(
        f"Latest position sample {frame.latest_position_s:g} s"
        + (" · end of position recording" if frame.after_last_position else "")
    )
    figure.update_layout(height=250, margin={"l": 36, "r": 8, "b": 36, "t": 8})
    if replay.coordinates_comparable and replay.x_range and replay.y_range:
        figure.update_xaxes(range=list(replay.x_range))
        figure.update_yaxes(range=list(replay.y_range))
    st.plotly_chart(
        figure,
        width="stretch",
        key=f"{key}_{side.side}_plot",
        config={"displayModeBar": False, "scrollZoom": False},
    )
