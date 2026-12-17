"""One source selection for completion, latency, queues and replay."""

from __future__ import annotations

import streamlit as st

from traffictwin.ui.components.completion_drilldown import (
    completion_opener,
    render_completion_records,
    render_task_record,
)
from traffictwin.ui.components.latency_investigation import render_latency_investigation
from traffictwin.ui.components.paired_replay import render_paired_replay
from traffictwin.ui.components.queue_investigation import render_queue_investigation
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.paired_replay import Side
from traffictwin.ui.services.task_drilldown import DrilldownTask


def _close_tasks(key: str) -> None:
    if st.session_state.get(f"{key}_measure") is not None:
        st.session_state[f"{key}_open"] = False


def render_investigation(
    baseline: BundleAnalysis, variation: BundleAnalysis, *, key: str
) -> tuple[float | None, str | None]:
    """Render one metric inspector at a time and return the exportable cursor and task."""
    if not (baseline.analysis_ready or variation.analysis_ready):
        return None, None
    drill = f"{key}_drill"
    with st.container(horizontal=True, gap="medium", vertical_alignment="center"):
        opened = completion_opener(baseline, variation, key=drill)
        measure = st.segmented_control(
            "Investigate a measurement",
            ["Latency percentiles", "Queue peaks"],
            selection_mode="single",
            label_visibility="collapsed",
            key=f"{drill}_measure",
            on_change=_close_tasks,
            args=(drill,),
        )
    selected: tuple[Side, DrilldownTask] | None = None
    peak_time: float | None = None
    if opened:
        selected = render_completion_records(baseline, variation, key=drill)
    elif measure:
        with st.container(border=True, key=f"{key}_investigation"):
            if measure == "Latency percentiles":
                selected = render_latency_investigation(baseline, variation, key=f"{key}_latency")
            else:
                peak = render_queue_investigation(baseline, variation, key=f"{key}_queue")
                if peak is not None:
                    side, task, peak_time = peak
                    if task is not None:
                        selected = side, task
            if selected is not None:
                side, task = selected
                source = baseline if side == "baseline" else variation
                selected = render_task_record(f"{key}_record", side, source, task)

    timestamp = render_paired_replay(
        baseline, variation, key=f"{key}_paired", selected=selected, peak_time=peak_time
    )
    return timestamp, selected[1].task_id if selected is not None else None
