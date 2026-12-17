"""Opt-in drill-down from completion measurements to individual task records.

Nothing is indexed until the user opens the panel. Replay handoff writes only the
state that Replay's own task seek consumes, under its source fingerprint guard:
``replay_active_bundle_path`` is set to the target so Replay's dataset activation
does not reset the pending seek, and the clock is paused on the exact arrival.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, cast

import streamlit as st

from traffictwin.rendering.task_timeline import card_html, trace_card
from traffictwin.task_timeline import TaskOutcome, TaskTimeline
from traffictwin.ui.components.task_timeline import reset_task_selection
from traffictwin.ui.labels import UiPage
from traffictwin.ui.navigation import open_run
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.task_drilldown import (
    LIST_LIMIT,
    OUTCOME_ORDER,
    DrilldownTask,
    TaskDrilldown,
    TaskQuery,
    analysis_summary,
    build_task_drilldown,
    filter_tasks,
    locate,
    plan_replay_handoff,
    task_label,
    task_rows,
)
from traffictwin.ui.state import ReplayClockState, ReplayFilters

Side = Literal["variation", "baseline"]
# Replay state consumed by traffictwin.ui.components.task_timeline.apply_task_seek.
_SEEK = "_task_seek"
_RANGE = "_replay_time_range"
_REPLAY_FILTER_KEYS = (
    "replay_filter_vehicle",
    "replay_filter_rsu",
    "replay_filter_task_class",
    "replay_filter_incident",
)
_ANY = "Any"


@st.cache_resource(max_entries=8, show_spinner=False)  # type: ignore[untyped-decorator]
def _drilldown(path: str, fingerprint: str | None, _analysis: BundleAnalysis) -> TaskDrilldown:
    del path, fingerprint  # Cache keys only.
    return build_task_drilldown(_analysis)


@st.cache_resource(max_entries=4, show_spinner=False)  # type: ignore[untyped-decorator]
def _timeline(path: str, fingerprint: str | None, _analysis: BundleAnalysis) -> TaskTimeline:
    del path, fingerprint
    return TaskTimeline(_analysis.validation)


def _cached(analysis: BundleAnalysis) -> TaskDrilldown:
    indexed = _drilldown(str(analysis.source_path), analysis.validation.fingerprint, analysis)
    return cast(TaskDrilldown, indexed)


def _filter_keys(key: str) -> tuple[str, ...]:
    return tuple(f"{key}_{name}" for name in ("outcomes", "search", "rsu", "class", "time"))


def _clear_filters(key: str) -> None:
    for name in _filter_keys(key):
        st.session_state.pop(name, None)
    st.session_state[f"{key}_outcomes"] = []


def _open_in_replay(key: str, analysis: BundleAnalysis, task: DrilldownTask) -> None:
    """Pause Replay on this exact arrival with its vehicle and pinned record."""

    error = f"{key}_handoff_error"
    st.session_state.pop(error, None)
    try:
        timeline = _timeline(str(analysis.source_path), analysis.validation.fingerprint, analysis)
    except ValueError:
        st.session_state[error] = "Replay cannot open this run."
        return
    stored = st.session_state.get("replay_clock")
    speed = (
        ReplayClockState.model_validate(stored).playback_speed if isinstance(stored, dict) else 1.0
    )
    plan = plan_replay_handoff(analysis, timeline, task, playback_speed=speed)
    if plan is None:
        st.session_state[error] = (
            "This task no longer matches the run's recorded source. Reload the run and try again."
        )
        return
    reset_task_selection()
    st.session_state.pop("_replay_pick", None)
    for name in _REPLAY_FILTER_KEYS:
        st.session_state.pop(name, None)
    st.session_state["replay_filters"] = ReplayFilters().model_dump(mode="json")
    st.session_state["replay_active_bundle_path"] = plan.bundle_path
    st.session_state["replay_clock"] = plan.clock.model_dump(mode="json")
    if plan.needs_all_events:
        st.session_state[_RANGE] = "All events"
    st.session_state[_SEEK] = (plan.fingerprint, plan.index, True if plan.follow_vehicle else None)
    open_run(Path(plan.bundle_path), UiPage.OPERATIONS)


def _choose_run(
    key: str, baseline: BundleAnalysis, variation: BundleAnalysis
) -> tuple[BundleAnalysis, Side]:
    same = (
        baseline.source_path == variation.source_path
        and baseline.validation.fingerprint == variation.validation.fingerprint
    )
    if same:
        return variation, "variation"
    runs: dict[Side, BundleAnalysis] = {"variation": variation, "baseline": baseline}

    def label(side: Side) -> str:
        manifest = runs[side].validation.manifest
        run_id = manifest.run.run_id if manifest else runs[side].source_path.name
        return f"{side.title()} · {run_id}"

    side = st.radio("Run", list(runs), format_func=label, horizontal=True, key=f"{key}_run")
    chosen: Side = side if side in runs else "variation"
    return runs[chosen], chosen


def _sanitise(key: str, drilldown: TaskDrilldown) -> None:
    """Drop stale filter values that do not exist in the chosen run."""

    state = st.session_state
    if state.get(f"{key}_rsu") not in (_ANY, *drilldown.rsu_targets):
        state.pop(f"{key}_rsu", None)
    if state.get(f"{key}_class") not in (_ANY, *drilldown.task_classes):
        state.pop(f"{key}_class", None)
    bounds = drilldown.arrival_bounds
    window = state.get(f"{key}_time")
    if bounds is None or not (
        isinstance(window, tuple)
        and len(window) == 2
        and bounds[0] <= window[0] <= window[1] <= bounds[1]
    ):
        state.pop(f"{key}_time", None)
    outcomes = state.get(f"{key}_outcomes")
    valid = {o.value for o in OUTCOME_ORDER}
    if outcomes is None or not isinstance(outcomes, list):
        counts = drilldown.counts
        state[f"{key}_outcomes"] = (
            [TaskOutcome.INCOMPLETE.value] if counts[TaskOutcome.INCOMPLETE] else []
        )
    else:
        state[f"{key}_outcomes"] = [o for o in outcomes if o in valid]


def _render_filters(key: str, drilldown: TaskDrilldown) -> TaskQuery:
    counts = drilldown.counts
    picked = st.pills(
        "Outcome · none selected shows all",
        [o.value for o in OUTCOME_ORDER],
        selection_mode="multi",
        format_func=lambda value: f"{value} · {counts[TaskOutcome(value)]:,}",
        key=f"{key}_outcomes",
        help=(
            "Late and On time compare recorded latency with the task deadline. Dropped or "
            "unfinished tasks are Incomplete, never Late."
        ),
    )
    search, rsu, task_class = st.columns([2, 1, 1])
    text = search.text_input(
        "Vehicle or task ID", key=f"{key}_search", max_chars=200, placeholder="Contains…"
    )
    rsu_choice = rsu.selectbox(
        "RSU target",
        [_ANY, *drilldown.rsu_targets],
        key=f"{key}_rsu",
        disabled=not drilldown.rsu_targets,
        help="The declared target of infrastructure tasks. Local tasks have none.",
    )
    class_choice = task_class.selectbox(
        "Task class", [_ANY, *drilldown.task_classes], key=f"{key}_class"
    )
    window: tuple[float, float] | None = None
    bounds = drilldown.arrival_bounds
    if bounds is not None and bounds[0] < bounds[1]:
        chosen = st.slider(
            "Arrival time (s)",
            min_value=bounds[0],
            max_value=bounds[1],
            value=bounds,
            step=0.001,
            format="%.3f",
            key=f"{key}_time",
        )
        window = (float(chosen[0]), float(chosen[1]))
    return TaskQuery(
        outcomes=frozenset(TaskOutcome(value) for value in picked or ()),
        text=text,
        rsu_target=None if rsu_choice == _ANY else rsu_choice,
        task_class=None if class_choice == _ANY else class_choice,
        arrival_range=window,
    )


def _render_selected(
    key: str, side: Side, analysis: BundleAnalysis, tasks: tuple[DrilldownTask, ...]
) -> tuple[Side, DrilldownTask] | None:
    choice_key = f"{key}_task_{side}"
    guard_key = f"{choice_key}_source"
    fingerprint = analysis.validation.fingerprint
    by_row = {task.source_row: task for task in tasks[:LIST_LIMIT]}
    if (
        st.session_state.get(guard_key) != fingerprint
        or st.session_state.get(choice_key) not in by_row
    ):
        # A selection from another source or outside the current filters is stale.
        st.session_state.pop(choice_key, None)
    st.session_state[guard_key] = fingerprint
    row = st.selectbox(
        "Task",
        list(by_row),
        format_func=lambda value: task_label(by_row[value]),
        index=None,
        placeholder="Choose a task to see its record",
        key=choice_key,
    )
    if row is None:
        return None
    return render_task_record(key, side, analysis, by_row[row])


def render_task_record(
    key: str, side: Side, analysis: BundleAnalysis, task: DrilldownTask
) -> tuple[Side, DrilldownTask] | None:
    """Check the selected source and expose the same task-to-replay action in each view."""
    fingerprint = analysis.validation.fingerprint
    try:
        timeline = _timeline(str(analysis.source_path), fingerprint, analysis)
    except ValueError:
        st.warning("Replay cannot open this run, so its task record is unavailable.")
        return None
    index = locate(timeline, task)
    if index is None:
        st.warning("This task no longer matches the run's recorded source.")
        return None
    with st.container(border=True):
        st.html(card_html(trace_card(timeline.trace(index))))
    st.button(
        f"Open in Replay at {task.arrival_s:.12g} s",
        key=f"{key}_replay",
        icon=":material/play_circle:",
        type="primary",
        on_click=_open_in_replay,
        args=(key, analysis, task),
        help="Opens this run in Replay, paused at the arrival, following the vehicle.",
    )
    error = st.session_state.get(f"{key}_handoff_error")
    if error:
        st.warning(error)
    return side, task


def render_completion_drilldown(
    baseline: BundleAnalysis, variation: BundleAnalysis, *, key: str
) -> tuple[Side, DrilldownTask] | None:
    """Render a compact opener; index and list tasks only after the user opens it."""

    if not (baseline.analysis_ready or variation.analysis_ready):
        return None
    if not completion_opener(baseline, variation, key=key):
        return None
    return render_completion_records(baseline, variation, key=key)


def _clear_measure(key: str) -> None:
    if st.session_state.get(f"{key}_open"):
        st.session_state[f"{key}_measure"] = None


def completion_opener(baseline: BundleAnalysis, variation: BundleAnalysis, *, key: str) -> bool:
    focus = variation if variation.analysis_ready else baseline
    return bool(
        st.toggle(
            analysis_summary(focus),
            key=f"{key}_open",
            on_change=_clear_measure,
            args=(key,),
            help="Lists the task records behind the completion measurement for either run.",
        )
    )


def render_completion_records(
    baseline: BundleAnalysis, variation: BundleAnalysis, *, key: str
) -> tuple[Side, DrilldownTask] | None:
    with st.container(border=True, key=f"{key}_panel"):
        analysis, side = _choose_run(key, baseline, variation)
        drilldown = _cached(analysis)
        if drilldown.unavailable:
            st.info(drilldown.unavailable)
            return None
        total = len(drilldown.tasks)
        if drilldown.trustworthy:
            st.caption(
                f"{drilldown.completed:,} of {total:,} tasks completed · "
                f"{drilldown.incomplete:,} incomplete · run {drilldown.run_id}"
            )
        elif drilldown.caveat:
            st.caption(drilldown.caveat)
        _sanitise(key, drilldown)
        query = _render_filters(key, drilldown)
        matches = filter_tasks(drilldown, query)
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.caption(f"{len(matches):,} of {total:,} tasks match")
            st.button(
                "Clear filters",
                key=f"{key}_clear",
                on_click=_clear_filters,
                args=(key,),
                icon=":material/filter_alt_off:",
            )
        if not matches:
            st.info("No tasks match these filters. Clear them to see every task in this run.")
            return None
        rows = task_rows(matches)
        st.dataframe(
            rows,
            hide_index=True,
            width="stretch",
            height=min(36 * (len(rows) + 1) + 2, 282),
            key=f"{key}_table",
            column_config={
                "Arrival (s)": st.column_config.NumberColumn(format="%.3f"),
                "Latency (ms)": st.column_config.NumberColumn(format="%.3f"),
                "Deadline (ms)": st.column_config.NumberColumn(format="%.3f"),
            },
        )
        if len(matches) > LIST_LIMIT:
            st.caption(
                f"Showing the first {LIST_LIMIT:,} matches. Search or narrow the time range."
            )
        return _render_selected(key, side, analysis, matches)
