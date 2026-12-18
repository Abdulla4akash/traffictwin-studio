"""Urban trace study panel: AppTest flows against a monkeypatched urban API."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.ui import urban_panel as panel
from traffictwin.urban import api

TIMEOUT = 60
VEHICLE_MARK = "VEH-VEHICLE_MARK-7"
EXAMPLES = {
    "mobility.csv": f"vehicle_id,t_s,x_m,y_m\n{VEHICLE_MARK},0,1,2\n".encode(),
    "manifest.json": b'{"source_class": "synthetic"}',
    "settings.json": b'{"format": "traffictwin.urban.settings.v1"}',
    "sites.csv": b"rsu_id,x_m,y_m\nrsu-01,0,0\n",
    "classes.csv": b"name,weight\nT1,1\n",
    "observations.csv": b"detector_id,x_m\nd1,0\n",
}
QA = {
    "input_samples": 21,
    "kept_samples": 20,
    "dropped_samples": 1,
    "speed_flags": 0,
    "gaps": 0,
    "output_samples": 20,
}
EFFECT = {
    "scope": "overall",
    "zone_id": "",
    "stratum": "",
    "policy": "least-loaded",
    "age_ms": 0,
    "variant": "independent",
    "outage": False,
    "mean": 0.125,
    "n_units": 1,
    "status": "too_few_blocks",
    "lower": None,
    "upper": None,
    "p_value": None,
    "holm_p_value": None,
}


def _cell(policy: str, zone: str, local: str, offered: int, on_time: int) -> dict[str, Any]:
    return {
        "policy": policy,
        "age_ms": 0,
        "variant": "independent",
        "outage": False,
        "zone_id": zone,
        "bin_start_local": local,
        "offered": offered,
        "on_time": on_time,
    }


def _protocol(*, runs: int = 4, tasks: int = 80, blocks: Sequence[str] = ("b1",)) -> dict[str, Any]:
    contexts = [
        {
            "recorded_date": f"2026-01-0{i + 1}",
            "day_type": "weekday",
            "period": "am",
            "block_id": block,
        }
        for i, block in enumerate(blocks)
    ]
    return {
        "format": "traffictwin.urban.protocol.v1",
        "design": {"settings": {"contexts": contexts}},
        "traces": [{"trace": i + 1} for i in range(len(blocks))],
        "sites_geojson": {"features": [{}, {}]},
        "run_count": runs,
        "expected_tasks": tasks,
        "protocol_sha256": "a" * 64,
    }


REPORT: dict[str, Any] = {
    "format": "traffictwin.urban.report.v1",
    "evidence": "SIMULATED_EXPLORATORY",
    "mobility_source_class": "synthetic",
    "baseline": "ingress",
    "limitations": "Exploratory placement simulation on fixed mobility.",
    "qa": [QA],
    "effects": [
        EFFECT,
        {**EFFECT, "stratum": "weekday/am"},
        {**EFFECT, "scope": "zone", "zone_id": "z1", "mean": None, "status": "zero_denominator"},
    ],
    "method": {
        "n_blocks": 1,
        "n_traces": 1,
        "confidence": 0.95,
        "interval_method": "paired percentile bootstrap across independent blocks",
        "statuses": {"too_few_blocks": "point estimate only", "zero_denominator": "no estimate"},
    },
    "cells": [
        _cell("ingress", "z1", "2026-01-01T08:00:00+00:00", 4, 2),
        _cell("ingress", "z1", "2026-01-01T08:00:10+00:00", 0, 0),
        _cell("least-loaded", "z1", "2026-01-01T08:00:00+00:00", 4, 3),
        _cell("least-loaded", "z1", "2026-01-01T08:00:10+00:00", 0, 0),
    ],
    "report_sha256": "b" * 64,
}


class FakeApi:
    """Records calls; behaviour can be switched per test."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.protocol = _protocol()
        self.refuse: set[str] = set()

    def _check(self, name: str) -> None:
        if name in self.refuse:
            raise ValueError("Bad *row* [see](http://x) in input")

    def example_files(self) -> dict[str, bytes]:
        return dict(EXAMPLES)

    def import_local(
        self, raw: bytes, manifest: bytes, *, parquet: bool = False
    ) -> tuple[bytes, dict[str, Any]]:
        self.calls.append(("import_local", (raw, manifest, parquet)))
        self._check("import_local")
        return b'{"trace": "' + VEHICLE_MARK.encode() + b'"}', dict(QA)

    def check_mobility(
        self, trace: bytes, observations: bytes, *, duration_s: int, gate_width_m: float
    ) -> dict[str, Any]:
        self.calls.append(("check_mobility", (trace, observations, duration_s, gate_width_m)))
        self._check("check_mobility")
        return {
            "evidence": "DESCRIPTIVE_FIT",
            "source_class": "synthetic",
            "coverage": {"detectors": 1, "bins": 2},
            "detectors": [{"detector_id": "d1", "split": "check", "mean_geh": 0.5}],
            "warnings": ["MISSING_BINS: 1 of 2 detector bins have no observation row"],
        }

    def freeze_urban(
        self,
        settings: bytes,
        traces: Sequence[bytes],
        sites: bytes,
        *,
        classes: bytes | None = None,
        zones: bytes | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("freeze_urban", (settings, tuple(traces), sites, classes, zones)))
        self._check("freeze_urban")
        return self.protocol

    def run_urban(self, protocol: bytes, traces: Sequence[bytes]) -> dict[str, Any]:
        self.calls.append(("run_urban", (json.loads(protocol), tuple(traces))))
        self._check("run_urban")
        return REPORT

    def export_package(
        self,
        report: dict[str, Any],
        *,
        parquet: bool = False,
        publication_date: str | None = None,
        license_text: str | None = None,
    ) -> bytes:
        assert publication_date is None and license_text is None
        self.calls.append(("export_package", parquet))
        return b"PK-package"

    def verify_package(self, raw: bytes) -> dict[str, Any]:
        self.calls.append(("verify_package", raw))
        if raw != b"PK-package":
            raise ValueError("Package digest mismatch")
        return {"valid": True, "report_sha256": "b" * 64, "protocol_sha256": "a" * 64}

    def last(self) -> tuple[str, Any]:
        return self.calls[-1]

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    stub = FakeApi()
    for name in (
        "example_files",
        "import_local",
        "check_mobility",
        "freeze_urban",
        "run_urban",
        "export_package",
        "verify_package",
    ):
        monkeypatch.setattr(api, name, getattr(stub, name))
    return stub


def _page() -> None:
    from traffictwin.ui.urban_panel import render_urban_panel

    render_urban_panel()


def _app() -> AppTest:
    app = AppTest.from_function(_page, default_timeout=TIMEOUT).run()
    assert not app.exception
    return app


def _click(app: AppTest, name: str) -> AppTest:
    button = app.button(key=f"urban_{name}")
    assert not button.disabled, name
    button.click().run()
    assert not app.exception
    return app


def _texts(app: AppTest) -> str:
    kinds = ("markdown", "caption", "info", "warning", "error", "success", "text")
    return "\n".join(str(getattr(item, "value", "")) for kind in kinds for item in app.get(kind))


def _downloads(app: AppTest) -> list[str]:
    return [item.proto.label for item in app.get("download_button")]


def _frames(app: AppTest) -> str:
    return "\n".join(frame.value.to_csv() for frame in app.dataframe)


def _metrics(app: AppTest) -> dict[str, str]:
    return {item.label: item.value for item in app.metric}


def _upload(app: AppTest, name: str, files: list[tuple[str, bytes, str]]) -> None:
    app.file_uploader(key=f"urban_{name}").set_value(files).run()
    assert not app.exception


def _example_through_run(app: AppTest) -> AppTest:
    for name in ("import", "freeze", "run"):
        _click(app, name)
    return app


# -- pure helpers ------------------------------------------------------------------------


def test_plain_escapes_markdown_and_flattens_lines() -> None:
    assert panel.plain("*x* [a](b)\n<i>") == r"\*x\* \[a\]\(b\) \<i\>"


def test_study_shape_counts_blocks_and_completeness() -> None:
    shape = panel.study_shape(_protocol(blocks=("b1", "b2", "b3")))
    assert shape == {
        "runs": 4,
        "tasks": 80,
        "traces": 3,
        "sites": 2,
        "blocks": 3,
        "strata": 1,
        "complete_blocks": True,
    }
    protocol = _protocol(blocks=("b1", "b2"))
    protocol["design"]["settings"]["contexts"][1]["period"] = "pm"
    assert panel.study_shape(protocol)["complete_blocks"] is False


def test_budget_bounds_runs_and_tasks() -> None:
    assert panel.within_budget({"runs": panel.UI_MAX_RUNS, "tasks": panel.UI_MAX_TASKS})
    assert not panel.within_budget({"runs": panel.UI_MAX_RUNS + 1, "tasks": 1})
    assert not panel.within_budget({"runs": 1, "tasks": panel.UI_MAX_TASKS + 1})


def test_pooled_counts_keep_empty_cells_without_a_fraction() -> None:
    rows = panel.pooled(REPORT["cells"], "bin_start_local", (0, "independent", False))
    empty = [row for row in rows if row["offered"] == 0]
    assert len(empty) == 2 and all(row["on_time_fraction"] is None for row in empty)
    assert all(row["empty_cells"] == 1 for row in empty)
    assert panel.pooled(REPORT["cells"], "zone_id", (0, "independent", True)) == []
    zone = panel.pooled(REPORT["cells"], "zone_id", (0, "independent", False))
    assert [(row["policy"], row["on_time_fraction"]) for row in zone] == [
        ("ingress", 0.5),
        ("least-loaded", 0.75),
    ]


def test_effect_rows_select_scope_and_name_the_weighted_row() -> None:
    rows = panel.effect_rows(REPORT, "overall", (0, "independent", False))
    assert [row["Stratum"] for row in rows] == ["weighted", "weekday/am"]
    assert "Zone" not in rows[0] and rows[0]["Independent blocks"] == 1
    assert panel.effect_rows(REPORT, "zone", (0, "independent", False))[0]["Zone"] == "z1"
    assert panel.effect_rows(REPORT, "overall", (10, "independent", False)) == []


# -- AppTest flows -----------------------------------------------------------------------


def test_blank_launch_explains_privacy_and_runs_nothing(fake: FakeApi) -> None:
    app = _app()
    assert app.radio(key="urban_mode").value == panel.EXAMPLE
    assert "local Studio server" in _texts(app)
    assert fake.names() == []
    for name in ("freeze", "run", "fit"):
        assert app.button(key=f"urban_{name}").disabled, name
    assert not app.button(key="urban_import").disabled


def test_example_mode_runs_end_to_end_through_explicit_clicks(fake: FakeApi) -> None:
    app = _click(_app(), "import")
    assert fake.last() == (
        "import_local",
        (EXAMPLES["mobility.csv"], EXAMPLES["manifest.json"], False),
    )
    assert _metrics(app)["Kept samples"] == "20"
    assert {"Download PRIVATE trace.json", "Download QA (shareable)"} <= set(_downloads(app))

    _click(app, "fit")
    assert fake.last()[0] == "check_mobility"
    assert fake.last()[1][1:] == (EXAMPLES["observations.csv"], 20, 10.0)
    assert "MISSING\\_BINS" in _texts(app) and "d1" in _frames(app)
    assert "Download fit JSON" in _downloads(app)

    _click(app, "freeze")
    settings, traces, sites, classes, zones = fake.last()[1]
    assert (settings, sites, classes, zones) == (
        EXAMPLES["settings.json"],
        EXAMPLES["sites.csv"],
        EXAMPLES["classes.csv"],
        None,
    )
    assert len(traces) == 1
    assert "a" * 12 in _texts(app)
    assert "Only 1 independent block" in _texts(app)
    assert "run_urban" not in fake.names()

    _click(app, "run")
    assert fake.last() == ("run_urban", (fake.protocol, traces))
    metrics = _metrics(app)
    assert metrics["Evidence"] == "SIMULATED_EXPLORATORY"
    assert metrics["Mobility source class"] == "synthetic"
    frames = _frames(app)
    assert "Independent blocks" in frames and "weighted" in frames and "zero_denominator" in frames
    assert not any("task" in label.lower() for label in panel.EFFECT_LABELS.values())

    _click(app, "package")
    assert fake.last() == ("export_package", False)
    assert {"Download report JSON", "Download package"} <= set(_downloads(app))


def test_private_trace_and_raw_rows_never_reach_the_page(fake: FakeApi) -> None:
    app = _example_through_run(_app())
    _click(app, "fit")
    shown = _texts(app) + _frames(app) + " ".join(str(m.value) for m in app.metric)
    assert VEHICLE_MARK not in shown and "vehicle_id" not in shown


def test_switching_mode_clears_every_result(fake: FakeApi) -> None:
    app = _example_through_run(_app())
    assert app.metric
    app.radio(key="urban_mode").set_value(panel.LOCAL).run()
    assert not app.exception
    assert not app.metric
    assert app.button(key="urban_run").disabled and app.button(key="urban_freeze").disabled
    assert "earlier result was cleared" in _texts(app)
    app.radio(key="urban_mode").set_value(panel.EXAMPLE).run()
    assert not app.metric and app.button(key="urban_freeze").disabled


def test_editing_detector_controls_clears_the_fit(fake: FakeApi) -> None:
    app = _click(_click(_app(), "import"), "fit")
    assert "Download fit JSON" in _downloads(app)
    app.number_input(key="urban_fit_gate").set_value(25.0).run()
    assert "Download fit JSON" not in _downloads(app)


def _local_with_traces(app: AppTest) -> AppTest:
    app.radio(key="urban_mode").set_value(panel.LOCAL).run()
    app.radio(key="urban_trace_source").set_value(panel.USE_PROCESSED).run()
    _upload(
        app,
        "processed",
        [
            ("one.json", b"trace-one", "application/json"),
            ("two.json", b"trace-two", "application/json"),
        ],
    )
    _upload(app, "settings", [("settings.json", b"{}", "application/json")])
    _upload(app, "sites", [("sites.csv", b"s", "text/csv")])
    return app


def test_local_order_is_explicit_and_reordering_clears_the_protocol(fake: FakeApi) -> None:
    app = _click(_local_with_traces(_app()), "freeze")
    assert fake.last()[1][1] == (b"trace-one", b"trace-two")
    assert fake.last()[1][3:] == (None, None)
    assert "Download protocol JSON" in _downloads(app)
    order = app.multiselect[0]
    assert order.value == ["1. one.json", "2. two.json"]
    order.set_value(["2. two.json", "1. one.json"]).run()
    assert "Download protocol JSON" not in _downloads(app)
    assert app.button(key="urban_run").disabled
    _click(app, "freeze")
    assert fake.last()[1][1] == (b"trace-two", b"trace-one")


def test_editing_settings_clears_a_finished_report(fake: FakeApi) -> None:
    app = _click(_click(_local_with_traces(_app()), "freeze"), "run")
    assert "Download report JSON" in _downloads(app)
    _upload(app, "settings", [("settings.json", b'{"edited": 1}', "application/json")])
    assert "Download report JSON" not in _downloads(app)
    assert not app.metric


def test_local_import_detects_parquet_by_extension(fake: FakeApi) -> None:
    app = _app()
    app.radio(key="urban_mode").set_value(panel.LOCAL).run()
    assert {"mobility.csv", "settings.json"} <= set(_downloads(app))
    assert app.button(key="urban_import").disabled
    _upload(app, "raw", [("fleet.parquet", b"PAR1", "application/octet-stream")])
    _upload(app, "manifest", [("manifest.json", b"{}", "application/json")])
    _click(app, "import")
    assert fake.last() == ("import_local", (b"PAR1", b"{}", True))


def test_refusal_is_shown_as_plain_text_and_stores_nothing(fake: FakeApi) -> None:
    fake.refuse.add("import_local")
    app = _click(_app(), "import")
    errors = [item.value for item in app.error]
    assert errors == [r"Refused: Bad \*row\* \[see\]\(http\://x\) in input"]
    assert not app.metric and app.button(key="urban_freeze").disabled


def test_studies_above_the_page_budget_point_to_the_command_line(fake: FakeApi) -> None:
    fake.protocol = _protocol(runs=panel.UI_MAX_RUNS + 1)
    app = _click(_click(_app(), "import"), "freeze")
    assert app.button(key="urban_run").disabled
    assert "page budget" in _texts(app) and "command line" in _texts(app)


def test_complete_blocks_do_not_warn(fake: FakeApi) -> None:
    fake.protocol = _protocol(blocks=("b1", "b2", "b3"))
    app = _click(_click(_app(), "import"), "freeze")
    assert "independent block(s)" not in _texts(app)
    assert "Not every block" not in _texts(app)


def test_verify_package_accepts_and_refuses(fake: FakeApi) -> None:
    app = _app()
    _upload(app, "verify_file", [("urban_package.zip", b"PK-package", "application/zip")])
    _click(app, "verify")
    assert app.success and "b" * 64 in _texts(app)
    _upload(app, "verify_file", [("urban_package.zip", b"tampered", "application/zip")])
    _click(app, "verify")
    assert not app.success and "digest mismatch" in _texts(app)
