"""Task inspection controls shared with the existing Streamlit replay clock."""

from __future__ import annotations

import json
from bisect import bisect_left
from dataclasses import asdict

import streamlit as st

from traffictwin.env.bundle import TaskDecision
from traffictwin.env.model import EVIDENCE_LABEL
from traffictwin.rendering.task_timeline import card_html, seconds, trace_card
from traffictwin.task_timeline import TaskOutcome, TaskTimeline, task_outcome
from traffictwin.ui.components.queue_lab import render_queue_lab
from traffictwin.ui.state import ReplayClockState, ReplayFilters

_PENDING = "_task_seek"
_PIN = "_task_pin"
_CHOICE = "_task_on_clock"
_OUTCOME = "_task_outcome"
_RANGE = "_replay_time_range"


def reset_task_selection() -> None:
    for key in list(st.session_state):
        if str(key).startswith(("ql_", "_ql_")):
            st.session_state.pop(key, None)
    for key in (_PENDING, _PIN, _CHOICE, _OUTCOME, "_task_lookup"):
        st.session_state.pop(key, None)


def apply_task_seek(history: TaskTimeline) -> None:
    """Apply transport and filter changes before those widgets are instantiated."""

    request = st.session_state.pop(_PENDING, None)
    if not request or request[0] != history.fingerprint:
        return
    _, index, follow = request
    if not 0 <= index < len(history.tasks):
        return
    task = history.tasks[index]
    if follow is not None:
        st.session_state["replay_filter_vehicle"] = task.vehicle_id if follow else "All"
    clock = ReplayClockState.model_validate(st.session_state["replay_clock"])
    if not clock.min_timestamp_s <= task.arrival_time_s <= clock.max_timestamp_s:
        st.session_state[_RANGE] = "All events"
    # The All events axis includes this exact task. Its bounds are restored in render().
    st.session_state["replay_clock"] = (
        clock.pause()
        .model_copy(update={"current_timestamp_s": task.arrival_time_s})
        .model_dump(mode="json")
    )
    st.session_state[_PIN] = index


def _choose(fingerprint: str | None) -> None:
    index = st.session_state[_CHOICE]
    if index is not None:
        st.session_state[_PENDING] = (fingerprint, index, None)


def _seek(history: TaskTimeline, index: int, *, follow: bool | None = None) -> None:
    st.session_state[_PENDING] = (history.fingerprint, index, follow)
    st.rerun()


def _controller_record(row: TaskDecision) -> None:
    if row.decision == "local":
        st.text("Vehicle decision · local execution")
    elif row.decision == "v2v":
        st.text(f"Vehicle decision · V2V to peer {row.target}")
    elif row.drop_reason == "channel_busy":
        st.text(f"Vehicle decision · V2I via {row.ingress}")
        st.caption("The wait exceeded the channel limit. The request never reached placement.")
    else:
        st.text(f"Vehicle decision · V2I via {row.ingress}   |   Placement target · {row.target}")
        if row.ingress != row.target:
            st.caption("Forwarded from ingress to the placement target.")
        if row.state is not None:
            age = (
                "unavailable"
                if row.observation_age_us is None
                else f"{row.observation_age_us:,} μs"
            )
            st.text(f"Placement at {row.placement_us} μs · observation age {age}")
            with st.expander("State seen by the placement controller"):
                st.dataframe([asdict(node) for node in row.state], hide_index=True)
        else:
            st.caption("Placement observation and age unavailable.")
    events = [
        ("Upload started", row.upload_started_us),
        ("Upload complete", row.uploaded_us),
        ("Admitted", row.admitted_us),
        ("Compute started", row.started_us),
        ("Compute finished", row.finished_us),
        ("Returned" if row.decision == "v2i" else "Completed", row.completion_us),
    ]
    facts = [f"{name} {time:,} μs" for name, time in events if time is not None]
    if row.compute_energy_nj is not None and row.transmit_energy_nj is not None:
        facts.append(
            f"Estimated active energy · upload {row.transmit_energy_nj:,} nJ · "
            f"compute {row.compute_energy_nj:,} nJ"
        )
    if row.drop_reason:
        facts.append(f"Rejected · {row.drop_reason}")
    st.text(" · ".join(facts))


def render_task_timeline(
    history: TaskTimeline,
    filters: ReplayFilters,
    *,
    decisions: dict[str, TaskDecision] | None = None,
    environment_run: bool = False,
) -> None:
    """Keep the active arrival and its complete record visible during playback."""

    if not history.tasks:
        return
    if _PENDING in st.session_state:
        st.rerun()
    current = ReplayClockState.model_validate(st.session_state["replay_clock"])
    time = current.current_timestamp_s
    st.subheader("Task timeline")
    st.caption(
        "Follow the last matching arrival up to the clock. Choose a task to pause and jump. "
        "Each full record includes the samples before and after arrival."
    )
    left, right = st.columns([1, 2])
    outcome = left.selectbox(
        "Outcome", ["All outcomes", *(v.value for v in TaskOutcome)], key=_OUTCOME
    )
    matches = history.matching(
        vehicle_id=filters.vehicle_id,
        task_class=filters.task_class,
        outcome=None if outcome == "All outcomes" else TaskOutcome(outcome),
    )
    if len(matches) > 500:
        query = (
            st.text_input("Find a task or vehicle", key="_task_lookup", max_chars=200)
            .strip()
            .casefold()
        )
        if query:
            matches = tuple(
                i
                for i in matches
                if query in history.tasks[i].task_id.casefold()
                or query in history.tasks[i].vehicle_id.casefold()
            )
    if not matches:
        st.info("No matching tasks. Change the outcome or clear the replay filters.")
        return
    index = history.last_arrival(matches, time)
    pin = st.session_state.get(_PIN)
    if pin is not None and pin in matches and history.arrivals[pin] == time:
        index = pin
    else:
        st.session_state.pop(_PIN, None)
    position = bisect_left(matches, index) if index is not None else -1
    start = max(0, min(position - 250, len(matches) - 500))
    options = matches[start : start + 500]

    def label(i: int) -> str:
        t = history.tasks[i]
        return (
            f"{seconds(t.arrival_time_s)} · {t.vehicle_id} · {t.task_id} · {task_outcome(t).value}"
        )

    st.session_state[_CHOICE] = index
    right.selectbox(
        "Task in this run",
        options,
        format_func=label,
        placeholder="Choose an arrival",
        index=None,
        key=_CHOICE,
        on_change=_choose,
        args=(history.fingerprint,),
    )
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if st.button("Previous task", key="trace_back", disabled=position <= 0):
            _seek(history, matches[position - 1])
        if st.button("Next task", key="trace_next", disabled=position + 1 >= len(matches)):
            _seek(history, matches[position + 1])
        st.caption(f"{position + 1:,} of {len(matches):,} matching tasks")
        if index is not None:
            task = history.tasks[index]
            if filters.vehicle_id is not None:
                if st.button("Show fleet", key="trace_fleet"):
                    _seek(history, index, follow=False)
            elif (
                task.vehicle_id != "All"
                and history.has_vehicle(task.vehicle_id)
                and st.button("Follow this vehicle", key="trace_vehicle")
            ):
                _seek(history, index, follow=True)
    if len(matches) > len(options):
        st.caption("The selector shows up to 500 nearby tasks. Search the full set by ID.")
    if index is None:
        st.caption(f"The first matching arrival is at {seconds(history.arrivals[matches[0]])}.")
        if not current.playing:
            render_queue_lab(history, None)
        return
    trace = history.trace(index)
    with st.container(border=True):
        st.html(card_html(trace_card(trace)))
        if decisions is not None:
            _controller_record(decisions[trace.task_id])
    if filters.rsu_id is not None and filters.rsu_id != trace.rsu_id:
        st.caption(
            "The RSU filter affects the counts and charts. The timeline follows only "
            "the task’s declared execution target."
        )
    if not current.playing:
        data = {
            "schema": "traffictwin.task_trace.v1",
            "run_id": history.run_id,
            "source": "synthetic" if history.synthetic else "imported",
            "bundle_fingerprint": history.fingerprint,
            "scope": "Full task record. Queue observations do not measure task waiting time.",
            "trace": asdict(trace),
        }
        if environment_run:
            data.update(source="synthetic", evidence=EVIDENCE_LABEL)
        if decisions is not None:
            data["controller"] = decisions[trace.task_id].model_dump(mode="json")
        st.download_button(
            "Download task record",
            data=json.dumps(data, allow_nan=False, sort_keys=True, indent=2),
            file_name="task-record.json",
            mime="application/json",
            key="trace_download",
            on_click="ignore",
            icon=":material/download:",
            help="Includes vehicle and task identifiers from the selected source.",
        )
        render_queue_lab(history, index)
