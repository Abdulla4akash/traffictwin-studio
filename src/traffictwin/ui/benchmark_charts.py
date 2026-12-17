"""Plotly figures for the Benchmarks page. They read a finished benchmark only."""

from __future__ import annotations

from typing import Any

import plotly.graph_objects as go

from traffictwin.ui.benchmark_studio import (
    HIGHER_IS_BETTER,
    METRIC_LABELS,
    BenchmarkOutcome,
    comparison_rows,
)

_LAYOUT: dict[str, Any] = {
    "template": "plotly_white",
    "height": 360,
    "margin": {"l": 10, "r": 10, "t": 50, "b": 10},
    "legend": {"orientation": "h", "y": -0.2},
}


def _direction(metric: str) -> str:
    return "higher is better" if HIGHER_IS_BETTER[metric] else "lower is better"


def metric_by_policy_figure(outcome: BenchmarkOutcome, metric: str) -> go.Figure:
    """Mean of each policy set across seeds, with every seed shown as a point."""

    figure = go.Figure()
    names: list[str] = []
    means: list[float | None] = []
    for item in outcome.report["policy_sets"]:
        names.append(item["name"])
        means.append(item["mean"].get(metric))
    figure.add_bar(
        x=names,
        y=[value if value is not None else 0.0 for value in means],
        name="Mean over seeds",
        marker_color=["#1f4e79" if n == outcome.report["baseline"] else "#6c8ebf" for n in names],
        text=["n/a" if value is None else f"{value:.3g}" for value in means],
        textposition="outside",
        hovertemplate="%{x}<br>mean %{text}<extra></extra>",
    )
    for item in outcome.report["policy_sets"]:
        # Keep x, y and the seed labels the same length: a seed with no value
        # (for example no completed task for a latency metric) is left out of all three.
        points = [
            (seed, value)
            for seed, value in zip(
                outcome.report["seeds"],
                (run.get(metric) for run in item["per_seed"]),
                strict=True,
            )
            if value is not None
        ]
        figure.add_scatter(
            x=[item["name"]] * len(points),
            y=[value for _, value in points],
            mode="markers",
            marker={"color": "#c55a11", "size": 6, "opacity": 0.75},
            name="One seed",
            showlegend=item is outcome.report["policy_sets"][0],
            customdata=[seed for seed, _ in points],
            hovertemplate="%{x}<br>seed %{customdata}: %{y:.4g}<extra></extra>",
        )
    figure.update_layout(
        title=f"{METRIC_LABELS[metric]} by policy set ({_direction(metric)})",
        yaxis_title=METRIC_LABELS[metric],
        **_LAYOUT,
    )
    return figure


def paired_difference_figure(outcome: BenchmarkOutcome, metric: str) -> go.Figure:
    """Mean paired difference from the baseline with its bootstrap interval."""

    rows = comparison_rows(outcome, metric)
    level = round(outcome.config.confidence * 100)
    figure = go.Figure()
    shown = [row for row in rows if row["Mean difference"] is not None]
    figure.add_scatter(
        x=[row["Mean difference"] for row in shown],
        y=[row["Policy set"] for row in shown],
        mode="markers",
        marker={"size": 11, "color": "#1f4e79"},
        error_x={
            "type": "data",
            "symmetric": False,
            "array": [
                (row["Interval high"] - row["Mean difference"])
                if row["Interval high"] is not None
                else 0.0
                for row in shown
            ],
            "arrayminus": [
                (row["Mean difference"] - row["Interval low"])
                if row["Interval low"] is not None
                else 0.0
                for row in shown
            ],
        },
        customdata=[row["Reading"] for row in shown],
        hovertemplate="%{y}<br>difference %{x:.4g}<br>%{customdata}<extra></extra>",
        name=f"Mean difference with {level}% interval",
    )
    figure.add_vline(x=0, line_dash="dash", line_color="#7f7f7f")
    figure.update_layout(
        title=(
            f"{METRIC_LABELS[metric]}: policy set minus {outcome.report['baseline']} "
            f"({_direction(metric)})"
        ),
        xaxis_title="Mean paired difference",
        **{**_LAYOUT, "height": max(220, 90 + 60 * len(shown))},
    )
    return figure


def paired_seed_figure(outcome: BenchmarkOutcome, metric: str) -> go.Figure:
    """One line per policy set across the matched seeds, so pairing is visible."""

    figure = go.Figure()
    seeds = [str(seed) for seed in outcome.report["seeds"]]
    for item in outcome.report["policy_sets"]:
        figure.add_scatter(
            x=seeds,
            y=[run.get(metric) for run in item["per_seed"]],
            mode="lines+markers",
            name=item["name"],
            line={"width": 3 if item["name"] == outcome.report["baseline"] else 1.5},
        )
    figure.update_layout(
        title=f"{METRIC_LABELS[metric]} on each matched seed",
        xaxis_title="Seed (same vehicles and tasks for every policy set)",
        yaxis_title=METRIC_LABELS[metric],
        xaxis_type="category",
        **_LAYOUT,
    )
    return figure
