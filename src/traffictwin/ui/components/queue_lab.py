"""Interactive inspection of matched, synthetic FIFO replays in the local workbench."""

from __future__ import annotations

from collections.abc import Callable
from html import escape
from typing import TypedDict

import streamlit as st

from traffictwin.integration.sumo_recording import Recording
from traffictwin.rendering.task_timeline import seconds
from traffictwin.synthetic.queue_capacity import PACES
from traffictwin.synthetic.queue_lab import (
    CASES,
    LIMITATIONS,
    BurstSettings,
    Comparison,
    Execution,
    QueueSettings,
    compare_burst,
    compare_plans,
    explain_change,
    offers_for,
)
from traffictwin.synthetic.queue_receipt import MAX_RECEIPT_MIB, verify_comparison
from traffictwin.task_timeline import TaskTimeline, task_outcome
from traffictwin.ui.components.queue_allocation import render_allocation
from traffictwin.ui.components.queue_capacity import render_capacity

# Keep calculation inputs independent of fragment widget cleanup on seek, playback
# and navigation. A new run, or switching between Home, Replay and SUMO, resets them.
_DEFAULTS = {
    "ql_open": False,
    "ql_branch": False,
    "ql_burst": False,
    "ql_budget": 10,
    "ql_target": 90,
    "ql_pace": 100,
    "ql_speed": 12,
    "ql_slots": 2,
    "ql_up": 20,
    "ql_down": 10,
    "ql_vehicle": 10,
    "ql_block": 5,
    "ql_policy": 2,
    "ql_choice": 2,
    "ql_case": 0,
    "ql_size": 100_000,
    "ql_work": 1_000_000,
    "ql_due": 200,
    "ql_cap_open": False,
}


def _switch_source(fingerprint: str | None, context: str) -> None:
    identity = (fingerprint, context)
    if st.session_state.get("_ql_source") != identity:
        for key in list(st.session_state):
            if str(key).startswith("ql_"):
                st.session_state.pop(key, None)
        st.session_state.pop("_ql_focus", None)
        st.session_state.pop("_ql_inputs", None)
        st.session_state["_ql_source"] = identity
    inputs = st.session_state.setdefault("_ql_inputs", _DEFAULTS.copy())
    for key, value in inputs.items():
        st.session_state[key] = value


def _remember(key: str) -> None:
    st.session_state["_ql_inputs"][key] = st.session_state[key]


class _Binding(TypedDict):
    key: str
    on_change: Callable[[str], None]
    args: tuple[str]


def _binding(key: str) -> _Binding:
    return {"key": key, "on_change": _remember, "args": (key,)}


def _settings(*, burst: bool = False) -> QueueSettings:
    cols = st.columns(2 if burst else 3)
    budget = cols[0].number_input("Budget (credits)", 0, 1000000, **_binding("ql_budget"))
    target = cols[1].number_input("On-time target (%)", 1, 100, **_binding("ql_target"))
    pace = 1
    if not burst:
        pace = cols[2].selectbox(
            "Arrival rate",
            PACES,
            format_func=lambda x: f"{x}×",
            **_binding("ql_pace"),
        )
        st.caption(
            f"Arrival gaps are divided by {pace}. Deadlines stay fixed. "
            "Choose 1× to retain the original spacing."
        )
    with st.expander("Queue, vehicle and cost assumptions"):
        st.write(
            "One processor per roadside unit (RSU) serves tasks in upload order. "
            "The waiting room excludes the job in service. A full queue rejects new work. "
            "Local processing uses the nominal queue and workload to check the deadline."
        )
        a, b = st.columns(2)
        speed = a.number_input(
            "RSU speed (million cycles/s)",
            1,
            10000,
            **_binding("ql_speed"),
        )
        slots = b.number_input(
            "Waiting spaces per RSU",
            0,
            1000,
            **_binding("ql_slots"),
        )
        up = a.number_input("Upload rate (Mbit/s)", 1, 10000, **_binding("ql_up"))
        down = b.number_input("Return time (ms)", 0, 10000, **_binding("ql_down"))
        vehicle = a.number_input(
            "Vehicle speed (million cycles/s)",
            1,
            10000,
            **_binding("ql_vehicle"),
        )
        cost = b.number_input(
            "Credits per speed upgrade per RSU",
            1,
            10000,
            **_binding("ql_block"),
        )
        policy = a.number_input(
            "Credits to enable local processing",
            0,
            10000,
            **_binding("ql_policy"),
        )
        st.caption(
            "Each upgrade adds the original processing speed. We test one or two upgrades "
            "at one RSU or at every active RSU. The local option costs a flat fee. "
            "No purchase or external service is involved."
        )
    return QueueSettings(
        pace=pace,
        server_mcycles_s=speed,
        vehicle_mcycles_s=vehicle,
        uplink_mbps=up,
        return_ms=down,
        waiting_spaces=slots,
        block_cost=cost,
        local_cost=policy,
        budget=budget,
        target_percent=target,
    )


def _choose_plan(index: int) -> None:
    st.session_state["_ql_inputs"]["ql_choice"] = index


def _table(report: Comparison) -> None:
    lowest = report.lowest_cost
    if lowest is None:
        st.info("No tested plan meets the target in all five cases within this budget.")
    else:
        cheapest = [p for p in report.plans if p.feasible and p.cost == lowest]
        st.success(f"Lowest qualifying cost among the tested plans · {lowest} credits")
        st.text("  •  ".join(p.plan.title for p in cheapest))
        best = report.plans.index(cheapest[0])
        if best and report.plans[st.session_state["ql_choice"]] not in cheapest:
            st.button(
                "Inspect lowest-cost plan", key="ql_best", on_click=_choose_plan, args=(best,)
            )
    st.caption(
        "The target applies to every case. Nominal uses the supplied work cycles. "
        "Four additional cases vary each task’s work by up to 20% with identical "
        "changes across plans. Counts include rejected jobs in the denominator."
    )
    rows = [
        {
            "Plan": p.plan.title,
            "Credits": p.cost,
            "Nominal": f"{p.successes[0]} / {p.offers}",
            "Lowest": f"{min(p.successes)} / {p.offers}",
            "In budget": "Yes" if p.on_budget else "No",
            "Meets target": "Yes" if p.reaches_target else "No",
        }
        for p in report.plans
    ]
    with st.expander("All tested plans and costs"):
        st.dataframe(
            rows,
            hide_index=True,
            width="stretch",
            column_config={"Plan": st.column_config.TextColumn(width="medium")},
        )
        st.caption("Nominal and Lowest count on-time tasks. Lowest is the smallest of five counts.")


def _ms(us: int | None) -> str:
    return "—" if us is None else f"{us / 1000:,.3f}".rstrip("0").rstrip(".")


def _stages(base: Execution, alternative: Execution) -> None:
    """Two bars with a common time scale and an exact table for screen readers."""

    budget = base.due_us - base.offered_us
    scale = max(base.elapsed_us, alternative.elapsed_us, budget, 1)
    style = """
    <style>
    .tt-ql {--tt-due:#8f3a00;min-width:0;max-width:100%;overflow-wrap:anywhere;
      font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
    .tt-stage {font-size:.92rem;margin-bottom:.75rem;line-height:1.5;
      font-variant-numeric:tabular-nums}
    .tt-stage>div {position:relative;display:flex;
      background:color-mix(in srgb,currentColor 7%,transparent);
      border:1px solid color-mix(in srgb,currentColor 16%,transparent);
      border-radius:.375rem;height:1.05rem;margin:.45rem 0 .2rem;overflow:hidden}
    .tt-stage i {display:block;height:100%}
    .tt-stage b {position:absolute;top:0;height:100%;width:0;
      border-left:2px dashed var(--tt-due)}
    .tt-ql .st0,.tt-ql .sw0:before {background:#006b64}
    .tt-ql .st1,.tt-ql .sw1:before {background:#9fb0c3}
    .tt-ql .st2,.tt-ql .sw2:before {background:#172b40}
    .tt-ql .st3,.tt-ql .sw3:before {background:#526b91}
    .tt-stage small {display:flex;justify-content:space-between;gap:.25rem .75rem;
      flex-wrap:wrap;font-size:.78rem;opacity:.75;margin:0 0 .8rem;
      font-variant-numeric:tabular-nums;min-width:0;max-width:100%}
    .tt-stage small span {min-width:0;overflow-wrap:anywhere}
    .tt-ql-key {display:flex;gap:1rem;flex-wrap:wrap;font-size:.85rem;margin-bottom:1.1rem;
      min-width:0;max-width:100%}
    .tt-ql-key span:before {content:"";display:inline-block;width:.72rem;height:.72rem;
      margin-right:.4rem;border-radius:.16rem;
      border:1px solid color-mix(in srgb,currentColor 20%,transparent)}
    @media (prefers-color-scheme:dark) {
      .tt-ql {--tt-due:#ffb26b}
      .tt-ql .st0,.tt-ql .sw0:before {background:#3aa08f}
      .tt-ql .st1,.tt-ql .sw1:before {background:#5c7186}
      .tt-ql .st2,.tt-ql .sw2:before {background:#d7e3ef}
      .tt-ql .st3,.tt-ql .sw3:before {background:#9db4d6}
    }
    </style>"""
    key = (
        '<div class="tt-ql"><div class="tt-ql-key">'
        '<span class="sw0">Upload</span>'
        '<span class="sw1">Wait</span>'
        '<span class="sw2">Compute</span>'
        '<span class="sw3">Return</span>'
        "</div>"
    )
    markup = []
    details = []
    for name, event in (("Reference", base), ("Alternative", alternative)):
        parts = event.stages()
        path = "On vehicle" if event.path == "vehicle" else "RSU"
        title = f"{name} · {path} · {event.status}"
        if event.available_us is not None:
            title += f" · {_ms(event.elapsed_us)} ms"
        bars = "".join(
            f'<i class="st{i}" style="width:{100 * (part or 0) / scale:.8f}%"></i>'
            for i, part in enumerate(parts)
        )
        ticks = f'<small aria-hidden="true"><span>0 ms</span><span>{_ms(scale)} ms</span></small>'
        markup.append(
            f'<div class="tt-stage">{escape(title)}<div aria-hidden="true">{bars}'
            f'<b style="left:clamp(0px,calc({100 * budget / scale:.8f}% - 2px),'
            f'calc(100% - 2px))"></b></div>{ticks}</div>'
        )
        details.append(
            {
                "Model": name,
                "Upload": _ms(parts[0]),
                "Wait": _ms(parts[1]),
                "Compute": _ms(parts[2]),
                "Return": _ms(parts[3]),
                "Total": _ms(event.elapsed_us) if event.available_us is not None else "—",
            }
        )
    st.html(style + key + "".join(markup) + "</div>")
    st.caption(
        f"Both bars use a common scale from 0 to {_ms(scale)} ms. "
        f"The dashed line marks the {_ms(budget)} ms deadline. "
        "A rejected job stops at upload."
    )
    st.dataframe(details, hide_index=True, width="stretch")
    st.caption("All times in ms. Missing stages have a dash. Local tasks need no radio transfer.")


def _inspect(report: Comparison, task_id: str | None, history: TaskTimeline | None = None) -> None:
    left, right = st.columns([2, 1])
    plan = left.selectbox(
        "Alternative plan",
        range(1, len(report.plans)),
        format_func=lambda i: report.plans[i].plan.title,
        **_binding("ql_choice"),
    )
    case = right.selectbox(
        "Workload case",
        CASES,
        format_func=lambda i: f"Variation {i}" if i else "Nominal",
        **_binding("ql_case"),
    )
    result = report.plans[plan]
    matched = report.match(plan, case)
    base = matched.reference
    trial = matched.alternative
    start = report.start
    n = result.offers
    cols = st.columns(3)
    cols[0].metric("Reference on time", f"{report.plans[0].successes[case]} / {n}")
    cols[1].metric("Alternative on time", f"{result.successes[case]} / {n}")
    cols[2].metric("Plan cost", f"{result.cost} credits")
    st.caption(
        ("Within budget" if result.on_budget else "Over budget")
        + " · "
        + (
            "Meets target in every case"
            if result.reaches_target
            else "Below target in at least one case"
        )
    )

    indices = range(start, len(base))
    st.write(
        f"Newly on time **{len(matched.gained)}** · No longer on time **{len(matched.lost)}** "
        f"· Rejected by alternative **{matched.rejected}**"
    )

    def label(i: int) -> str:
        job = report.workload[i]
        return f"{job.vehicle} · {job.task}"

    default = next(
        (i for i in indices if report.workload[i].task == task_id),
        (matched.gained or matched.lost or (start,))[0],
    )
    if report.burst:
        selected = default
        st.text(label(selected))
    else:
        focus = (task_id, start)
        cursor = st.session_state.get("ql_task")
        if st.session_state.get("_ql_focus") != focus or cursor not in indices:
            cursor = default
        st.session_state["_ql_focus"] = focus
        st.session_state["ql_task"] = cursor
        selected = st.selectbox(
            "Inspect a matched task",
            indices,
            format_func=label,
            key="ql_task",
        )
    job = report.workload[selected]
    source = (
        "Hypothetical request" if report.burst else f"{job.vehicle} · {job.target} in the source"
    )
    st.text(
        f"{matched.change(selected)} · {source} · arrival at {seconds(job.arrival_s)} "
        f"· {report.work_cycles(selected, case):,} cycles · {job.size_bytes:,} bytes"
    )
    if history is not None:
        source_task = next(
            t for t in history.tasks if t.task_id == job.task and t.vehicle_id == job.vehicle
        )
        st.text(
            f"Original task outcome · {task_outcome(source_task).value}. "
            "Both schedules below come from the queue model."
        )
    st.write(explain_change(base[selected], trial[selected]))
    _stages(base[selected], trial[selected])
    with st.expander("Check every matched task"):
        st.dataframe(
            [
                {
                    "Vehicle": report.workload[i].vehicle,
                    "Task": report.workload[i].task,
                    "Reference": base[i].status,
                    "Alternative": trial[i].status,
                    "Change": matched.change(i),
                    "Alternative path": trial[i].path,
                }
                for i in indices
            ],
            hide_index=True,
            width="stretch",
        )
    st.download_button(
        "Download comparison and schedules",
        data=report.export(plan, case, focus=selected),
        file_name="queue-comparison.json",
        mime="application/json",
        key="ql_export",
        icon=":material/download:",
        on_click="ignore",
        help="Includes vehicle IDs, assumptions, five sets of counts and the selected schedules.",
    )


def _check_download(source: Recording | TaskTimeline) -> None:
    with st.expander("Check a saved comparison"):
        st.caption(
            "Recalculate the saved schedules from the same source and the settings in the "
            "download. The controls above stay unchanged. This checks reproducibility only."
        )
        upload = st.file_uploader(
            "Original queue-comparison.json",
            type=["json"],
            key=f"ql_file_{source.fingerprint}",
            max_upload_size=MAX_RECEIPT_MIB,
        )
        if upload is None or not st.button("Recalculate and check", key="ql_verify"):
            return
        try:
            saved = verify_comparison(source, upload.getvalue())
        except ValueError as exc:
            st.error(str(exc))
            return
        replay = saved.report
        plan = replay.plans[saved.which]
        case = f"Variation {saved.case}" if saved.case else "Nominal"
        st.success("Exact match. The original source and saved settings reproduce this file.")
        st.text(
            f"{plan.plan.title} · {case} · {plan.successes[saved.case]} of {plan.offers} "
            f"on time · {plan.cost} credits"
        )
        if replay.burst:
            st.text(f"Hypothetical burst · frame {replay.burst.frame_number}")
        else:
            st.text(f"Scored from {replay.workload[replay.start].task}")


def render_queue_lab(history: TaskTimeline, index: int | None, *, home: bool = False) -> None:
    if not history.synthetic:
        return
    _switch_source(history.fingerprint, "home" if home else "player")
    if not st.toggle(
        "Compare queue plans",
        **_binding("ql_open"),
        help="Run a separate synthetic model on the same infrastructure requests.",
    ):
        return
    with st.container(border=True):
        st.subheader("Queue planner")
        st.badge("Synthetic model", color="blue")
        st.caption(LIMITATIONS)
        try:
            workload = offers_for(history)
        except ValueError as error:
            st.info(str(error))
            return
        focus = history.tasks[index].task_id if index is not None else None
        available = any(o.task == focus for o in workload)
        if not available:
            st.session_state["ql_branch"] = False
            st.session_state["_ql_inputs"]["ql_branch"] = False
        start_here = not home and st.toggle(
            "Apply changes from this task",
            **_binding("ql_branch"),
            disabled=not available,
        )
        anchor = focus if available and start_here else None
        if anchor:
            st.text(f"Start with {anchor} and all arrivals at the same time.")
            st.caption(
                "Earlier offers keep the reference settings. Only tasks offered from the "
                "selected time count toward the target."
            )
        elif home:
            st.caption(
                "To try a change partway through the run, open Replay variation "
                "and choose an infrastructure task in the timeline."
            )
        elif not available:
            st.caption("Choose an infrastructure task above to start the change partway through.")
        cfg = _settings()
        cache = st.session_state.get("ql_cache")
        if not isinstance(cache, Comparison) or (
            cache.fingerprint,
            cache.settings,
            cache.workload[cache.start].arrival_s,
        ) != (
            history.fingerprint,
            cfg,
            next((o.arrival_s for o in workload if o.task == anchor), workload[0].arrival_s),
        ):
            cache = compare_plans(history, cfg, from_task=anchor)
            st.session_state["ql_cache"] = cache
        report = cache
        st.caption(
            f"Using {len(workload)} vehicle-to-infrastructure (V2I) tasks across the fleet. "
            f"{report.excluded} other tasks excluded. Each model starts empty. "
            "The reference uses the recorded targets and the rates above. "
            "Each alternative sees the same arrivals, workloads and deadlines. "
            "The original recorded outcomes stay separate."
        )
        _table(report)
        _inspect(report, focus, history)
        render_capacity(report, which=st.session_state["ql_choice"])
        render_allocation(report, case=st.session_state["ql_case"])
        _check_download(history)


def render_burst(recording: Recording, index: int, vehicle: str) -> None:
    """Separate a modeled simultaneous burst from the recorded motion above."""

    _switch_source(recording.fingerprint, "frame")
    if not st.toggle("Model one request per vehicle", **_binding("ql_burst")):
        return
    with st.container(border=True):
        st.subheader("Queue planner")
        st.badge("Hypothetical burst", color="blue")
        st.write(
            "Each visible vehicle sends one request at the selected time. "
            "All requests can reach a single hypothetical roadside unit. "
            "Vehicle ID breaks ties. The SUMO files supply no tasks or processing times."
        )
        st.caption(LIMITATIONS)
        a, b, c = st.columns(3)
        request = BurstSettings(
            size_bytes=a.number_input("Bytes per request", 1, 10**9, **_binding("ql_size")),
            cycles=b.number_input(
                "Cycles per request",
                1,
                10**9,
                **_binding("ql_work"),
            ),
            deadline_ms=c.number_input("Deadline (ms)", 1, 60_000, **_binding("ql_due")),
        )
        cfg = _settings(burst=True)
        report = compare_burst(recording, index, request, cfg)
        _table(report)
        _inspect(report, f"burst-{vehicle}")
        _check_download(recording)
        st.caption(
            "Click a different vehicle on the map to inspect its schedule. "
            "The download includes the frame number, vehicle IDs and both file hashes."
        )
