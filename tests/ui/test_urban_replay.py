"""Local data > processed traces > Use a saved protocol, on the real urban API.

Tiny synthetic toy traces only (software QA, no research data). The urban services
are real; ``run_urban`` is wrapped only to record when it is called. No browser.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.ui import urban_panel as panel
from traffictwin.urban import api

TIMEOUT = 120
PRIVATE_FILE_NAME = "private-depot-route"
TOY_VEHICLE = "toy-east"
CLEARED = "earlier result was cleared"


@dataclass(frozen=True)
class Toy:
    day_1: bytes
    day_2: bytes
    settings: bytes
    sites: bytes
    classes: bytes
    protocol: bytes


def _trace(start: str, block_date: str) -> bytes:
    files = api.example_files()
    rows = ["vehicle_id,t_utc,x_m,y_m"] + [
        f"{TOY_VEHICLE}-{v},{block_date}T08:00:{int(start) + 5 * i:02d}Z,"
        f"{500_200 - 50 * i},{5_900_050 + 2 * v}"
        for i in range(5)
        for v in (0, 1)
    ]
    manifest = json.loads(files["manifest.json"])
    manifest["wall_clock_start_utc"] = f"{block_date}T08:00:{start}Z"
    trace, _ = api.import_local(("\n".join(rows) + "\n").encode(), json.dumps(manifest).encode())
    return trace


def _settings(second_date: str, block: str = "day-2") -> bytes:
    settings = json.loads(api.example_files()["settings.json"])
    settings["contexts"].append(
        {"recorded_date": second_date, "day_type": "weekday", "period": "AM", "block_id": block}
    )
    return json.dumps(settings).encode()


@pytest.fixture(scope="module")
def toy() -> Toy:
    files = api.example_files()
    day_1, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    day_2 = _trace("00", "2026-01-06")
    settings = _settings("2026-01-06")
    protocol = api.freeze_urban(
        settings, [day_1, day_2], files["sites.csv"], classes=files["classes.csv"]
    )
    return Toy(
        day_1,
        day_2,
        settings,
        files["sites.csv"],
        files["classes.csv"],
        json.dumps(protocol).encode(),
    )


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, ...]]:
    calls: list[tuple[bytes, ...]] = []
    real = api.run_urban

    def spy(protocol: bytes, traces: Sequence[bytes]) -> dict[str, Any]:
        calls.append(tuple(traces))
        return real(protocol, traces)

    monkeypatch.setattr(api, "run_urban", spy)
    return calls


# -- helpers -----------------------------------------------------------------------------


def _page() -> None:
    from traffictwin.ui.urban_panel import render_urban_panel

    render_urban_panel()


def _ok(app: AppTest) -> AppTest:
    assert not app.exception, app.exception
    return app


def _processed(saved: bool) -> AppTest:
    app = _ok(AppTest.from_function(_page, default_timeout=TIMEOUT).run())
    _ok(app.radio(key="urban_mode").set_value(panel.LOCAL).run())
    _ok(app.radio(key="urban_trace_source").set_value(panel.USE_PROCESSED).run())
    if saved:
        _ok(app.checkbox(key="urban_use_saved").check().run())
    return app


def _upload(app: AppTest, name: str, files: list[tuple[str, bytes]]) -> AppTest:
    app.file_uploader(key=f"urban_{name}").set_value(
        [(file_name, data, "application/json") for file_name, data in files]
    ).run()
    return _ok(app)


def _click(app: AppTest, name: str) -> AppTest:
    button = app.button(key=f"urban_{name}")
    assert not button.disabled, name
    button.click().run()
    return _ok(app)


def _texts(app: AppTest) -> str:
    kinds = ("markdown", "caption", "info", "warning", "error", "success", "text", "code")
    return "\n".join(str(getattr(item, "value", "")) for kind in kinds for item in app.get(kind))


def _frames(app: AppTest) -> str:
    return "\n".join(frame.value.to_csv() for frame in app.dataframe)


def _crosswalk(app: AppTest) -> list[dict[str, Any]]:
    """Rows of the order crosswalk table, or [] when it is not on the page."""

    for frame in app.dataframe:
        if "Study trace" in frame.value.columns:
            return list(frame.value.to_dict("records"))
    return []


def _reported(app: AppTest) -> bool:
    return any(item.label == "Evidence" for item in app.metric)


def _reversed_uploads(app: AppTest, toy: Toy) -> AppTest:
    return _upload(
        app,
        "processed",
        [(f"{PRIVATE_FILE_NAME}-b.json", toy.day_2), (f"{PRIVATE_FILE_NAME}-a.json", toy.day_1)],
    )


# -- flows -------------------------------------------------------------------------------


def test_saved_protocol_matches_reversed_uploads_and_runs_on_click(
    toy: Toy, runs: list[tuple[bytes, ...]]
) -> None:
    app = _reversed_uploads(_processed(saved=True), toy)
    assert not app.multiselect, "the saved protocol fixes the order"
    assert app.button(key="urban_match").disabled and app.button(key="urban_run").disabled
    assert not [b for b in app.button if b.key == "urban_freeze"]

    _upload(app, "saved_protocol", [(f"{PRIVATE_FILE_NAME}-protocol.json", toy.protocol)])
    preview = _crosswalk(app)
    assert [row["Block"] for row in preview] == ["day-1", "day-2"]
    assert "Upload" not in preview[0]
    assert app.button(key="urban_run").disabled and runs == []

    _click(app, "match")
    assert app.success and "match the saved protocol" in _texts(app)
    rows = _crosswalk(app)
    assert [(row["Study trace"], row["Upload"]) for row in rows] == [(1, 2), (2, 1)]
    assert rows[1]["Start (local)"] == "2026-01-06T08:00:00+00:00"
    assert "--trace trace-01.json" in app.code[0].value
    assert "overlap" not in _texts(app)
    assert runs == [], "matching never runs the study"

    _click(app, "run")
    assert runs == [(toy.day_1, toy.day_2)]
    assert {m.label: m.value for m in app.metric}["Evidence"] == "SIMULATED_EXPLORATORY"
    shown = _texts(app) + _frames(app)
    assert PRIVATE_FILE_NAME not in shown and TOY_VEHICLE not in shown


def test_changing_uploads_or_mode_clears_the_match_and_report(
    toy: Toy, runs: list[tuple[bytes, ...]]
) -> None:
    app = _reversed_uploads(_processed(saved=True), toy)
    _upload(app, "saved_protocol", [("p.json", toy.protocol)])
    _click(_click(app, "match"), "run")
    assert app.metric

    _upload(app, "processed", [("a.json", toy.day_1), ("b.json", toy.day_2)])
    assert not app.metric and CLEARED in _texts(app)
    assert app.button(key="urban_run").disabled
    _click(_click(app, "match"), "run")
    assert app.metric and len(runs) == 2

    _ok(app.checkbox(key="urban_use_saved").uncheck().run())
    assert not app.metric and app.button(key="urban_run").disabled
    _ok(app.checkbox(key="urban_use_saved").check().run())
    assert not app.metric and app.button(key="urban_run").disabled
    assert not app.success, "switching modes needs a fresh explicit check"
    assert app.button(key="urban_match").disabled, "the protocol upload is not carried over"
    _upload(app, "saved_protocol", [("p.json", toy.protocol)])
    assert not app.success
    _click(app, "match")
    assert app.success and not _reported(app) and len(runs) == 2


def test_refused_matches_are_plain_errors_and_keep_the_run_disabled(
    toy: Toy, runs: list[tuple[bytes, ...]]
) -> None:
    app = _upload(_processed(saved=True), "processed", [("only.json", toy.day_1)])
    _upload(app, "saved_protocol", [("p.json", toy.protocol)])
    _click(app, "match")
    assert "No upload matches protocol trace\\(s\\) 2" in _texts(app)
    assert app.button(key="urban_run").disabled

    edited = json.loads(toy.protocol)
    edited["run_count"] += 1
    _upload(app, "saved_protocol", [("p.json", json.dumps(edited).encode())])
    assert "digest mismatch" in _texts(app), "the loaded protocol is checked on upload"
    _upload(app, "saved_protocol", [("p.json", b"{")])
    assert "Refused" in _texts(app) and _crosswalk(app) == []
    assert runs == []


def test_newly_frozen_protocol_shows_crosswalk_overlap_and_command(toy: Toy) -> None:
    overlapping = _trace("10", "2026-01-05")
    app = _processed(saved=False)
    _upload(app, "processed", [("x.json", toy.day_1), ("y.json", overlapping)])
    # One day is one block, so the overlapping window shares block day-1.
    _upload(app, "settings", [("settings.json", _settings("2026-01-05", "day-1"))])
    app.file_uploader(key="urban_sites").set_value([("sites.csv", toy.sites, "text/csv")]).run()
    _click(_ok(app), "freeze")
    rows = _crosswalk(app)
    assert [row["Study trace"] for row in rows] == [1, 2] and "Upload" not in rows[0]
    assert rows[1]["Start (UTC)"] == "2026-01-05T08:00:10Z"
    assert "overlap in time for study traces 1 and 2" in _texts(app)
    command = app.code[0].value
    assert command.index("trace-01.json") < command.index("trace-02.json")
    assert "x.json" not in command and "Download protocol JSON" in [
        item.proto.label for item in app.get("download_button")
    ]
