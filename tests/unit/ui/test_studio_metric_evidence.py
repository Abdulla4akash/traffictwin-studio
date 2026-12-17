"""Presentation regressions for Studio's existing study and metric charts."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from tests.statistical_helpers import paired_study_config, study_collection, study_collections
from tests.unit.ui.test_page_presentation_tier2 import click_button, page_app
from traffictwin.experiments.statistical_study import evaluate_paired_statistical_study
from traffictwin.metrics.results import MetricStatus
from traffictwin.ui.labels import UiPage
from traffictwin.ui.pages import fairness, temporal_metrics


def test_checkout_tracks_installed_native_themes() -> None:
    config = Path(".streamlit/config.toml")
    installed = Path("src/traffictwin/ui/workbench") / config
    theme = tomllib.loads(config.read_text(encoding="utf-8"))["theme"]
    assert theme == tomllib.loads(installed.read_text(encoding="utf-8"))["theme"]
    assert theme["light"]["backgroundColor"] != theme["dark"]["backgroundColor"]


def test_missing_groups_are_unavailable_and_unknown_labels_stay_off_axis() -> None:
    metric = study_collection("baseline", 1, {"unknown": 0.9, "tier A": 0.0}).results[0]
    unavailable = metric.model_copy(update={"status": MetricStatus.UNAVAILABLE})
    assert fairness._group_count(None) == fairness._group_count(unavailable) == "Unavailable"
    assert fairness._group_rows(unavailable, value_label="rate") == []
    assert len(fairness._group_rows(metric, value_label="rate")) == 2
    with patch.object(fairness, "st") as ui:
        fairness._render_group_chart(metric, axis_label="Tier", value_label="Rate", title="Rates")
        assert ui.bar_chart.call_args.args[0] == [{"Tier": "tier A", "Rate": 0.0}]
        assert "unknown" in ui.caption.call_args_list[0].args[0]


def test_temporal_chart_preserves_gaps_and_measured_zero() -> None:
    rows: list[dict[str, object]] = [
        {"window_start_s": i, "value": value, "status": status, "unit": "ratio"}
        for i, (status, value) in enumerate(
            [("available", 0), ("partial", 1), ("excluded", None), ("available", 0.75)]
        )
    ]
    points = temporal_metrics._chart_rows(rows)
    assert [point["value"] for point in points] == [0, None, None, 0.75]
    assert rows[1]["value"] == 1


def test_temporal_units_and_denominators_follow_last_computation() -> None:
    app = page_app(UiPage.TEMPORAL_METRICS).run(timeout=30)
    app = click_button(app, "Compute Windowed Metrics")
    assert not app.exception
    figure = json.loads(app.get("plotly_chart")[0].proto.spec)
    assert figure["layout"]["yaxis"]["title"]["text"] == "Metric value (ratio)"
    frame = app.dataframe[0].value
    assert frame["denominator"].dropna().gt(0).all()
    assert frame["denominator"].notna().any()
    app = click_button(app, "Evaluate R6")
    assert any("R6 status:" in item.value for item in app.markdown)
    coverage = next(item for item in app.number_input if item.label == "Minimum window coverage")
    coverage.set_value(0.9).run(timeout=30)
    assert not app.exception and not any("R6 status:" in item.value for item in app.markdown)
    app.number_input[0].set_value(30.0).run(timeout=30)
    assert not app.exception and not app.get("plotly_chart")
    assert any("window settings changed" in message.value for message in app.info)


def test_sweep_is_not_shown_under_another_source() -> None:
    app = page_app(UiPage.THRESHOLD_SENSITIVITY).run(timeout=30)
    app = click_button(app, "Run Threshold Sweep")
    assert not app.exception and app.get("plotly_chart")
    report = app.session_state["threshold_sensitivity_report"]
    app.session_state["threshold_sensitivity_report"] = report.model_copy(
        update={"source_bundle_fingerprint": "different"}
    )
    app.run(timeout=30)
    assert not app.exception and not app.get("plotly_chart")
    assert any("sweep settings changed" in message.value for message in app.info)


def test_paired_chart_is_visible_in_results_with_units_and_pair_count() -> None:
    def render() -> None:
        import streamlit as st

        from traffictwin.ui.pages.statistical_study import _render_study

        _render_study(st.session_state["study"])

    app = AppTest.from_function(render)
    app.session_state["study"] = evaluate_paired_statistical_study(
        study_collections([0.0, -1.0, 1.0]), paired_study_config()
    )
    app.run(timeout=30)
    assert not app.exception
    chart = app.tabs[0].get("plotly_chart")[0]
    assert "fraction" in json.loads(chart.proto.spec)["layout"]["yaxis"]["title"]["text"]
    assert any("3 of 3 eligible pairs" in item.value for item in app.caption)


def test_energy_coverage_shows_eligibility_and_keeps_complete_identity_in_advanced(
    tmp_path: Path,
) -> None:
    from traffictwin.demo.workspace import initialise_workspace

    workspace = tmp_path / "demo"
    initialise_workspace(workspace)
    app = page_app(UiPage.ENERGY)
    app.session_state["selected_bundle_path"] = str(workspace / "bundles/baseline")
    app.run(timeout=30)
    assert not app.exception
    metric = app.session_state["latest_metric_collection"].by_key()["task.energy.per_completed_j"]
    fingerprint = metric.metadata["energy_contract_fingerprint"]
    captions = "\n".join(str(item.value) for item in app.caption)
    assert "Observed-task energy: 31/33" in captions
    assert "Completed-task energy:" in captions
    assert fingerprint[:12] in captions and fingerprint not in captions
    assert any(
        fingerprint in item.value
        for panel in app.expander
        if "full energy-contract" in panel.label
        for item in panel.code
    )
