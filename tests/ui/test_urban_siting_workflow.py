"""Benchmarks > Trace study > Site plans, end to end on the real siting modules.

Tiny synthetic built-in example only (software QA, no research data). No mocks, no
network, no browser.
"""

from __future__ import annotations

import json
import re
from typing import Any

from streamlit.testing.v1 import AppTest

from traffictwin.urban.siting_package import verify_siting

TIMEOUT = 120
CLEARED = "earlier result was cleared"
SAVED = ("siting_saved_", "siting_disclosure")


def _page() -> None:
    from traffictwin.ui.pages.benchmarks import render

    render()


def _ok(app: AppTest) -> AppTest:
    assert not app.exception, app.exception
    assert not app.error, [item.value for item in app.error]
    return app


def _click(app: AppTest, name: str) -> AppTest:
    button = app.button(key=f"siting_{name}")
    assert not button.disabled, f"{name} is disabled"  # AppTest would click it anyway
    return _ok(button.click().run())


def _metrics(app: AppTest) -> dict[str, str]:
    return {item.label: item.value for item in app.metric}


def _texts(app: AppTest) -> str:
    kinds = ("markdown", "caption", "info", "warning", "text", "success")
    return "\n".join(str(getattr(item, "value", "")) for kind in kinds for item in app.get(kind))


def _rows(app: AppTest, column: str) -> list[dict[str, Any]]:
    (frame,) = [item.value for item in app.dataframe if column in item.value.columns]
    rows: list[dict[str, Any]] = frame.to_dict("records")
    return rows


def _saved(app: AppTest) -> set[str]:
    return {str(key) for key in app.session_state.filtered_state if str(key).startswith(SAVED)}


def _site_plans() -> AppTest:
    app = _ok(AppTest.from_function(_page, default_timeout=TIMEOUT).run())
    _ok(app.segmented_control(key="bench_view").set_value("Trace study").run())
    return _ok(app.radio(key="trace_study_source").set_value("Site plans").run())


def _reported(app: AppTest) -> AppTest:
    """Prepare windows, confirm the review, freeze and run the built-in example."""

    assert app.radio(key="siting_mode").value == "Built-in synthetic example"
    _click(app, "prepare")
    assert app.button(key="siting_freeze").disabled  # Reviewing the windows comes first.
    _ok(app.checkbox[0].check().run())
    return _click(_click(app, "freeze"), "run")


def test_example_runs_from_windows_to_a_verified_package() -> None:
    app = _site_plans()
    assert all(app.button(key=f"siting_{name}").disabled for name in ("freeze", "run"))
    _reported(app)
    shape = _metrics(app)
    audit = (shape["Rows in windows"], shape["Rows outside windows"], shape["Windows"])
    assert audit == ("900", "0", "10")
    windows = _rows(app, "Truncated spans")
    assert len(windows) == 10 and {row["Flags"] for row in windows} == {"none"}
    assert len({row["Block"] for row in windows}) == 5
    assert (shape["Plans"], shape["Traces"], shape["Runs"]) == ("3", "10", "60")
    assert (shape["Evidence"], shape["Reference plan"]) == ("SIMULATED_EXPLORATORY", "baseline")
    assert shape["Mobility source class"] == "synthetic"
    assert "80 zone-time cell(s) per plan" in _texts(app)
    assert all(row["Truncated spans"] == 0 for row in windows)
    shown = _texts(app) + "".join(frame.value.to_csv() for frame in app.dataframe)
    assert "shuttle-" not in shown and "5900032" not in shown  # No ids or raw positions.

    # Every filter changes the estimate and the map follows the chosen plan.
    upgrade = shape["Overall difference"]
    assert upgrade.endswith(" pp") and "p (unadjusted)" not in shape
    _ok(app.selectbox(key="siting_result_plan").set_value("extension").run())
    extension = _metrics(app)["Overall difference"]
    assert extension != upgrade
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert len(charts) == 3
    assert "Plan extension minus plan baseline" in json.dumps(charts[0]["layout"]["title"])
    _ok(app.radio(key="siting_result_stratum").set_value("weekday/AM").run())
    period = _metrics(app)
    assert period["Overall difference"] != extension and "p (unadjusted)" in period

    _click(app, "check_disclosure")
    screen = _rows(app, "Plan order")
    assert {row["Plan order"] for row in screen} == {1, 2, 3}
    assert {row["Plan"] for row in screen} == {"baseline", "upgrade", "extension"}
    assert {"Site load", "Service", "Support"} <= {row["Table"] for row in screen}
    assert all(row["Below threshold"] <= row["Rows"] for row in screen)

    _click(app, "package")
    match = re.search(r"Report digest ([0-9a-f]{64})", _texts(app))
    assert match is not None
    raw = app.session_state["siting_saved_package"][1]
    checked = verify_siting(raw)
    assert checked["valid"] and checked["report_sha256"] == match.group(1)
    assert (checked["plans"], checked["runs"]) == (3, 60)
    upload = app.file_uploader(key="siting_verify_file")
    _ok(upload.set_value([("p.zip", raw, "application/zip")]).run())
    _click(app, "verify")
    assert [item.value for item in app.success] == ["Package verified."]

    # Withdrawing the window review clears the plans, report, package and disclosure screen.
    _ok(app.checkbox[0].uncheck().run())
    assert CLEARED in _texts(app) and "Evidence" not in _metrics(app)
    assert _saved(app) == {"siting_saved_windows", "siting_saved_verified"}
    assert app.button(key="siting_freeze").disabled


def test_switching_input_or_study_type_clears_every_site_plan_result() -> None:
    app = _reported(_site_plans())
    _click(app, "check_disclosure")
    assert {"siting_saved_report", "siting_disclosure"} <= _saved(app)

    _ok(app.radio(key="siting_mode").set_value("My data").run())
    assert not _saved(app) and "Evidence" not in _metrics(app)
    assert app.button(key="siting_run").disabled and not app.get("plotly_chart")
    _ok(app.radio(key="siting_mode").set_value("Built-in synthetic example").run())
    assert app.button(key="siting_freeze").disabled and not app.checkbox

    _ok(app.toggle(key="siting_pairwise").set_value(True).run())
    _reported(app)
    assert "extension minus upgrade" in _texts(app)
    _ok(app.selectbox(key="siting_result_plan").set_value("extension").run())
    assert app.selectbox(key="siting_result_reference").options == ["baseline", "upgrade"]
    _ok(app.selectbox(key="siting_result_reference").set_value("upgrade").run())
    assert _metrics(app)["Overall difference"].replace("−", "-").startswith("-36.4")
    chart = json.loads(app.get("plotly_chart")[0].proto.spec)
    assert "Plan extension minus plan upgrade" in json.dumps(chart["layout"]["title"])
    _ok(app.selectbox(key="siting_result_plan").set_value("upgrade").run())
    assert app.selectbox(key="siting_result_reference").value == "baseline"
    _ok(app.radio(key="trace_study_source").set_value("Local data").run())
    assert not _saved(app) and app.radio(key="urban_mode")
    _ok(app.radio(key="trace_study_source").set_value("Site plans").run())
    assert not _saved(app) and not app.checkbox and not app.get("plotly_chart")
    assert {"Evidence", "Runs", "Windows"}.isdisjoint(_metrics(app))
    assert app.button(key="siting_run").disabled
