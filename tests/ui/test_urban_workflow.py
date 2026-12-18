"""Benchmarks > Trace study > Local data, end to end on the real urban API.

Two analyst flows on tiny synthetic toy inputs (software QA only, no research data):
the built-in example from import to results and back after navigating away, and two
same-name processed traces from different days, where every data change clears results.
No mocks, no network, no browser.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.urban import api

TIMEOUT = 120
AGE_100 = (100, "independent", False)
NO_INTERVAL = ("95% lower", "95% upper", "p-value", "Holm p-value")
POINT_ONLY = {"too_few_blocks", "zero_denominator"}
CLEARED = "earlier result was cleared"


@dataclass(frozen=True)
class TwoDays:
    """Processed toy traces of two days and settings with one context per day."""

    day_1: bytes
    day_2: bytes
    settings: bytes
    sites: bytes


def _settings(ages_ms: list[int]) -> bytes:
    settings = json.loads(api.example_files()["settings.json"])
    settings["contexts"].append(
        {"recorded_date": "2026-01-06", "day_type": "weekday", "period": "AM", "block_id": "day-2"}
    )
    settings["ages_ms"] = ages_ms
    return json.dumps(settings).encode()


@pytest.fixture(scope="module")
def two_days() -> TwoDays:
    files = api.example_files()
    day_1, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    # Day 2: two vehicles drive the same street westwards, a genuinely different trace.
    rows = ["vehicle_id,t_utc,x_m,y_m"] + [
        f"toy-{v},2026-01-06T08:00:{5 * i:02d}Z,{500_200 - 50 * i},{5_900_050 + 2 * v}"
        for i in range(5)
        for v in (0, 1)
    ]
    manifest = json.loads(files["manifest.json"])
    manifest["wall_clock_start_utc"] = "2026-01-06T08:00:00Z"
    day_2, _ = api.import_local(("\n".join(rows) + "\n").encode(), json.dumps(manifest).encode())
    return TwoDays(day_1, day_2, _settings([0, 100]), files["sites.csv"])


# -- AppTest helpers ---------------------------------------------------------------------


def _page() -> None:
    from traffictwin.ui.pages.benchmarks import render

    render()


def _ok(app: AppTest) -> AppTest:
    assert not app.exception, app.exception
    return app


def _local_data() -> AppTest:
    app = _ok(AppTest.from_function(_page, default_timeout=TIMEOUT).run())
    _ok(app.segmented_control(key="bench_view").set_value("Trace study").run())
    return _ok(app.radio(key="trace_study_source").set_value("Local data").run())


def _click(app: AppTest, name: str) -> AppTest:
    button = app.button(key=f"urban_{name}")
    assert not button.disabled, f"{name} is disabled"  # AppTest would click it anyway
    return _ok(button.click().run())


def _upload(app: AppTest, name: str, files: list[tuple[str, bytes, str]]) -> None:
    _ok(app.file_uploader(key=f"urban_{name}").set_value(files).run())


def _metrics(app: AppTest) -> dict[str, str]:
    return {item.label: item.value for item in app.metric}


def _texts(app: AppTest) -> str:
    kinds = ("markdown", "caption", "info", "warning", "error")
    return "\n".join(str(getattr(item, "value", "")) for kind in kinds for item in app.get(kind))


def _frame(app: AppTest, column: str, *, without: str = "") -> list[dict[str, Any]]:
    """Rows of the one table that has ``column`` and lacks ``without``."""

    (frame,) = [
        item.value
        for item in app.dataframe
        if column in item.value.columns and without not in item.value.columns
    ]
    rows: list[dict[str, Any]] = frame.to_dict("records")
    return rows


def _column(rows: list[dict[str, Any]], name: str) -> list[Any]:
    return [row[name] for row in rows]


def _overall(app: AppTest) -> list[float]:
    """Rule-minus-baseline differences of the overall effect table, weighted row first."""

    return _column(_frame(app, "Stratum", without="Zone"), "Difference in on-time fraction")


def _missing(value: object) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def _digest(app: AppTest) -> str:
    match = re.search(r"Report digest ([0-9a-f]{64})", _texts(app))
    assert match is not None
    return match.group(1)


def _map_zones(app: AppTest) -> set[str]:
    (chart,) = app.get("plotly_chart")
    spec: dict[str, Any] = json.loads(chart.proto.spec)
    return {str(trace.get("name")) for trace in spec["data"]} & {"Zone r00c00", "Zone r00c01"}


def _assert_point_estimates_only(app: AppTest, blocks: int) -> None:
    for rows in (_frame(app, "Stratum", without="Zone"), _frame(app, "Zone")):
        assert set(_column(rows, "Independent blocks")) == {blocks}
        assert set(_column(rows, "Status")) <= POINT_ONLY
        assert all(_missing(row[name]) for row in rows for name in NO_INTERVAL)
    assert f"Only {blocks} independent block(s)" in _texts(app)


def _assert_paired_counts(app: AppTest) -> None:
    """Both rules see the same offered tasks in every zone; both grid zones get tasks."""

    offered: dict[str, dict[str, int]] = {}
    for row in _frame(app, "zone_id"):
        offered.setdefault(row["zone_id"], {})[row["policy"]] = row["offered"]
    assert all(counts["ingress"] == counts["least-loaded"] for counts in offered.values())
    assert min(offered["r00c00"]["ingress"], offered["r00c01"]["ingress"]) > 0


def _assert_results(app: AppTest) -> None:
    metrics = _metrics(app)
    assert metrics["Evidence"] == "SIMULATED_EXPLORATORY"
    assert metrics["Mobility source class"] == "synthetic"
    assert _map_zones(app) == {"Zone r00c00", "Zone r00c01"}
    assert "2 mapped zones" in _texts(app)


# -- flows -------------------------------------------------------------------------------


def test_built_in_example_runs_end_to_end_and_survives_navigation() -> None:
    app = _local_data()
    assert app.radio(key="urban_mode").value == "Built-in synthetic example"
    assert all(app.button(key=f"urban_{name}").disabled for name in ("fit", "freeze", "run"))

    _click(app, "import")
    qa = _metrics(app)
    assert (qa["Input samples"], qa["Kept samples"], qa["Dropped samples"]) == ("10", "10", "0")

    _click(app, "fit")
    assert set(_column(_frame(app, "Detector"), "Detector")) == {"east", "west"}

    _click(app, "freeze")
    shape = _metrics(app)
    # 1 trace x 2 seeds x 2 ages x 2 rules; 2 vehicles x 1.25 tasks/s x 20 s per run.
    assert (shape["Runs"], shape["Expected tasks"], shape["Traces"]) == ("8", "400", "1")
    assert shape["Independent blocks"] == "1"
    assert "Evidence" not in shape

    _click(app, "run")
    _assert_results(app)
    _assert_point_estimates_only(app, blocks=1)
    _assert_paired_counts(app)
    shown = _texts(app) + "".join(frame.value.to_csv() for frame in app.dataframe)
    assert "example-0" not in shown and "5900050" not in shown

    condition = app.selectbox(key="urban_condition")
    assert condition.options == [
        "load age 0 ms, independent uplinks, no outage",
        "load age 100 ms, independent uplinks, no outage",
    ]
    age_0 = _overall(app)
    _ok(condition.set_value(AGE_100).run())
    age_100 = _overall(app)
    assert age_100 != age_0
    assert len(app.get("plotly_chart")) == 1
    digest = _digest(app)

    _ok(app.segmented_control(key="bench_view").set_value("Single trace").run())
    assert not any(item.key == "urban_mode" for item in app.radio)
    _ok(app.segmented_control(key="bench_view").set_value("Trace study").run())
    _ok(app.radio(key="trace_study_source").set_value("Local data").run())

    # The stored report is back without another click and is bound to the same inputs.
    _assert_results(app)
    assert _digest(app) == digest and CLEARED not in _texts(app)
    _ok(app.selectbox(key="urban_condition").set_value(AGE_100).run())
    assert _overall(app) == age_100


def test_same_name_traces_of_two_days_run_and_every_data_change_clears(
    two_days: TwoDays,
) -> None:
    app = _local_data()
    _ok(app.radio(key="urban_mode").set_value("My local files").run())
    _ok(app.radio(key="urban_trace_source").set_value("Use processed trace.json files").run())
    _upload(
        app,
        "processed",
        [
            ("trace.json", two_days.day_1, "application/json"),
            ("trace.json", two_days.day_2, "application/json"),
        ],
    )
    _upload(app, "settings", [("settings.json", two_days.settings, "application/json")])
    _upload(app, "sites", [("sites.csv", two_days.sites, "text/csv")])
    order = app.multiselect[0]
    assert order.value == ["1. trace.json", "2. trace.json"]
    assert len(set(_column(_frame(app, "SHA-256 prefix"), "SHA-256 prefix"))) == 2

    _click(_click(app, "freeze"), "run")
    shape = _metrics(app)
    assert (shape["Runs"], shape["Traces"], shape["Independent blocks"]) == ("16", "2", "2")
    _assert_results(app)
    _assert_point_estimates_only(app, blocks=2)
    _assert_paired_counts(app)
    assert len(_frame(app, "Kept samples")) == 2
    days = {value[:10] for value in _column(_frame(app, "bin_start_local"), "bin_start_local")}
    assert days == {"2026-01-05", "2026-01-06"}

    # Editing settings clears the finished report; the edited study runs one age only.
    edited = _settings([0])
    _upload(app, "settings", [("settings.json", edited, "application/json")])
    assert CLEARED in _texts(app) and "Evidence" not in _metrics(app)
    assert app.button(key="urban_run").disabled
    _click(_click(app, "freeze"), "run")
    assert _metrics(app)["Runs"] == "8"
    assert app.selectbox(key="urban_condition").options == [
        "load age 0 ms, independent uplinks, no outage"
    ]

    # Swapping the traces clears everything, and the swapped order no longer fits the days.
    _ok(app.multiselect[0].set_value(["2. trace.json", "1. trace.json"]).run())
    assert CLEARED in _texts(app) and not app.get("plotly_chart")
    assert {"Runs", "Evidence"}.isdisjoint(_metrics(app))
    _click(app, "freeze")
    assert "Recorded date disagrees" in _texts(app)
    assert app.button(key="urban_run").disabled


def test_package_is_bound_to_the_selected_options_and_can_be_checked_offline() -> None:
    app = _local_data()
    for action in ("import", "freeze", "run", "package"):
        _click(app, action)
    digest = _digest(app)
    key = "urban_result_package_bytes"
    regular = api.verify_package(app.session_state[key][1])
    assert regular["report_sha256"] == digest
    assert not regular["parquet"] and not regular["ro_crate"]
    _ok(app.toggle(key="urban_parquet").set_value(True).run())
    assert key not in app.session_state
    _ok(app.text_input(key="urban_publication_date").set_value("2026-03-20").run())
    _click(app, "package")
    assert app.error and key not in app.session_state
    _ok(app.text_input(key="urban_license").set_value("CC-BY-4.0").run())
    _click(app, "package")
    raw = app.session_state[key][1]
    result = api.verify_package(raw)
    assert result["report_sha256"] == digest and result["parquet"] and result["ro_crate"]
    _upload(app, "verify_file", [("study.zip", raw, "application/zip")])
    _click(app, "verify")
    assert any("Package verified" in item.value for item in app.success)
    _click(app, "audit")
    assert any("Recalculation matched" in item.value for item in app.success)
    assert app.session_state["urban_result_audit"][1]["report_sha256"] == digest
    _click(app, "check_disclosure")
    assert app.session_state["urban_disclosure"][1]["reviews"][0]["report_sha256"] == digest
    _ok(app.number_input(key="urban_review_threshold").set_value(9).run())
    assert "urban_disclosure" not in app.session_state
    _upload(app, "verify_file", [("study.zip", raw[:-5], "application/zip")])
    assert "urban_result_audit" not in app.session_state
    assert not any("Package verified" in item.value for item in app.success)
    _click(app, "verify")
    assert app.error and not any("Package verified" in item.value for item in app.success)
