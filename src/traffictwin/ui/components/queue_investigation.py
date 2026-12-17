"""Queue-peak investigation rendered inside a panel the host has already opened.

The host owns the opener, the task card and any replay controls. This component
chooses a run, a roadside unit and one of its recorded peak samples, shows the
observed samples, and lists infrastructure tasks whose recorded execution target
is that unit within a chosen arrival window. It returns the chosen side, an
optional exact task and the measured sample timestamp.
"""

from __future__ import annotations

from typing import Literal, cast

import streamlit as st

from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.queue_investigation import (
    DEFAULT_AFTER_S,
    DEFAULT_BEFORE_S,
    MAX_WINDOW_S,
    NEARBY_LIMIT,
    TASK_LIMIT,
    QueueInvestigation,
    RsuPeak,
    TaskWindow,
    build_queue_investigation,
    fmt,
    nearby_samples,
    sample_rows,
    task_compact,
    tasks_near_sample,
    validate_window,
)
from traffictwin.ui.services.task_drilldown import DrilldownTask

Side = Literal["baseline", "variation"]
_SIDES: tuple[Side, ...] = ("baseline", "variation")
_TIMES_SHOWN = 8


@st.cache_resource(max_entries=8, show_spinner=False)  # type: ignore[untyped-decorator]
def _investigation(
    path: str, fingerprint: str | None, _analysis: BundleAnalysis
) -> QueueInvestigation:
    del path, fingerprint  # Cache keys only.
    return build_queue_investigation(_analysis)


def _cached(analysis: BundleAnalysis) -> QueueInvestigation:
    found = _investigation(str(analysis.source_path), analysis.validation.fingerprint, analysis)
    return cast(QueueInvestigation, found)


def _side_keys(key: str, side: Side) -> tuple[str, ...]:
    return tuple(f"{key}_{name}_{side}" for name in ("rsu", "peak", "task", "task_guard"))


def _guard_sources(key: str, baseline: BundleAnalysis, variation: BundleAnalysis) -> None:
    """Forget selections made against a run that is no longer in this pair."""

    state = st.session_state
    for side, analysis in zip(_SIDES, (baseline, variation), strict=True):
        source = (str(analysis.source_path), analysis.validation.fingerprint)
        guard = f"{key}_source_{side}"
        if state.get(guard) != source:
            for name in _side_keys(key, side):
                state.pop(name, None)
        state[guard] = source


def _choose_run(
    key: str, baseline: BundleAnalysis, variation: BundleAnalysis
) -> tuple[BundleAnalysis, Side]:
    same = (
        baseline.source_path == variation.source_path
        and baseline.validation.fingerprint == variation.validation.fingerprint
    )
    if same:
        st.caption("Baseline and variation are the same recorded run.")
        return variation, "variation"
    runs: dict[Side, BundleAnalysis] = {"baseline": baseline, "variation": variation}

    def label(side: Side) -> str:
        manifest = runs[side].validation.manifest
        run_id = manifest.run.run_id if manifest else runs[side].source_path.name
        return f"{side.title()} · {run_id}"

    if st.session_state.get(f"{key}_run") not in runs:
        st.session_state.pop(f"{key}_run", None)
    side = st.radio(
        "Run", list(runs), index=1, format_func=label, horizontal=True, key=f"{key}_run"
    )
    chosen: Side = side if side in runs else "variation"
    return runs[chosen], chosen


def _peak_label(peak: RsuPeak) -> str:
    count = len(peak.peak_times)
    noun = "sample" if count == 1 else "samples"
    return f"{peak.rsu_id} · max {fmt(peak.maximum)} tasks · {count} {noun}"


def _choose_peak(key: str, side: Side, inv: QueueInvestigation) -> tuple[RsuPeak, float]:
    state = st.session_state
    peaks = {r.rsu_id: r for r in inv.rsus if r.maximum is not None}
    rsu_key, peak_key = f"{key}_rsu_{side}", f"{key}_peak_{side}"
    if state.get(rsu_key) not in peaks:
        state.pop(rsu_key, None)
        default = inv.default_rsu
        if default is not None:
            state[rsu_key] = default.rsu_id
    rsu_col, time_col = st.columns([3, 2])
    rsu_id = rsu_col.selectbox(
        "Roadside unit",
        list(peaks),
        format_func=lambda value: _peak_label(peaks[value]),
        key=rsu_key,
        help="Maximum recorded queue length, the same value as the run's maximum-queue "
        "measurement for this unit.",
    )
    peak = peaks[rsu_id]
    if state.get(peak_key) not in peak.peak_times:
        state.pop(peak_key, None)

    def time_label(value: float) -> str:
        sample = peak.sample_at(value)
        flag = " · rows disagree" if sample is not None and sample.conflicting else ""
        return f"{value:.12g} s{flag}"

    sample_s = time_col.selectbox(
        "Peak sample",
        list(peak.peak_times),
        format_func=time_label,
        key=peak_key,
        help="Each recorded timestamp at which this unit reports its maximum queue.",
    )
    return peak, float(sample_s)


def _render_observed(key: str, peak: RsuPeak, sample_s: float) -> None:
    sample = peak.sample_at(sample_s)
    rows = ", ".join(str(r) for r in sample.rows) if sample else "unknown"
    st.markdown(f"**Observed sample** · {peak.rsu_id} at {sample_s:.12g} s")
    times = peak.peak_times
    shown = ", ".join(f"{t:.12g}" for t in times[:_TIMES_SHOWN])
    more = f" and {len(times) - _TIMES_SHOWN:,} more" if len(times) > _TIMES_SHOWN else ""
    tie = (
        f" Tied at {len(times):,} timestamps: {shown}{more} s."
        if len(times) > 1
        else " Recorded at one timestamp."
    )
    st.caption(
        f"Maximum recorded queue length {fmt(peak.maximum)} tasks.{tie} "
        f"Source rows {rows}. {peak.recorded_rows:,} rows with a value"
        + (
            f", {peak.missing_rows:,} without one (not counted as zero)"
            if peak.missing_rows
            else ""
        )
        + "."
    )
    if sample is not None and sample.conflicting:
        st.warning(
            "Rows at this timestamp record different queue lengths: "
            + " / ".join(fmt(v) for v in sample.values)
            + " tasks. None is preferred over another."
        )
    if peak.duplicate_times:
        st.caption(
            f"{peak.duplicate_times:,} timestamps of this unit have more than one row; "
            "their rows are listed separately, not merged."
        )
    count = st.number_input(
        "Nearby recorded samples either side",
        min_value=0,
        max_value=NEARBY_LIMIT,
        value=2,
        step=1,
        key=f"{key}_nearby",
    )
    nearby = nearby_samples(peak, sample_s, int(count))
    st.dataframe(
        sample_rows(nearby, sample_s),
        hide_index=True,
        width="stretch",
        height=min(36 * (len(nearby) + 1) + 2, 282),
        key=f"{key}_samples",
        column_config={"Time (s)": st.column_config.NumberColumn(format="%.3f")},
    )
    st.caption("Recorded rows only. No value is interpolated between samples.")


def _render_window(
    key: str, inv: QueueInvestigation, peak: RsuPeak, sample_s: float
) -> TaskWindow | None:
    st.markdown("**Inferred context** · incoming infrastructure tasks")
    st.caption(
        "Tasks whose recorded execution target is this unit and whose arrival falls in the "
        "window. Arriving near the sample does not mean a task was in the sampled queue, "
        "and it does not explain the peak."
    )
    before_col, after_col = st.columns(2)
    before = before_col.number_input(
        "Window before sample (s)",
        min_value=0.0,
        max_value=MAX_WINDOW_S,
        value=DEFAULT_BEFORE_S,
        step=1.0,
        format="%.3f",
        key=f"{key}_before",
    )
    after = after_col.number_input(
        "Window after sample (s)",
        min_value=0.0,
        max_value=MAX_WINDOW_S,
        value=DEFAULT_AFTER_S,
        step=1.0,
        format="%.3f",
        key=f"{key}_after",
    )
    try:
        before_s, after_s = validate_window(float(before), float(after))
    except ValueError as exc:
        st.warning(str(exc))
        return None
    if inv.task_note:
        st.info(inv.task_note)
        return None
    window = tasks_near_sample(inv, peak.rsu_id, sample_s, before_s, after_s)
    if window.note:
        st.caption(window.note)
    extra = []
    if window.other_rsu:
        extra.append(f"{window.other_rsu:,} recorded at another unit")
    if window.unresolved:
        extra.append(
            f"{window.unresolved:,} with a missing or unrecorded target, not assignable to any unit"
        )
    st.caption(
        f"{len(window.tasks):,} infrastructure tasks executing at {peak.rsu_id} arrived between "
        f"{window.start_s:.12g} s and {window.end_s:.12g} s"
        + (f" · {'; '.join(extra)}" if extra else "")
        + "."
    )
    return window


def _choose_task(
    key: str, side: Side, inv: QueueInvestigation, window: TaskWindow
) -> DrilldownTask | None:
    state = st.session_state
    choice_key, guard_key = f"{key}_task_{side}", f"{key}_task_guard_{side}"
    shown = window.tasks[:TASK_LIMIT]
    by_row = {w.task.source_row: w for w in shown}
    guard = (inv.fingerprint, window.rsu_id, window.sample_s, window.start_s, window.end_s)
    if state.get(guard_key) != guard or state.get(choice_key) not in by_row:
        state.pop(choice_key, None)
    state[guard_key] = guard
    if not shown:
        st.info("No infrastructure task at this unit arrived in the window.")
        return None
    row = st.selectbox(
        "Matching task",
        list(by_row),
        format_func=lambda value: task_compact(by_row[value]),
        index=None,
        placeholder="Choose a task to inspect",
        key=choice_key,
        help="Arrival (offset from the sample) · vehicle · task · outcome · latency / deadline.",
    )
    if len(window.tasks) > TASK_LIMIT:
        st.caption(f"Showing the first {TASK_LIMIT:,} tasks. Narrow the window.")
    if row is None:
        return None
    return by_row[row].task


def render_queue_investigation(
    baseline: BundleAnalysis, variation: BundleAnalysis, *, key: str
) -> tuple[Side, DrilldownTask | None, float] | None:
    """Render inside an open panel. Returns ``None`` until a peak sample exists."""

    if not (baseline.analysis_ready or variation.analysis_ready):
        st.info("Neither run was accepted, so their queues cannot be inspected.")
        return None
    _guard_sources(key, baseline, variation)
    analysis, side = _choose_run(key, baseline, variation)
    inv = _cached(analysis)
    if inv.unavailable:
        st.info(inv.unavailable)
        return None
    silent = sum(1 for r in inv.rsus if r.maximum is None)
    if silent:
        st.caption(
            f"{silent:,} roadside units have rows but no recorded queue length and are not listed."
        )
    peak, sample_s = _choose_peak(key, side, inv)
    _render_observed(key, peak, sample_s)
    window = _render_window(key, inv, peak, sample_s)
    task = _choose_task(key, side, inv, window) if window is not None else None
    return side, task, sample_s
