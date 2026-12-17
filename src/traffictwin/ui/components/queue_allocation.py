"""Compact opt-in custom per-RSU allocation for the queue planner."""

from __future__ import annotations

import streamlit as st

from traffictwin.synthetic.queue_allocation import (
    allocation_cost,
    allocation_title,
    export_allocation,
    score_allocation,
    targets_of,
    validate_allocation,
    verify_allocation,
)
from traffictwin.synthetic.queue_lab import CASES, Comparison

_MAX_RECEIPT_MIB = 8


def render_allocation(report: Comparison) -> None:
    """Independent 0/1/2-block choice per RSU on the same workload."""
    targets = targets_of(report.workload)
    if not st.toggle(
        "Custom per-RSU allocation",
        key="ql_alloc_open",
        help="Assign 0, 1 or 2 extra blocks to each RSU on the same workload.",
    ):
        return
    with st.container(border=True):
        st.subheader("Custom allocation")
        st.caption(
            "Set extra blocks per RSU. No exhaustive search runs. "
            "Example with 3 RSUs: 2/1/0 concentrates upgrades where the queue "
            "builds, while 1/1/1 spreads them. Both cost the same per-block price."
        )
        if "ql_alloc_budget" not in st.session_state:
            st.session_state["ql_alloc_budget"] = report.settings.budget
        try:
            raw = {
                target: int(
                    st.number_input(
                        target,
                        0,
                        2,
                        value=int(st.session_state.get(f"ql_alloc_{i}", 0)),
                        step=1,
                        key=f"ql_alloc_{i}",
                        help=f"Extra blocks at {target} (0, 1 or 2).",
                    )
                )
                for i, target in enumerate(targets)
            }
            allocation = validate_allocation(raw, targets)
        except ValueError as error:
            st.error(str(error))
            return
        budget = int(
            st.number_input(
                "Custom budget (credits)",
                0,
                1000000,
                key="ql_alloc_budget",
                help="Editable budget for the custom allocation only.",
            )
        )
        cost = allocation_cost(allocation, report.settings)
        left = budget - cost
        if left >= 0:
            st.success(f"{allocation_title(allocation)} · {cost} credits · {left} left")
        else:
            st.error(f"{allocation_title(allocation)} · {cost} credits · over by {-left}")
        case = st.selectbox(
            "Workload case",
            CASES,
            format_func=lambda i: f"Variation {i}" if i else "Nominal",
            key="ql_alloc_case",
        )
        try:
            score = score_allocation(
                report.workload, report.start, report.settings, allocation, budget=budget
            )
        except ValueError as error:
            st.error(str(error))
            return
        reference = report.plans[0].successes[case]
        cols = st.columns(3)
        cols[0].metric("Reference on time", f"{reference} / {score.offers}")
        cols[1].metric("Custom on time", f"{score.successes[case]} / {score.offers}")
        cols[2].metric("Plan cost", f"{cost} credits")
        st.caption(
            ("Within budget" if score.cost <= budget else "Over budget")
            + " · "
            + (
                "Meets target in every case"
                if score.reaches_target
                else "Below target in at least one case"
            )
            + f" · Per-case on-time {', '.join(str(v) for v in score.successes)}."
        )
        st.write(
            f"Newly on time **{len(score.gained)}** · "
            f"No longer on time **{len(score.lost)}** · "
            f"Rejected by custom **{score.rejected}**"
        )
        st.dataframe(
            [
                {
                    "RSU": unit.target,
                    "Offers": unit.offers,
                    "On time": unit.on_time[case],
                    "Lowest of five": min(unit.on_time),
                    "Rejected": unit.rejected,
                    "Mean waiting": round(unit.mean_waiting / 1000, 3),
                }
                for unit in score.per_rsu
            ],
            hide_index=True,
            width="stretch",
        )
        st.caption("Mean waiting in ms for scored tasks at each RSU, nominal case.")
        with st.expander("Gained and lost task IDs"):
            st.text("Gained: " + ("  •  ".join(score.gained) if score.gained else "—"))
            st.text("Lost: " + ("  •  ".join(score.lost) if score.lost else "—"))
        st.download_button(
            "Download custom allocation",
            data=export_allocation(report, allocation, int(case), budget=budget),
            file_name="queue-allocation.json",
            mime="application/json",
            key="ql_alloc_export",
            icon=":material/download:",
            on_click="ignore",
            help="Includes the workload, settings, allocation and selected schedules.",
        )
        with st.expander("Check a saved allocation"):
            upload = st.file_uploader(
                "Original queue-allocation.json",
                type=["json"],
                key="ql_alloc_file",
                max_upload_size=_MAX_RECEIPT_MIB,
            )
            if upload is not None and st.button("Recalculate", key="ql_alloc_verify"):
                try:
                    found, which = verify_allocation(report, upload.getvalue())
                except ValueError as error:
                    st.error(str(error))
                else:
                    st.success(
                        "Exact match. "
                        + allocation_title(found)
                        + f" · case {which} reproduces this file."
                    )
