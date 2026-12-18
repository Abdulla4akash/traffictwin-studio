"""Site plan panel: pure helpers and AppTest flows against in-memory fake siting modules.

The siting modules are developed separately. These tests insert small fakes into
``sys.modules`` for the duration of each test, so they exercise the panel's contract
(arguments, order, state invalidation, privacy) without depending on engine output. The
last test runs the built-in example against the real modules when they are installed.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import types
import zipfile
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.ui import siting_panel as panel

TIMEOUT = 60
VEHICLE_MARK = "VEH-VEHICLE_MARK-7"
WINDOW_MARK = "WINDOW-ID-SECRET-9"
EXAMPLES = {
    name: f"{name}:{WINDOW_MARK if name == 'windows.csv' else VEHICLE_MARK}".encode()
    for name in panel.TEMPLATE_KEYS
}
QA = {
    "input_samples": 6,
    "kept_samples": 6,
    "dropped_samples": 0,
    "speed_flags": 0,
    "gaps": 0,
    "output_samples": 21,
}


def _trace(start: str) -> bytes:
    return json.dumps(
        {"manifest": {"wall_clock_start_utc": start}, "vehicles": [VEHICLE_MARK]}
    ).encode()


def _window_files() -> dict[str, bytes]:
    contexts = [
        {"recorded_date": "2026-07-06", "day_type": "weekday", "period": "AM", "block_id": "d1"},
        {"recorded_date": "2026-07-06", "day_type": "weekday", "period": "PM", "block_id": "d1"},
    ]
    return {
        "window-audit.json": b'{"input_rows": 30, "outside_rows": 18, "window_rows": 12}',
        "qa-02.json": json.dumps({**QA, "gaps": 1}).encode(),
        "trace-02.json": _trace("2026-07-06T16:00:00Z"),
        "contexts.json": json.dumps(
            {"contexts": contexts, "time_zone": "Europe/London", "duration_s": 20}
        ).encode(),
        "trace-01.json": _trace("2026-07-06T07:00:00Z"),
        "qa-01.json": json.dumps(QA).encode(),
    }


def _support(plan: str, zone: str, span: float, covered: float, low: bool) -> dict[str, Any]:
    return {
        "plan": plan,
        "trace": 1,
        "zone_id": zone,
        "bin_start_us": 0,
        "span_s": span,
        "covered_s": covered,
        "spans": 2,
        "expected_tasks": 10,
        "low_support": low,
    }


def _protocol(*, runs: int = 8, tasks: int = 120, min_p: float | None = None) -> dict[str, Any]:
    return {
        "format": "traffictwin.urban.protocol.v2",
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "protocol_sha256": "a" * 64,
        "reference": "baseline",
        "plans": [
            {"plan": "baseline", "protocol": {"traces": [{"trace": 1}, {"trace": 2}]}},
            {"plan": "upgrade", "protocol": {"traces": [{"trace": 1}, {"trace": 2}]}},
        ],
        "groups": [],
        "min_spans": 5,
        "run_count": runs,
        "expected_tasks": tasks,
        "support": [
            _support("upgrade", "z2", 10, 10, False),
            _support("baseline", "z1", 20, 10, False),
            _support("baseline", "z2", 10, 0, True),
        ],
        "resolution": {
            "n_blocks": 1,
            "complete_blocks": True,
            "method": "paired block permutation",
            "min_p": min_p,
            "families": [{"family": "overall", "tests": 2}],
            "note": "One *block* only",
        },
    }


REPORT: dict[str, Any] = {
    "format": "traffictwin.urban.report.v2",
    "report_sha256": "b" * 64,
    "evidence": "SIMULATED_EXPLORATORY",
    "mobility_source_class": "synthetic",
    "limitations": "Exploratory placement simulation.",
    "protocol": {"reference": "baseline"},
    "studies": [],
    "service": [],
    "site_load": [],
    "effects": [],
    "trace_means": [],
}


class Fake:
    """Records calls to the fake siting modules; behaviour is switched per test."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.refuse: set[str] = set()
        self.protocol = _protocol()

    def _call(self, name: str, args: object) -> None:
        self.calls.append((name, args))
        if name in self.refuse:
            raise ValueError("Bad *row* [see](http://x) in input")

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args(self, name: str) -> Any:  # noqa: ANN401 - recorded call arguments vary
        return [args for call, args in self.calls if call == name][-1]

    def modules(self) -> dict[str, types.ModuleType]:
        def module(name: str, **functions: Callable[..., Any]) -> types.ModuleType:
            item = types.ModuleType(name)
            for attr, function in functions.items():
                setattr(item, attr, function)
            return item

        def siting_files() -> dict[str, bytes]:
            self._call("siting_files", None)
            return dict(EXAMPLES)

        def cut_windows(
            raw: bytes, manifest: bytes, windows: bytes, *, time_zone: str, parquet: bool = False
        ) -> dict[str, bytes]:
            self._call("cut_windows", (raw, manifest, windows, time_zone, parquet))
            return _window_files()

        def combine_settings(settings: bytes, contexts: bytes) -> bytes:
            self._call("combine_settings", (settings, contexts))
            return b"combined:" + settings

        def freeze_siting(
            settings: bytes,
            traces: Sequence[bytes],
            sites: Sequence[tuple[str, bytes]],
            *,
            classes: bytes | None = None,
            zones: bytes | None = None,
            groups: bytes | None = None,
            min_spans: int | None = None,
            pairwise: bool = False,
        ) -> dict[str, Any]:
            args = (settings, tuple(traces), tuple(sites), classes, zones, groups, min_spans)
            self._call("freeze_siting", args)
            return self.protocol

        def run_siting(protocol: bytes, traces: Sequence[bytes]) -> dict[str, Any]:
            self._call("run_siting", (json.loads(protocol), tuple(traces)))
            return REPORT

        def validate_siting_report(report: dict[str, Any]) -> None:
            self._call("validate_siting_report", report["report_sha256"])

        def freeze_files(protocol: dict[str, Any]) -> dict[str, bytes]:
            self._call("freeze_files", protocol["protocol_sha256"])
            return {
                "protocol.json": b"{}",
                "support.csv": b"plan\n",
                "resolution.json": b"{}",
            }

        def export_siting(report: dict[str, Any]) -> bytes:
            self._call("export_siting", report["report_sha256"])
            return b"PK-siting"

        def verify_siting(raw: bytes) -> dict[str, Any]:
            self._call("verify_siting", raw)
            if raw != b"PK-siting":
                raise ValueError("Package digest mismatch")
            return {
                "valid": True,
                "report_sha256": "b" * 64,
                "protocol_sha256": "a" * 64,
                "evidence": "SIMULATED_EXPLORATORY",
                "plans": 2,
                "runs": 8,
                "format": "traffictwin.urban.siting.package.v2",
            }

        def render_siting_results(report: dict[str, Any]) -> None:
            import streamlit as st

            self._call("render_siting_results", report["report_sha256"])
            st.caption("CHARTS-RENDERED")

        return {
            "traffictwin.urban.siting_example": module("e", siting_files=siting_files),
            "traffictwin.urban.windows": module("w", cut_windows=cut_windows),
            "traffictwin.urban.siting": module(
                "s",
                combine_settings=combine_settings,
                freeze_siting=freeze_siting,
                run_siting=run_siting,
                validate_siting_report=validate_siting_report,
            ),
            "traffictwin.urban.siting_package": module(
                "p",
                freeze_files=freeze_files,
                export_siting=export_siting,
                verify_siting=verify_siting,
            ),
            "traffictwin.ui.siting_results": module(
                "r", render_siting_results=render_siting_results
            ),
        }


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    stub = Fake()
    for name, module in stub.modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    return stub


def _page() -> None:
    from traffictwin.ui.siting_panel import render_siting_panel

    render_siting_panel()


def _app() -> AppTest:
    app = AppTest.from_function(_page, default_timeout=TIMEOUT).run()
    assert not app.exception
    return app


def _click(app: AppTest, name: str) -> AppTest:
    button = app.button(key=f"siting_{name}")
    assert not button.disabled, name
    button.click().run()
    assert not app.exception
    return app


def _texts(app: AppTest) -> str:
    kinds = ("markdown", "caption", "info", "warning", "error", "success", "text", "code")
    return "\n".join(str(getattr(item, "value", "")) for kind in kinds for item in app.get(kind))


def _downloads(app: AppTest) -> list[str]:
    return [item.proto.label for item in app.get("download_button")]


def _frames(app: AppTest) -> str:
    return "\n".join(frame.value.to_csv() for frame in app.dataframe)


def _metrics(app: AppTest) -> dict[str, str]:
    return {item.label: item.value for item in app.metric}


def _results(app: AppTest) -> list[str]:
    return sorted(k for k in app.session_state.filtered_state if k.startswith(panel.RESULT))


def _upload(app: AppTest, name: str, files: list[tuple[str, bytes, str]]) -> None:
    app.file_uploader(key=f"siting_{name}").set_value(files).run()
    assert not app.exception


def _review(app: AppTest) -> AppTest:
    boxes = [box for box in app.checkbox if str(box.key).startswith("siting_reviewed_")]
    assert len(boxes) == 1
    boxes[0].check().run()
    assert not app.exception
    return app


def _example_frozen(app: AppTest) -> AppTest:
    return _click(_review(_click(app, "prepare")), "freeze")


# -- pure helpers ------------------------------------------------------------------------


def test_plain_escapes_markdown_and_flattens_lines() -> None:
    assert panel.plain("*x* [a](b)\n<i>") == r"\*x\* \[a\]\(b\) \<i\>"


def test_time_zone_check_accepts_iana_names_only() -> None:
    assert panel.valid_time_zone("Europe/London") and panel.valid_time_zone("UTC")
    for bad in ("", " UTC", "Mars/Base", "../etc/passwd", "+01:00", "x" * 101):
        assert not panel.valid_time_zone(bad), bad


def test_plan_problem_requires_two_to_four_distinct_identifiers() -> None:
    assert panel.plan_problem(["baseline", "upgrade"]) is None
    assert panel.plan_problem(["a", "b", "c", "d"]) is None
    assert "2 to 4" in str(panel.plan_problem(["only"]))
    assert "2 to 4" in str(panel.plan_problem(["a", "b", "c", "d", "e"]))
    assert "plan 2" in str(panel.plan_problem(["a", "../sites"]))
    assert "plan 1" in str(panel.plan_problem(["", "b"]))
    assert "different" in str(panel.plan_problem(["Plan", "plan"]))


def test_read_windows_orders_by_number_and_is_invariant_to_file_order() -> None:
    files = _window_files()
    first = panel.read_windows(files, "UTC")
    second = panel.read_windows(dict(reversed(list(files.items()))), "UTC")
    assert first == second
    assert first.traces == (files["trace-01.json"], files["trace-02.json"])
    assert first.time_zone == "Europe/London" and first.duration_s == 20
    assert first.audit == {"input_rows": 30, "outside_rows": 18, "window_rows": 12}
    assert [row["Local start"] for row in first.rows] == [
        "2026-07-06 08:00:00",
        "2026-07-06 17:00:00",
    ]
    assert [row["Period"] for row in first.rows] == ["AM", "PM"]
    assert [row["Flags"] for row in first.rows] == ["none", "gaps 1"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda f: f.pop("qa-02.json"), "quality report"),
        (lambda f: f.pop("trace-01.json"), "consecutively"),
        (lambda f: f.pop("contexts.json"), "contexts.json"),
        (lambda f: f.update({"contexts.json": b'{"contexts": [{}]}'}), "number of contexts"),
        (lambda f: f.update({"qa-01.json": b"[1]"}), "JSON object"),
    ],
)
def test_read_windows_refuses_inconsistent_output(
    change: Callable[[dict[str, bytes]], object], message: str
) -> None:
    files = _window_files()
    change(files)
    with pytest.raises(ValueError, match=message):
        panel.read_windows(files, "UTC")


def test_flags_and_local_start_degrade_safely() -> None:
    assert panel.flags({"output_samples": 0, "dropped_samples": 2, "speed_flags": 1}) == (
        "no positions; dropped 2; speed 1"
    )
    assert panel.local_start(b"not json", "UTC") == "—"
    assert panel.local_start(_trace("2026-01-05T08:00:00"), "UTC") == "—"
    assert panel.local_start(_trace("2026-01-05T08:00:00Z"), "Europe/London") == (
        "2026-01-05 08:00:00"
    )


def test_private_zip_is_deterministic_and_holds_exactly_the_files() -> None:
    files = _window_files()
    data = panel.private_zip(files)
    assert data == panel.private_zip(dict(reversed(list(files.items()))))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == sorted(files)
        assert all(archive.read(name) == files[name] for name in files)


def test_plan_summary_and_zero_coverage_follow_plan_order() -> None:
    protocol = _protocol()
    rows = panel.plan_summary(protocol)
    assert [(row["Plan"], row["Role"]) for row in rows] == [
        ("baseline", "reference"),
        ("upgrade", "candidate"),
    ]
    baseline = rows[0]
    assert baseline["Exposure (span s)"] == 30 and baseline["Covered (s)"] == 10
    assert baseline["Coverage"] == pytest.approx(1 / 3)
    assert (baseline["Low-support cells"], baseline["Zero-coverage cells"]) == (1, 1)
    assert baseline["Expected tasks"] == 20 and rows[1]["Coverage"] == 1.0
    assert panel.zero_coverage(protocol) == [
        {"Plan": "baseline", "Zone": "z2", "Exposure (span s)": 10.0}
    ]
    protocol["support"][1]["expected_tasks"] += 0.375
    assert panel.plan_summary(protocol)[0]["Expected tasks"] == 20.375
    protocol["support"].append(_support("upgrade", "z3", 0, 0, False))
    assert len(panel.zero_coverage(protocol)) == 1


def test_shape_budget_and_resolution_notes() -> None:
    shape = panel.study_shape(_protocol())
    assert shape == {
        "plans": 2,
        "traces": 2,
        "runs": 8,
        "tasks": 120,
        "blocks": 1,
        "min_spans": 5,
    }
    assert panel.within_budget({"runs": panel.UI_MAX_RUNS, "tasks": panel.UI_MAX_TASKS})
    assert not panel.within_budget({"runs": panel.UI_MAX_RUNS + 1, "tasks": 1})
    assert not panel.within_budget({"runs": 1, "tasks": panel.UI_MAX_TASKS + 1})
    notes = panel.resolution_notes({"n_blocks": 1, "complete_blocks": False, "min_p": None})
    assert len(notes) == 3 and "Only 1 independent" in notes[0]
    assert panel.resolution_notes({"n_blocks": 8, "complete_blocks": True, "min_p": 0.0078125})[
        0
    ].startswith("The smallest attainable p-value is 0.007812")


def test_cli_snippet_names_every_trace_in_order() -> None:
    snippet = panel.cli_snippet(3)
    assert "range(1, 4)" in snippet and "run_siting" in snippet and "export_siting" in snippet
    compile(snippet, "snippet", "exec")


# -- AppTest flows -----------------------------------------------------------------------


def test_blank_launch_explains_privacy_and_runs_nothing(fake: Fake) -> None:
    app = _app()
    assert app.radio(key="siting_mode").value == panel.EXAMPLE
    assert "local Studio server" in _texts(app)
    assert fake.names() == ["siting_files"]
    for name in ("freeze", "run"):
        assert app.button(key=f"siting_{name}").disabled, name
    assert not app.button(key="siting_prepare").disabled
    assert _results(app) == []


def test_example_runs_end_to_end_through_explicit_clicks(fake: Fake) -> None:
    app = _click(_app(), "prepare")
    assert fake.args("cut_windows") == (
        EXAMPLES["mobility.csv"],
        EXAMPLES["manifest.json"],
        EXAMPLES["windows.csv"],
        "Europe/London",
        False,
    )
    assert _metrics(app)["Rows outside windows"] == "18"
    frames = _frames(app)
    assert "2026-07-06 17:00:00" in frames and "PM" in frames and "gaps 1" in frames
    assert "Download PRIVATE window traces (ZIP)" in _downloads(app)
    assert app.button(key="siting_freeze").disabled

    _click(_review(app), "freeze")
    contexts = _window_files()["contexts.json"]
    assert fake.args("combine_settings") == (EXAMPLES["settings.json"], contexts)
    settings, traces, sites, classes, zones, groups, min_spans = fake.args("freeze_siting")
    assert settings == b"combined:" + EXAMPLES["settings.json"]
    assert traces == (_window_files()["trace-01.json"], _window_files()["trace-02.json"])
    assert sites == (
        ("baseline", EXAMPLES["baseline.csv"]),
        ("upgrade", EXAMPLES["upgrade.csv"]),
        ("extension", EXAMPLES["extension.csv"]),
    )
    assert (classes, zones, groups, min_spans) == (
        EXAMPLES["classes.csv"],
        None,
        EXAMPLES["zone_groups.csv"],
        None,
    )
    texts = _texts(app)
    assert "a" * 64 in texts and "exposure but no site coverage" in texts
    assert "fewer than the minimum spans" in texts and "Only 1 independent" in texts
    assert "One \\*block\\* only" in texts and "does not make results anonymous" in texts
    assert _metrics(app)["Smallest p-value"] == "none"
    assert {"Download protocol.json", "Download support.csv", "Download resolution.json"} <= set(
        _downloads(app)
    )
    assert "run_siting" not in fake.names()

    _click(app, "run")
    protocol, run_traces = fake.args("run_siting")
    assert protocol == fake.protocol and run_traces == traces
    assert fake.names()[-2:] == ["validate_siting_report", "render_siting_results"]
    assert "CHARTS-RENDERED" in _texts(app)
    assert _metrics(app)["Reference plan"] == "baseline"
    assert "exact site coordinates" in _texts(app)

    _click(app, "package")
    assert fake.args("export_siting") == "b" * 64
    assert "Download siting package (ZIP)" in _downloads(app)


def test_private_positions_and_window_ids_never_reach_the_page(fake: Fake) -> None:
    app = _click(_example_frozen(_app()), "run")
    shown = _texts(app) + _frames(app) + " ".join(str(m.value) for m in app.metric)
    shown = shown.replace("\\", "")  # Markdown escaping must not hide a leak.
    assert VEHICLE_MARK not in shown and WINDOW_MARK not in shown
    assert "trace-01.json" not in shown


def test_switching_mode_clears_every_result_including_private_windows(fake: Fake) -> None:
    app = _click(_example_frozen(_app()), "run")
    assert _results(app) == [panel.RESULT + n for n in ("frozen", "report", "windows")]
    app.radio(key="siting_mode").set_value(panel.LOCAL).run()
    assert not app.exception
    assert _results(app) == [] and not app.metric
    assert app.button(key="siting_freeze").disabled and app.button(key="siting_run").disabled
    app.radio(key="siting_mode").set_value(panel.EXAMPLE).run()
    assert _results(app) == [] and app.button(key="siting_freeze").disabled


def test_unticking_the_review_clears_the_frozen_plans(fake: Fake) -> None:
    app = _example_frozen(_app())
    assert "Download protocol.json" in _downloads(app)
    next(box for box in app.checkbox if str(box.key).startswith("siting_reviewed_")).uncheck().run()
    assert "Download protocol.json" not in _downloads(app)
    assert panel.RESULT + "frozen" not in _results(app)


def test_minimum_spans_override_is_explicit_and_bound_to_the_protocol(fake: Fake) -> None:
    app = _example_frozen(_app())
    app.toggle(key="siting_min_spans_override").set_value(True).run()
    assert "Download protocol.json" not in _downloads(app)
    app.number_input(key="siting_min_spans").set_value(7).run()
    _click(app, "freeze")
    assert fake.args("freeze_siting")[-1] == 7
    app.number_input(key="siting_min_spans").set_value(8).run()
    assert "Download protocol.json" not in _downloads(app)


def test_studies_above_the_page_limit_point_to_the_local_route(fake: Fake) -> None:
    fake.protocol = _protocol(tasks=panel.UI_MAX_TASKS + 1)
    app = _example_frozen(_app())
    assert app.button(key="siting_run").disabled
    texts = _texts(app)
    assert "page limit" in texts and "run_siting(protocol, traces)" in texts


def test_refusal_is_plain_text_and_stores_nothing(fake: Fake) -> None:
    fake.refuse.add("cut_windows")
    app = _click(_app(), "prepare")
    assert [item.value for item in app.error] == [
        r"Refused: Bad \*row\* \[see\]\(http\://x\) in input"
    ]
    assert _results(app) == [] and not app.checkbox


def test_invalid_report_is_never_shown(fake: Fake) -> None:
    fake.refuse.add("validate_siting_report")
    app = _click(_example_frozen(_app()), "run")
    assert "render_siting_results" not in fake.names()
    assert panel.RESULT + "report" not in _results(app) and app.error


def _local(app: AppTest) -> AppTest:
    app.radio(key="siting_mode").set_value(panel.LOCAL).run()
    assert not app.exception
    return app


def test_local_cut_needs_a_valid_time_zone_and_detects_parquet(fake: Fake) -> None:
    app = _local(_app())
    assert {"windows.csv", "zone_groups.csv", "baseline.csv"} <= set(_downloads(app))
    _upload(app, "raw", [("fleet.parquet", b"PAR1", "application/octet-stream")])
    _upload(app, "manifest", [("manifest.json", b"{}", "application/json")])
    _upload(app, "windows", [("windows.csv", b"w", "text/csv")])
    app.text_input(key="siting_time_zone").input("Mars/Base").run()
    assert app.button(key="siting_prepare").disabled and "IANA" in _texts(app)
    app.text_input(key="siting_time_zone").input("America/New_York").run()
    _click(app, "prepare")
    assert fake.args("cut_windows") == (b"PAR1", b"{}", b"w", "America/New_York", True)


def test_hidden_private_windows_are_dropped_when_the_trace_source_changes(fake: Fake) -> None:
    app = _local(_app())
    for name in ("raw", "windows"):
        _upload(app, name, [(f"{name}.csv", b"x", "text/csv")])
    _upload(app, "manifest", [("manifest.json", b"{}", "application/json")])
    _click(app, "prepare")
    assert _results(app) == [panel.RESULT + "windows"]
    app.radio(key="siting_trace_source").set_value(panel.USE_PROCESSED).run()
    assert _results(app) == []


def test_local_plans_are_ordered_labelled_and_validated(fake: Fake) -> None:
    app = _local(_app())
    app.radio(key="siting_trace_source").set_value(panel.USE_PROCESSED).run()
    _upload(
        app,
        "processed",
        [("b.json", b"trace-b", "application/json"), ("a.json", b"trace-a", "application/json")],
    )
    _upload(app, "settings", [("settings.json", b"{}", "application/json")])
    app.radio(key="siting_plan_count").set_value(3).run()
    for index in range(3):
        _upload(app, f"plan_file_{index}", [(f"p{index}.csv", f"s{index}".encode(), "text/csv")])
    app.text_input(key="siting_plan_label_2").input("Upgrade").run()
    assert app.button(key="siting_freeze").disabled and "different name" in _texts(app)
    app.text_input(key="siting_plan_label_2").input("north").run()
    _click(app, "freeze")
    assert "combine_settings" not in fake.names()
    settings, traces, sites, *_ = fake.args("freeze_siting")
    assert settings == b"{}" and traces == (b"trace-a", b"trace-b")
    assert sites == (("baseline", b"s0"), ("upgrade", b"s1"), ("north", b"s2"))
    app.text_input(key="siting_plan_label_1").input("candidate").run()
    assert "Download protocol.json" not in _downloads(app)


def test_processed_traces_merge_optional_contexts(fake: Fake) -> None:
    app = _local(_app())
    app.radio(key="siting_trace_source").set_value(panel.USE_PROCESSED).run()
    _upload(app, "processed", [("t.json", b"trace-1", "application/json")])
    _upload(app, "contexts", [("contexts.json", b'{"contexts": []}', "application/json")])
    _upload(app, "settings", [("settings.json", b"{}", "application/json")])
    for index in range(2):
        _upload(app, f"plan_file_{index}", [("p.csv", f"s{index}".encode(), "text/csv")])
    _click(app, "freeze")
    assert fake.args("combine_settings") == (b"{}", b'{"contexts": []}')


def test_verify_package_accepts_and_refuses(fake: Fake) -> None:
    app = _app()
    _upload(app, "verify_file", [("siting_package.zip", b"PK-siting", "application/zip")])
    _click(app, "verify")
    texts = _texts(app)
    assert app.success and "Plans 2" in texts and "Runs 8" in texts and "b" * 64 in texts
    _upload(app, "verify_file", [("siting_package.zip", b"tampered", "application/zip")])
    _click(app, "verify")
    assert not app.success and "digest mismatch" in _texts(app)


def test_missing_engine_is_reported_without_a_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Fake().modules():
        monkeypatch.setitem(sys.modules, name, None)
    app = _app()
    assert "does not include the site plan engine" in _texts(app)


# -- integration with the real modules, when they are installed ---------------------------

REAL = all(
    importlib.util.find_spec(f"traffictwin.{name}") is not None
    for name in ("urban.windows", "urban.siting", "urban.siting_example", "urban.siting_package")
)


@pytest.mark.skipif(not REAL, reason="siting engine modules are not installed in this build")
def test_real_example_prepares_and_freezes_without_errors() -> None:
    app = _example_frozen(_app())
    assert not app.error, [item.value for item in app.error]
    assert "Download protocol.json" in _downloads(app)
    assert not app.button(key="siting_run").disabled
