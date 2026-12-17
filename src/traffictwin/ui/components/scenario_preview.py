"""Point-in-time example traces plus an accessible view of the library comparison."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from traffictwin.demo.preview import EXAMPLE_TITLES, SIGNALS, trace_samples
from traffictwin.metrics.comparison import ComparisonReport, ComparisonStatus, MetricComparison
from traffictwin.metrics.results import MetricCollection, MetricStatus, MetricValue
from traffictwin.reporting.readout import format_measurement
from traffictwin.task_timeline import TaskTimeline
from traffictwin.ui.components.queue_lab import render_queue_lab
from traffictwin.ui.labels import UiPage
from traffictwin.ui.navigation import open_run_pair
from traffictwin.ui.services.examples import ExamplePair, example_pair
from traffictwin.ui.services.models import BundleAnalysis, ServiceError
from traffictwin.ui.tables import changed_input_rows

_INDICATORS = {
    "task.completion.rate": "Task completion",
    "task.latency.p95_ms": "P95 task latency",
    "trip.duration.p95_s": "P95 trip time",
    "infra.queue_length.max": "Peak queue",
}

# Hover formats only. Values come unchanged from the recorded samples.
_HOVER = {
    "RSU load": "%{y:.1f}%",
    "Traffic speed": "%{y:.2f} m/s",
    "Queue": "%{y:.0f} waiting",
}

# Baseline is slate-blue and dashed, the variation petrol and solid. Dark
# backgrounds get lighter tints of the same hues so both lines keep contrast.
_LINES = {
    "light": {"baseline": "#526b91", "variation": "#006b64"},
    "dark": {"baseline": "#9fb3d1", "variation": "#4fc1b4"},
}

# Ordered by priority: the comparison is the main next step from the preview.
_ACTIONS = (
    (UiPage.COMPARE, "Open comparison", "compare_arrows", "primary"),
    (UiPage.OPERATIONS, "Replay variation", "play_circle", "secondary"),
    (UiPage.RUN_OVERVIEW, "Inspect variation", "data_usage", "secondary"),
    (UiPage.PROVENANCE, "Trace provenance", "account_tree", "secondary"),
)


def _value(item: MetricComparison | None, side: str, source: MetricValue | None = None) -> str:
    if item is not None and item.status in {ComparisonStatus.AVAILABLE, ComparisonStatus.PARTIAL}:
        value = item.baseline if side == "baseline" else item.variation
        unit = item.unit
    elif source is not None and source.status is MetricStatus.AVAILABLE:
        # The other run can lack a measurement. Keep the observed side and its own unit.
        value, unit = source.value, source.unit
    else:
        return "Unavailable"
    return format_measurement(value, unit)


def comparison_table(
    report: ComparisonReport,
    *,
    show_change: bool = False,
    baseline: MetricCollection | None = None,
    variation: MetricCollection | None = None,
    variation_label: str | None = None,
) -> str:
    """Show measurements independently. Only comparison outputs can supply a change."""

    metrics = {item.metric_key: item for item in report.comparable_metrics}
    sources = {
        "baseline": baseline.by_key() if baseline else {},
        "variation": variation.by_key() if variation else {},
    }
    rows: list[str] = []
    for key, label in _INDICATORS.items():
        cells: list[str] = []
        for side, source in sources.items():
            value = _value(metrics.get(key), side, source.get(key))
            detail = ""
            if key == "task.completion.rate" and value != "Unavailable":
                completed = _value(
                    metrics.get("task.completed.count"), side, source.get("task.completed.count")
                )
                generated = _value(
                    metrics.get("task.generated.count"), side, source.get("task.generated.count")
                )
                if "Unavailable" not in (completed, generated):
                    detail = f"<small>{escape(completed)} of {escape(generated)}</small>"
            css = ' class="tt-var"' if side == "variation" else ""
            cells.append(f"<td{css}>{escape(value)}{detail}</td>")
        if show_change:
            metric = metrics.get(key)
            change = (
                format_measurement(metric.absolute_delta, metric.unit, change=True)
                if metric is not None
                else "Unavailable"
            )
            cells.append(f"<td>{escape(change)}</td>")
        rows.append(f'<tr><th scope="row">{escape(label)}</th>{"".join(cells)}</tr>')
    extra = '<th scope="col">Change</th>' if show_change else ""
    named = f"<small>{escape(variation_label)}</small>" if variation_label else ""
    return (
        '<table class="tt-pair" aria-label="Comparison of available metrics">'
        '<thead><tr><th scope="col">Metric</th>'
        '<th scope="col"><span class="tt-key tt-key-baseline">Baseline</span></th>'
        f'<th scope="col"><span class="tt-key">Variation</span>{named}</th>{extra}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _identity_cell(value: object) -> str:
    """Show a recorded identity value as-is. An absent value stays visibly absent."""

    if value is None or (isinstance(value, str) and not value.strip()):
        return "Not recorded"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def _source_label(context: Mapping[str, object]) -> str:
    synthetic = context.get("synthetic")
    if synthetic is True:
        return "Synthetic"
    if synthetic is False:
        return "Imported"
    return "Not recorded"


def identity_table(pair: ExamplePair) -> str:
    """Escape every value. Identifiers and fingerprints are shown in full and wrap."""

    base, var = pair.comparison.baseline_context, pair.comparison.variation_context
    rows: list[tuple[str, str, str, bool]] = [
        (label, _identity_cell(base.get(key)), _identity_cell(var.get(key)), code)
        for label, key, code in (
            ("Run", "run_id", True),
            ("Seed", "seed_id", True),
            ("Random seed", "random_seed", False),
            ("Policy", "algorithm", True),
            ("Checkpoint", "checkpoint", True),
            ("Experiment", "experiment_id", True),
            ("Input fingerprint", "input_fingerprint", True),
        )
    ]
    rows.insert(5, ("Source", _source_label(base), _source_label(var), False))
    rows.append(
        (
            "Bundle fingerprint",
            _identity_cell(pair.baseline.validation.fingerprint),
            _identity_cell(pair.variation.validation.fingerprint),
            True,
        )
    )
    rows.append(
        ("Bundle folder", str(pair.baseline.source_path), str(pair.variation.source_path), True)
    )
    body = []
    for label, *values, code in rows:
        cells = "".join(
            f"<td><code>{escape(value)}</code></td>"
            if code and value != "Not recorded"
            else f"<td>{escape(value)}</td>"
            for value in values
        )
        body.append(f'<tr><th scope="row">{escape(label)}</th>{cells}</tr>')
    return (
        '<table class="tt-runs" aria-label="Run identity for the baseline and variation">'
        '<thead><tr><th scope="col"><span class="tt-sr">Field</span></th>'
        '<th scope="col"><span class="tt-key tt-key-baseline">Baseline</span></th>'
        '<th scope="col"><span class="tt-key">Variation</span></th></tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table>"
    )


def _theme() -> str:
    try:
        kind = st.context.theme.type
    except AttributeError:
        return "light"
    return "dark" if kind == "dark" else "light"


def _sample_summary(name: str, points: list[tuple[float, float | None]]) -> str:
    missing = sum(1 for _, value in points if value is None)
    text = f"{name}: {len(points)} sample" + ("" if len(points) == 1 else "s")
    if missing:
        text += f", {missing} without a value (gap)"
    return text


def _render_chart(pair: ExamplePair, signal: str, label: str) -> None:
    colours = _LINES[_theme()]
    runs: tuple[tuple[str, BundleAnalysis, str, str, str], ...] = (
        ("Baseline", pair.baseline, colours["baseline"], "dash", "square"),
        (label, pair.variation, colours["variation"], "solid", "circle"),
    )
    hover = _HOVER.get(signal, "%{y:.2f}")
    chart = go.Figure()
    summaries: list[str] = []
    for name, run, colour, dash, symbol in runs:
        points = trace_samples(run.validation.canonical, signal)
        if not any(value is not None for _, value in points):
            st.info(f"{signal} is unavailable for {name}. This view needs both runs.")
            return
        summaries.append(_sample_summary(name, points))
        chart.add_trace(
            go.Scatter(
                name=name,
                mode="lines+markers",
                x=[t for t, _ in points],
                y=[value for _, value in points],
                line={"color": colour, "width": 2, "dash": dash},
                marker={"size": 5, "symbol": symbol, "color": colour},
                connectgaps=False,
                hovertemplate=f"{hover}<extra>%{{fullData.name}}</extra>",
            )
        )
    chart.update_layout(
        height=272,
        hovermode="x unified",
        font={"family": "system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif"},
        margin={"t": 30, "r": 8, "b": 8, "l": 8},
        legend={
            "orientation": "h",
            "y": 1.02,
            "yanchor": "bottom",
            "x": 0,
            "font": {"size": 12},
        },
        xaxis={
            "title": {"text": "Elapsed time (s)", "font": {"size": 12}},
            "showgrid": False,
            "fixedrange": True,
            "ticks": "outside",
        },
        yaxis={
            "title": {"text": SIGNALS[signal], "font": {"size": 12}},
            "fixedrange": True,
            "rangemode": "tozero",
        },
    )
    st.plotly_chart(chart, width="stretch", config={"displayModeBar": False}, key="tt_signal")
    st.caption(" · ".join(summaries) + ". Raw samples from one source; no smoothing.")


def _render_identity(pair: ExamplePair) -> None:
    with st.expander("Run identity, changed inputs and sources", icon=":material/fingerprint:"):
        st.html(identity_table(pair))
        changes = changed_input_rows(pair.comparison.changed_seed_parameters)
        if changes:
            st.markdown(f"**Changed inputs** · {len(changes)}")
            st.dataframe(
                changes,
                hide_index=True,
                width="stretch",
                column_config={
                    "path": st.column_config.TextColumn("Input"),
                    "baseline": st.column_config.TextColumn("Baseline"),
                    "variation": st.column_config.TextColumn("Variation"),
                },
            )
            st.caption(
                "Several inputs differ, so this pair cannot attribute a change to one input. "
                "Not set means the seed does not define the input."
            )
        else:
            st.caption("The seeds record no changed inputs.")
        unavailable = len(pair.comparison.unavailable_comparisons)
        if unavailable:
            st.caption(
                f"{unavailable} metric comparison(s) are unavailable for this pair and are "
                "listed in Open comparison. Missing values are not shown as zero."
            )


def _context_line(pair: ExamplePair) -> str:
    seed = pair.variation.validation.seed
    description = seed.description if seed is not None else None
    parts = [
        "<strong>Synthetic examples</strong>",
        "generated locally from deterministic seeds",
        "not Manchester observation or a traffic forecast",
    ]
    text = '<span class="tt-sep" aria-hidden="true">·</span>'.join(parts)
    if description:
        text += f"<br>{escape(description)}"
    return f'<p class="tt-context">{text}</p>'


def render_scenario_preview(workspace: Path) -> None:
    """Let a new user explore the sample pair before changing any workspace inputs."""

    with st.container(key="tt_preview", border=True):
        left, right = st.columns([1.6, 1], vertical_alignment="bottom")
        left.subheader("Baseline and variation", anchor=False)
        name = right.selectbox(
            "Variation",
            list(EXAMPLE_TITLES),
            format_func=EXAMPLE_TITLES.__getitem__,
            key="tt_example",
            help="Previewing an example does not change the active comparison.",
        )
        pair = example_pair(workspace, name)
        if isinstance(pair, ServiceError):
            st.warning(pair.message)
            return
        st.html(_context_line(pair))
        if pair.comparison.warnings:
            st.warning("\n".join(pair.comparison.warnings))
        table, plot = st.columns([1, 1.15], gap="large")
        with table:
            st.html(
                comparison_table(
                    pair.comparison,
                    show_change=True,
                    baseline=pair.baseline.metrics,
                    variation=pair.variation.metrics,
                    variation_label=EXAMPLE_TITLES[name],
                )
            )
            st.caption(
                "Change is variation minus baseline; rates in percentage points (pp). "
                "P95 is the 95th percentile. Differences alone do not establish cause."
            )
        with plot:
            signal = st.segmented_control(
                "Trace",
                list(SIGNALS),
                default="RSU load",
                key="tt_trace",
                width="stretch",
            )
            if signal is not None:
                _render_chart(pair, signal, EXAMPLE_TITLES[name])
            else:
                st.caption("Choose a trace to show samples for both runs.")
        with st.container(horizontal=True, gap="small"):
            for page, label, icon, kind in _ACTIONS:
                st.button(
                    label,
                    key=f"tt_preview_{page.name}",
                    icon=f":material/{icon}:",
                    type=kind,
                    on_click=open_run_pair,
                    args=(pair.baseline.source_path, pair.variation.source_path, page),
                )
        _render_identity(pair)
        render_queue_lab(TaskTimeline(pair.variation.validation), None, home=True)
