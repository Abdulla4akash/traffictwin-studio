"""Opt-in arrival pace sweep for the queue planner on recorded synthetic arrivals."""

from __future__ import annotations

import streamlit as st

from traffictwin.synthetic.queue_capacity import (
    PACES,
    SCOPE,
    CapacitySweep,
    RoleSummary,
    sweep_capacity,
    sweep_identity,
)
from traffictwin.synthetic.queue_lab import Comparison

_RESULT = "ql_cap_result"


def _pace(value: int | None) -> str:
    return "none tested" if value is None else f"{value}×"


def _apply_pace(pace: int, sweep_id: str) -> None:
    """Set the planner's arrival rate before it renders. Ignore stale or untested paces."""

    stored = st.session_state.get(_RESULT)
    inputs = st.session_state.get("_ql_inputs")
    if (
        not isinstance(stored, CapacitySweep)
        or stored.sweep_id != sweep_id
        or pace not in stored.paces
        or pace not in PACES
        or not isinstance(inputs, dict)
    ):
        return
    inputs["ql_pace"] = pace
    st.session_state["ql_pace"] = pace


def _remember(key: str) -> None:
    """Keep the host planner's restored inputs in step with this toggle."""

    inputs = st.session_state.get("_ql_inputs")
    if isinstance(inputs, dict):
        inputs[key] = st.session_state[key]


def _verdict(name: str, role: RoleSummary, target: int) -> str:
    if role.fastest_meeting is None:
        text = f"{name}: no tested pace meets {target}% in all five cases"
    else:
        text = (
            f"{name}: fastest tested pace meeting {target}% in all five cases "
            f"{role.fastest_meeting}×"
        )
    return f"{text} · first failed pace {_pace(role.first_failed)}"


def render_capacity(report: Comparison, *, which: int, open_key: str = "ql_cap_open") -> None:
    """Compare the selected plan with the reference across tested arrival paces.

    ``open_key`` must already be bound by the host so the toggle survives navigation.
    """

    if report.burst is not None:
        return
    if not st.toggle(
        "Arrival pace sweep",
        key=open_key,
        on_change=_remember,
        args=(open_key,),
        help="Replay the same requests at every arrival rate in the menu above.",
    ):
        return
    with st.container(border=True):
        st.subheader("Arrival pace sweep")
        st.caption(SCOPE)
        try:
            current = sweep_identity(report, which)
        except ValueError as error:
            st.info(str(error))
            return
        title = report.plans[which].plan.title
        target = report.settings.target_percent
        st.text(f"Selected · {title}  vs  Reference · unchanged")
        stored = st.session_state.get(_RESULT)
        if isinstance(stored, CapacitySweep) and stored.sweep_id != current:
            st.session_state.pop(_RESULT, None)
            stored = None
            st.caption(
                "The source, plan or queue settings changed, so the earlier sweep was cleared."
            )
        if not isinstance(stored, CapacitySweep):
            if st.button(
                f"Run {len(PACES)} paces × 5 cases",
                key="ql_cap_run",
                icon=":material/speed:",
                help="Replays the reference and the selected plan. Kept until inputs change.",
            ):
                try:
                    stored = sweep_capacity(report, which)
                except ValueError as error:
                    st.error(str(error))
                    return
                st.session_state[_RESULT] = stored
            else:
                return
        _results(stored, report.settings.pace, target)


def _results(sweep: CapacitySweep, pace: int, target: int) -> None:
    summary = sweep.summary(target)
    n = sweep.offers
    chosen, base = summary.selected, summary.reference
    if chosen.fastest_meeting is None:
        st.warning(_verdict("Selected", chosen, target))
    else:
        st.success(_verdict("Selected", chosen, target))
    st.text(_verdict("Reference", base, target))
    if chosen.recovered or base.recovered:
        parts = [
            f"{name} passes again at {', '.join(_pace(p) for p in role.recovered)} "
            f"after failing at {_pace(role.first_failed)}"
            for name, role in (("Selected", chosen), ("Reference", base))
            if role.recovered
        ]
        st.warning(
            "Results are not monotone across tested paces. " + "; ".join(parts) + ". "
            "Check each pace rather than assuming a threshold."
        )
    rows = []
    for point in sweep.points:
        ref, sel = point.reference_on_time, point.selected_on_time
        rows.append(
            {
                "Pace": f"{point.pace}×" + (" (current)" if point.pace == pace else ""),
                "Reference worst": f"{min(ref)} / {n}",
                "Reference nominal": f"{ref[0]} / {n}",
                "Selected worst": f"{min(sel)} / {n}",
                "Selected nominal": f"{sel[0]} / {n}",
                "Selected rejected (most)": max(point.selected_rejected),
                "Selected meets": "Yes" if sweep.meets(point.pace, "selected", target) else "No",
            }
        )
    st.dataframe(rows, hide_index=True, width="stretch")
    st.caption(
        f"Counts are on-time tasks out of {n} scored offers from {sweep.start_task}, rejections "
        f"included. Worst is the lowest of five cases. Target {target}% applies to every case. "
        "Rows are the only paces run; gaps between them are untested."
    )
    if st.session_state.get("ql_cap_pick") not in sweep.paces:
        default = chosen.fastest_meeting
        st.session_state["ql_cap_pick"] = default if default is not None else sweep.paces[0]
    left, right = st.columns([2, 1], vertical_alignment="bottom")
    choice = left.selectbox(
        "Tested pace",
        sweep.paces,
        format_func=lambda p: (
            f"{p}× · " + ("meets target" if sweep.meets(p, "selected", target) else "below target")
        ),
        key="ql_cap_pick",
    )
    right.button(
        "Current pace" if choice == pace else "Apply pace",
        key="ql_cap_apply",
        on_click=_apply_pace,
        args=(choice, sweep.sweep_id),
        disabled=choice == pace,
        help="Set the arrival rate above to this tested pace and recalculate the planner.",
        width="stretch",
    )
    st.download_button(
        "Download pace sweep (CSV)",
        data=sweep.to_csv(target),
        file_name="queue-pace-sweep.csv",
        mime="text/csv",
        key="ql_cap_export",
        icon=":material/download:",
        on_click="ignore",
        help="One row per pace, plan and case with exact counts, rejections and the sweep ID.",
    )
    st.caption(f"Sweep {sweep.sweep_id}")
