"""The latency investigation renders inside a host panel and returns one canonical task."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config


def _script(baseline: str, variation: str) -> None:
    import streamlit as st

    from traffictwin.ui.components.latency_investigation import render_latency_investigation
    from traffictwin.ui.services import validate_bundle_for_ui

    with st.container(border=True):  # The host owns the already open panel.
        picked = render_latency_investigation(
            validate_bundle_for_ui(baseline), validate_bundle_for_ui(variation), key="lat"
        )
    st.session_state["picked"] = (
        None if picked is None else (picked[0], picked[1].task_id, picked[1].source_row)
    )


def _app(tmp_path: Path, baseline_name: str = "baseline") -> AppTest:
    root = tmp_path / "bundles"
    stressed = write_synthetic_bundle(preset_config("stressed_demand"), root / "stressed_demand")
    baseline = write_synthetic_bundle(preset_config(baseline_name), root / baseline_name)
    return AppTest.from_function(
        _script, args=(str(baseline), str(stressed)), default_timeout=25
    ).run()


def test_explains_percentile_and_returns_a_contributor(tmp_path: Path) -> None:
    app = _app(tmp_path)
    assert not app.exception
    assert app.radio(key="lat_run").value == "variation"
    assert app.radio(key="lat_pct").value == "P95"
    metrics = {m.label: m.value for m in app.metric}
    assert metrics == {"Variation P95": "458.797 ms", "Baseline P95": "308.135 ms"}
    captions = " ".join(c.value for c in app.caption)
    assert "Recorded from 12 timed tasks" in captions and "Recorded from 31 timed tasks" in captions
    assert "12 of 54 tasks have a recorded latency" in captions and "42 incomplete" in captions
    assert any("Position = 1 + (12 − 1) × 0.95 = **11.45**" in m.value for m in app.markdown)
    assert any("0.55 ×" in m.value and "0.45 ×" in m.value for m in app.markdown)
    assert len(app.dataframe) == 2 and not app.button  # No navigation or replay buttons.

    pick = app.selectbox(key="lat_task_variation")
    assert pick.value is None and pick.options[0].startswith("Contributor · position 11")
    pick.select_index(1).run()
    assert not app.exception
    side, task_id, source_row = app.session_state["picked"]
    assert side == "variation" and isinstance(source_row, int) and task_id != str(source_row)

    # Changing percentile or run drops the stale selection.
    app.radio(key="lat_pct").set_value("P99").run()
    assert not app.exception and app.session_state["picked"] is None
    assert {m.label for m in app.metric} == {"Variation P99", "Baseline P99"}
    app.radio(key="lat_run").set_value("baseline").run()
    assert not app.exception
    assert any("(31 − 1) × 0.99 = **30.7**" in m.value for m in app.markdown)
    assert app.selectbox(key="lat_task_baseline").value is None
    assert app.session_state["picked"] is None


def test_same_run_offers_no_run_choice(tmp_path: Path) -> None:
    root = tmp_path / "bundles"
    stressed = str(write_synthetic_bundle(preset_config("stressed_demand"), root / "s"))
    app = AppTest.from_function(_script, args=(stressed, stressed), default_timeout=25).run()
    assert not app.exception
    assert [r.key for r in app.radio] == ["lat_pct"]
    assert [m.label for m in app.metric] == ["Variation P95"]


def test_rejected_runs_show_a_message(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    app = AppTest.from_function(_script, args=(missing, missing), default_timeout=25).run()
    assert not app.exception
    assert any("Neither run was accepted" in i.value for i in app.info)
    assert app.session_state["picked"] is None
