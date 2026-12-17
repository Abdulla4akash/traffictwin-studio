"""P95/P99 task-latency investigation rendered inside a panel the host already opened.

Task rows are indexed only when this function runs, once per source fingerprint
and percentile. The host renders the task card and Replay actions for the task
this returns; this component adds no navigation of its own.
"""

from __future__ import annotations

from typing import Literal, cast

import streamlit as st

from traffictwin.ui.services.latency_investigation import (
    PERCENTILE_LABELS,
    PERCENTILE_SPECS,
    LatencyInvestigation,
    PercentileLabel,
    RankedTask,
    build_latency_investigation,
    format_position,
    format_weight,
    ranked_rows,
    recorded_percentile,
)
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.task_drilldown import DrilldownTask

Side = Literal["variation", "baseline"]
_COLUMNS = {
    "Latency (ms)": st.column_config.NumberColumn(format="%.3f"),
    "Arrival (s)": st.column_config.NumberColumn(format="%.3f"),
    "Source row": st.column_config.NumberColumn(format="%d"),
}


@st.cache_resource(max_entries=8, show_spinner=False)  # type: ignore[untyped-decorator]
def _investigation(
    path: str, fingerprint: str | None, label: str, _analysis: BundleAnalysis
) -> LatencyInvestigation:
    del path, fingerprint  # Cache keys only.
    return build_latency_investigation(_analysis, cast(PercentileLabel, label))


def _run_id(analysis: BundleAnalysis) -> str:
    manifest = analysis.validation.manifest
    return manifest.run.run_id if manifest else analysis.source_path.name


def _ms(value: float) -> str:
    return f"{value:,.3f} ms"


def _same(baseline: BundleAnalysis, variation: BundleAnalysis) -> bool:
    return (
        baseline.source_path == variation.source_path
        and baseline.validation.fingerprint == variation.validation.fingerprint
    )


def _choose(
    key: str, baseline: BundleAnalysis, variation: BundleAnalysis
) -> tuple[Side, PercentileLabel, dict[Side, BundleAnalysis]]:
    runs: dict[Side, BundleAnalysis] = (
        {"variation": variation}
        if _same(baseline, variation)
        else {"variation": variation, "baseline": baseline}
    )
    run_col, pct_col = st.columns([3, 1])
    side: Side = "variation"
    if len(runs) > 1:
        picked = run_col.radio(
            "Run",
            list(runs),
            format_func=lambda s: f"{s.title()} · {_run_id(runs[s])}",
            horizontal=True,
            key=f"{key}_run",
        )
        side = picked if picked in runs else "variation"
    else:
        run_col.caption(f"Run · {_run_id(variation)}")
    chosen = pct_col.radio(
        "Percentile",
        list(PERCENTILE_LABELS),
        horizontal=True,
        key=f"{key}_pct",
        help="P95: 95% of timed tasks were at or below this latency. P99: 99%.",
    )
    label: PercentileLabel = chosen if chosen in PERCENTILE_LABELS else "P95"
    return side, label, runs


def _render_recorded(label: PercentileLabel, runs: dict[Side, BundleAnalysis]) -> None:
    columns = st.columns(len(runs))
    for column, (side, analysis) in zip(columns, runs.items(), strict=True):
        recorded = recorded_percentile(analysis, label)
        if recorded.value is None:
            column.metric(f"{side.title()} {label}", "Unavailable")
            column.caption(recorded.unavailable or "No value recorded.")
            continue
        column.metric(f"{side.title()} {label}", _ms(recorded.value))
        noun = "task" if recorded.sample_size == 1 else "tasks"
        column.caption(f"Recorded from {recorded.sample_size:,} timed {noun}")


def _population(item: LatencyInvestigation) -> str:
    ex = item.exclusions
    if ex is None:
        return ""
    return (
        f"{item.timed:,} of {item.total_tasks:,} tasks have a recorded latency and are counted · "
        f"left out: {ex.incomplete:,} incomplete, {ex.untimed:,} completed without a "
        f"recorded latency, {ex.invalid:,} with an unusable latency"
    )


def _render_formula(item: LatencyInvestigation) -> None:
    lower, upper = item.lower, item.upper
    assert lower and upper and item.position is not None and item.recorded.value is not None
    assert item.lower_weight is not None and item.upper_weight is not None
    _, percent = PERCENTILE_SPECS[item.recorded.label]
    position = (
        f"Position = 1 + ({item.timed:,} − 1) × {percent / 100:g} = "
        f"**{format_position(item.position)}**"
    )
    if lower.position == upper.position:
        detail = (
            f"This falls exactly on task {lower.task.task_id}, so {item.recorded.label} = "
            f"{_ms(lower.latency_ms)}."
        )
    else:
        detail = (
            f"{item.recorded.label} = {format_weight(item.lower_weight)} × "
            f"{_ms(lower.latency_ms)} (position {lower.position}) + "
            f"{format_weight(item.upper_weight)} × {_ms(upper.latency_ms)} "
            f"(position {upper.position}) = **{_ms(item.recorded.value)}**"
        )
    st.markdown(f"{position}  \n{detail}")
    tied = [r for r in item.contributors if r.ties > 1]
    if tied:
        st.caption(
            " · ".join(
                f"{r.ties:,} tasks share {_ms(r.latency_ms)}; the value is the same whichever "
                "of them is shown"
                for r in tied
            )
        )
    st.caption("Exact match with the recorded value, using the metric engine's own calculation.")


def _render_distribution(key: str, item: LatencyInvestigation) -> None:
    if not item.distribution or item.recorded.value is None:
        return
    values = [{"low": b.low_ms, "high": b.high_ms, "tasks": b.count} for b in item.distribution]
    st.vega_lite_chart(
        {
            "height": 110,
            "layer": [
                {
                    "data": {"values": values},
                    "mark": {"type": "bar", "color": "#8a94a6"},
                    "encoding": {
                        "x": {"field": "low", "type": "quantitative", "title": "Latency (ms)"},
                        "x2": {"field": "high"},
                        "y": {"field": "tasks", "type": "quantitative", "title": "Tasks"},
                        "tooltip": [
                            {"field": "low", "title": "From (ms)", "format": ".3f"},
                            {"field": "high", "title": "To (ms)", "format": ".3f"},
                            {"field": "tasks", "title": "Tasks"},
                        ],
                    },
                },
                {
                    "data": {"values": [{"value": item.recorded.value}]},
                    "mark": {"type": "rule", "color": "#c0392b", "strokeWidth": 2},
                    "encoding": {"x": {"field": "value", "type": "quantitative"}},
                },
            ],
        },
        width="stretch",
        key=f"{key}_chart",
    )
    assert item.minimum_ms is not None and item.maximum_ms is not None
    st.caption(
        f"Timed task latencies range from {_ms(item.minimum_ms)} to {_ms(item.maximum_ms)}. "
        f"The red line marks the recorded {item.recorded.label}. "
        f"{item.tail_total:,} {'task is' if item.tail_total == 1 else 'tasks are'} at or above it."
    )


def _table(key: str, rows: list[dict[str, object]], *, max_height: int = 282) -> None:
    st.dataframe(
        rows,
        hide_index=True,
        width="stretch",
        height=min(36 * (len(rows) + 1) + 2, max_height),
        key=key,
        column_config=_COLUMNS,
    )


def _pick(
    key: str, side: Side, label: PercentileLabel, item: LatencyInvestigation
) -> tuple[Side, DrilldownTask] | None:
    choices: dict[int, tuple[str, RankedTask]] = {}
    for ranked in item.contributors:
        choices[ranked.task.index] = ("Contributor", ranked)
    for ranked in item.tail:
        choices.setdefault(ranked.task.index, ("High latency", ranked))
    choice_key = f"{key}_task_{side}"
    guard_key = f"{choice_key}_source"
    guard = (item.fingerprint, label)
    if st.session_state.get(guard_key) != guard or st.session_state.get(choice_key) not in choices:
        st.session_state.pop(choice_key, None)  # Stale: other source or percentile.
    st.session_state[guard_key] = guard

    def describe(index: int) -> str:
        role, r = choices[index]
        return (
            f"{role} · position {r.position} · {_ms(r.latency_ms)} · {r.task.task_id} · "
            f"{r.task.vehicle_id}"
        )

    index = st.selectbox(
        "Task to inspect",
        list(choices),
        format_func=describe,
        index=None,
        placeholder="Choose a contributor or high-latency task",
        key=choice_key,
    )
    if index is None:
        return None
    return side, choices[index][1].task


def render_latency_investigation(
    baseline: BundleAnalysis, variation: BundleAnalysis, *, key: str
) -> tuple[Side, DrilldownTask] | None:
    """Explain a recorded P95/P99 latency and return a chosen task for the host."""

    if not (baseline.analysis_ready or variation.analysis_ready):
        st.info("Neither run was accepted, so task latency cannot be investigated.")
        return None
    side, label, runs = _choose(key, baseline, variation)
    _render_recorded(label, runs)
    analysis = runs[side]
    item = cast(
        LatencyInvestigation,
        _investigation(str(analysis.source_path), analysis.validation.fingerprint, label, analysis),
    )
    population = _population(item)
    if population:
        st.caption(population)
    for caveat in item.caveats:
        st.caption(caveat)
    if item.unavailable or not item.matches_recorded:
        st.info(item.unavailable or f"{label} cannot be explained for this run.")
        return None
    _render_formula(item)
    _render_distribution(key, item)
    st.markdown(f"**Timed tasks around {label}** · sorted by latency")
    _table(f"{key}_bracket", ranked_rows(item.neighbourhood, item))
    st.markdown(f"**Tasks at or above {label}** · highest first")
    _table(f"{key}_tail", ranked_rows(item.tail, item), max_height=246)
    if item.tail_total > len(item.tail):
        st.caption(f"Showing the {len(item.tail):,} highest of {item.tail_total:,} tasks.")
    return _pick(key, side, label, item)
