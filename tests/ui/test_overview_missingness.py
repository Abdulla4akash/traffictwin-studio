"""Regression coverage for class rates and decoded source rows."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
import streamlit as st

from traffictwin.provenance.models import ProvenanceStatus, SourceRow, SourceRowPreview
from traffictwin.ui.components.source_preview import render_source_row_preview
from traffictwin.ui.pages import run_overview
from traffictwin.ui.services import validate_bundle_for_ui


def test_overview_preserves_zero_and_names_missing_rates() -> None:
    analysis = validate_bundle_for_ui("tests/fixtures/bundles/baseline_valid")
    assert analysis.metrics is not None
    metrics = analysis.metrics.by_key()
    metrics["task.completion.rate_by_class"].value = {
        "a": None,
        "b": 0,
        "c": 0.125,
        "d": 0.000001,
        "e": 0.999999,
    }
    metrics["task.decision_share.local"].value = 0.0
    analysis.metrics.results.remove(metrics["task.decision_share.v2i"])
    with (
        patch.object(run_overview, "load_selected_analysis", return_value=analysis),
        patch.object(st, "plotly_chart") as plot,
        patch.object(st, "caption") as caption,
    ):
        run_overview.render()
    classes, shares = [call.args[0].data[0] for call in plot.call_args_list[:2]]
    assert list(classes.x) == ["b", "c", "d", "e"]
    assert list(classes.y) == [0, 0.125, 0.000001, 0.999999]
    assert list(classes.text) == ["0.00%", "12.50%", "<0.01%", ">99.99%"]
    caption.assert_any_call("Completion rate unavailable for a.")
    assert "v2i" not in shares.x
    assert dict(zip(shares.x, shares.y, strict=True))["local"] == 0


@pytest.mark.parametrize("values", [{}, {"a": None}, {"a": False, "b": "0", "c": float("nan")}])
def test_no_rates_produce_an_explicit_empty_state(values: dict[str, object]) -> None:
    with patch.object(st, "plotly_chart") as plot, patch.object(st, "info") as info:
        run_overview._render_rates(values, title="Rates", y_title="Rate", unavailable="Unavailable")
    plot.assert_not_called()
    info.assert_called_once_with("Unavailable")


def test_source_columns_keep_raw_precision_units_and_both_row_numbers() -> None:
    raw = {
        "row_number": "0003",
        "Source row": "original",
        "_row_number": "external",
        "Clock": "0.00001230",
        "latency_ms": "unknown",
        "shared": "1",
        "speed": None,
    }
    preview = SourceRowPreview(
        file="source.csv",
        row_number=7,
        status=ProvenanceStatus.AVAILABLE,
        raw_values=raw,
        surrounding_rows=[
            SourceRow(row_number=7, values=raw),
            SourceRow(row_number=8, values={"extra": "0005"}),
        ],
        conversions={
            "column_map": {"arrival": "Clock", "x": "shared", "y": "shared"},
            "units": {"arrival": "ms", "x": "km", "y": "m", "speed": "m/s"},
        },
        validation_findings=[{"row": 7, "may_continue": False, "affected_capabilities": ["a"]}],
    )
    with (
        patch.object(st, "dataframe", wraps=st.dataframe) as table,
        patch.object(st, "code") as code,
    ):
        render_source_row_preview(preview)
    requested, surrounding, findings = table.call_args_list
    assert requested.args[0] == [raw]
    for call in (requested, surrounding):
        columns = call.kwargs["column_config"]
        assert columns["Clock"]["label"] == "Clock (ms)"
        assert "arrival" in columns["Clock"]["help"]
        assert columns["speed"]["label"] == "speed (m/s)"
        for field in ("latency_ms", "shared", "row_number", "_row_number"):
            assert columns[field]["label"] == field
            assert columns[field]["type_config"]["type"] == "text"
    assert surrounding.kwargs["column_config"]["extra"]["label"] == "extra"
    first, second = surrounding.args[0]
    (row_key,) = first.keys() - raw.keys()
    assert first == {row_key: 7, **raw}
    assert second[row_key] == 8
    assert surrounding.kwargs["column_config"][row_key]["label"] != "Source row"
    assert surrounding.kwargs["column_config"][row_key]["type_config"]["format"] == "%d"
    assert findings.kwargs["column_config"]["row"]["type_config"]["format"] == "%d"
    assert findings.args[0] == preview.validation_findings
    advanced = json.loads(code.call_args.args[0])
    assert advanced["raw_values"] == raw
    assert advanced["surrounding_rows"][0] == {"row_number": 7, "values": raw}
