"""Tests for the urban disclosure review on tiny synthetic end-to-end study reports.

Reports come from the real pipeline (``api.example_files`` -> ``import_local`` ->
``freeze_urban`` -> ``run_urban``); sentinel labels check that nothing leaks.
"""

from __future__ import annotations

import copy
import functools
import json
import random
from typing import Any

import pytest

from traffictwin.env.study_plan import digest
from traffictwin.urban import api
from traffictwin.urban.disclosure import REVIEW_FORMAT, disclosure_review

pytest.importorskip("pyproj")

FLEET = "Qzx Sentinel Fleet"
SITES = ("qzxwest", "qzxeast")
BLOCK = "qzx-block"
VEHICLE = "QZX-VEH-9"
SENTINELS = (FLEET, *SITES, BLOCK, VEHICLE, "qzx", "r00c00", "r00c01")
RAW = ("2026-01-05", "08:00", "500050", "5900050", "500000", "Europe/London", "weekday")
BANNED = ("anonym", "safe", "guarantee", "no risk", "approved")


def _run(*, vehicles: int = 2, sentinel: bool = False) -> dict[str, Any]:
    files = api.example_files()
    lines = files["mobility.csv"].decode().splitlines()
    keep = [lines[0]] + [r for r in lines[1:] if int(r.split(",")[0][-1]) < vehicles]
    if sentinel:
        keep = [keep[0]] + [r.replace("example-", VEHICLE) for r in keep[1:]]
        manifest = {**json.loads(files["manifest.json"]), "fleet_population": FLEET}
        settings = json.loads(files["settings.json"])
        settings["contexts"][0]["block_id"] = BLOCK
        files["manifest.json"] = json.dumps(manifest).encode()
        files["settings.json"] = json.dumps(settings).encode()
        files["sites.csv"] = files["sites.csv"].replace(b"west,", b"qzxwest,")
        files["sites.csv"] = files["sites.csv"].replace(b"east,", b"qzxeast,")
    trace, _ = api.import_local(("\n".join(keep) + "\n").encode(), files["manifest.json"])
    protocol = api.freeze_urban(
        files["settings.json"], [trace], files["sites.csv"], classes=files["classes.csv"]
    )
    return api.run_urban(json.dumps(protocol).encode(), [trace])


@functools.cache
def _cached(vehicles: int, sentinel: bool) -> str:
    return json.dumps(_run(vehicles=vehicles, sentinel=sentinel))


def _report(*, vehicles: int = 2, sentinel: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_cached(vehicles, sentinel))
    return data


def _seal(report: dict[str, Any]) -> dict[str, Any]:
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    return {**body, "report_sha256": digest(body)}


def _text(review: dict[str, Any]) -> str:
    return json.dumps(review, sort_keys=True, separators=(",", ":"))


def _expected(counts: list[int], threshold: int) -> tuple[int, int, int | None]:
    positive = [c for c in counts if c]
    small = sum(c < threshold for c in positive)
    return len(counts) - len(positive), small, min(positive, default=None)


def test_review_has_a_closed_deterministic_shape_and_correct_counts() -> None:
    report = _report()
    before = copy.deepcopy(report)
    review = disclosure_review(report)
    assert report == before  # An inventory, never an alteration.
    assert set(review) == {
        "format", "report_sha256", "min_offers", "evidence", "mobility_source_class",
        "checks", "exposures", "warnings", "limitations", "next_steps",
    }  # fmt: skip
    assert review["format"] == REVIEW_FORMAT
    assert review["report_sha256"] == report["report_sha256"]
    assert (review["min_offers"], review["evidence"]) == (5, "SIMULATED_EXPLORATORY")
    assert review["mobility_source_class"] == "synthetic"
    assert _text(review) == _text(disclosure_review(_report()))
    assert json.loads(_text(review)) == review
    tables = {"runs": "runs", "cells": "cells", "task_classes": "class_counts"}
    for row in review["checks"]:
        assert set(row) == {"scope", "unit", "rows", "empty", "below_threshold", "min_positive"}
        if row["scope"] == "traces":
            counts = [qa["vehicles"] for qa in report["qa"]]
        else:
            counts = [r["offered"] for r in report[tables[row["scope"]]]]
        assert row["rows"] == len(counts)
        assert (row["empty"], row["below_threshold"], row["min_positive"]) == _expected(counts, 5)
    assert [row["scope"] for row in review["checks"]] == [
        "runs", "cells", "task_classes", "traces",
    ]  # fmt: skip
    cells = disclosure_review(report, min_offers=25)["checks"][1]
    assert (cells["empty"], cells["below_threshold"], cells["min_positive"]) == (32, 12, 22)
    assert review["checks"][-1]["below_threshold"] == 1  # Two vehicles < 5.
    assert review["exposures"] == {
        "exact_dates": 2,  # One recorded date and one trace start.
        "clock_time_bins": len(report["cells"]),
        "exact_locations": 2 + 2 + 1,  # Two sites, two grid cell polygons, one grid.
        "identifiers_labels": review["exposures"]["identifiers_labels"],
        "vehicle_counts": 1,
    }
    # policies 2, variant 1, task classes 2, zones 3 (incl. outside), ingress 2,
    # block 1, stratum 1, fleet 1, day type 1, period 1, site ids 2.
    assert review["exposures"]["identifiers_labels"] == 17
    assert len(review["warnings"]) == 4  # sparse, locations, clock, difference
    assert not any("single vehicle" in text for text in review["warnings"])


def test_single_vehicle_trace_is_flagged() -> None:
    review = disclosure_review(_report(vehicles=1))
    traces = review["checks"][-1]
    assert traces == {
        "scope": "traces", "unit": "vehicles", "rows": 1, "empty": 0,
        "below_threshold": 1, "min_positive": 1,
    }  # fmt: skip
    assert any("single vehicle" in text for text in review["warnings"])
    assert any("subtracted" in text for text in review["warnings"])


def test_review_never_echoes_labels_coordinates_times_or_rows() -> None:
    report = _report(sentinel=True)
    dumped = json.dumps(report)
    assert all(s in dumped for s in (FLEET, *SITES, BLOCK, "r00c00", *RAW))
    assert VEHICLE not in dumped  # The pipeline itself keeps vehicle ids out.
    text = _text(disclosure_review(report, min_offers=50)).lower()
    for secret in (*SENTINELS, *RAW, report["protocol"]["protocol_sha256"]):
        assert secret.lower() not in text
    for row in report["runs"]:
        assert row["tasks_sha256"] not in text and row["scenario_sha256"] not in text
    for word in BANNED:
        assert word not in text


def test_threshold_changes_only_sparse_counts() -> None:
    report = _report()
    low, high = disclosure_review(report, min_offers=2), disclosure_review(report, min_offers=1000)
    assert [r["below_threshold"] for r in high["checks"]] == [
        r["rows"] - r["empty"] for r in high["checks"]
    ]
    assert low["checks"][0]["below_threshold"] == 0  # Run totals are large.
    edge = disclosure_review(report, min_offers=22)["checks"][1]  # The smallest cell is 22.
    assert (edge["below_threshold"], edge["min_positive"]) == (0, 22)
    assert disclosure_review(report, min_offers=23)["checks"][1]["below_threshold"] == 4
    assert low["exposures"] == high["exposures"]
    assert [r["min_positive"] for r in low["checks"]] == [r["min_positive"] for r in high["checks"]]


@pytest.mark.parametrize("bad", [True, False, 1, 0, -5, 1001, 10**30, 5.0, "5", None])
def test_threshold_must_be_a_bounded_integer(bad: object) -> None:
    with pytest.raises(ValueError, match="from 2 to 1000") as error:
        disclosure_review(_report(), min_offers=bad)  # type: ignore[arg-type]
    assert str(bad) not in str(error.value).replace("1000", "").replace("2", "")


def test_row_order_does_not_change_the_review() -> None:
    report = _report()
    shuffled = copy.deepcopy(report)
    for name in ("runs", "cells", "class_counts", "trace_means", "effects"):
        random.Random(7).shuffle(shuffled[name])  # noqa: S311
    a, b = disclosure_review(report), disclosure_review(_seal(shuffled))
    assert a["report_sha256"] != b["report_sha256"]
    assert {**a, "report_sha256": ""} == {**b, "report_sha256": ""}


def test_observed_source_adds_a_warning() -> None:
    review = disclosure_review(_seal({**_report(), "mobility_source_class": "observed"}))
    assert any("real vehicles" in text for text in review["warnings"])


def _edit(report: dict[str, Any], path: tuple[Any, ...], value: object) -> dict[str, Any]:
    changed = copy.deepcopy(report)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return changed


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("cells", 0, "offered"), -3, "non-negative"),
        (("cells", 0, "offered"), "QZX-ROW", "non-negative"),
        (("cells", 0, "offered"), True, "non-negative"),
        (("qa", 0, "vehicles"), 1.0, "non-negative"),
        (("runs",), {"QZX-ROW": 1}, "list"),
        (("cells", 0), ["QZX-ROW"], "objects"),
        (("protocol", "traces"), "QZX-ROW", "list"),
        (("protocol", "design"), None, "object"),
        (("zones_geojson", "features"), [{"properties": "QZX-ROW"}], "properties"),
        (("format",), "QZX-ROW", "Expected"),
        (("evidence",), "OBSERVED", "SIMULATED_EXPLORATORY"),
        (("mobility_source_class",), "QZX-ROW", "source class"),
    ],
)
def test_resealed_malformed_reports_are_refused_without_echo(
    path: tuple[Any, ...], value: object, message: str
) -> None:
    with pytest.raises(ValueError, match=message) as error:
        disclosure_review(_seal(_edit(_report(), path, value)))
    assert "QZX" not in str(error.value)


def test_unsealed_edits_and_non_reports_are_refused() -> None:
    report = _report()
    with pytest.raises(ValueError, match="digest"):
        disclosure_review(_edit(report, ("cells", 0, "offered"), 1))
    with pytest.raises(ValueError, match="digest"):
        disclosure_review({**report, "report_sha256": "QZX"})
    with pytest.raises(ValueError, match="digest"):
        disclosure_review({k: v for k, v in report.items() if k != "report_sha256"})
    with pytest.raises(ValueError, match="finite JSON"):
        disclosure_review({**report, "limitations": float("nan")})
    with pytest.raises(ValueError, match="object"):
        disclosure_review(["QZX"])  # type: ignore[arg-type]
