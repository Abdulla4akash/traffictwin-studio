"""Tests for the site plan (v2) disclosure review on a genuine tiny synthetic report.

The report comes from the real pipeline on the bundled synthetic teaching example
(``siting_files`` -> ``cut_windows`` -> ``freeze_siting`` -> ``run_siting``) with
sentinel plan and site labels, so the tests can check that nothing leaks.
"""

from __future__ import annotations

import copy
import functools
import json
import random
from typing import Any

import pytest

from traffictwin.env.study_plan import digest
from traffictwin.urban.disclosure import (
    SITING_REVIEW_FORMAT,
    WARNINGS,
    disclosure_review,
    siting_disclosure,
)
from traffictwin.urban.siting import freeze_siting, run_siting
from traffictwin.urban.siting_example import siting_files
from traffictwin.urban.windows import cut_windows

PLANS = ("qzxbaseplan", "qzxextendplan")
SITES = ("qzxwest", "qzxcentral", "qzxeast")
RAW = ("2026-01-12", "08:00", "day-1", "500045", "5900050", "Europe/London", "weekday")
BANNED = ("anonym", "safe", "guarantee", "no risk", "approved", "people were")
V1_KEYS = {
    "format", "report_sha256", "min_offers", "evidence", "mobility_source_class",
    "checks", "exposures", "warnings", "limitations", "next_steps",
}  # fmt: skip
V2_ROWS = [
    ("support", "presence_spans"),
    ("site_load", "arriving_tasks"),
    ("service", "offered_local_tasks"),
    ("service", "offered_v2i_tasks"),
]


def _labelled(raw: bytes) -> bytes:
    for old, new in zip(("west", "central", "east"), SITES, strict=True):
        raw = raw.replace(f"\n{old},".encode(), f"\n{new},".encode())
    return raw


@functools.cache
def _cached() -> str:
    files = siting_files()
    cut = cut_windows(
        files["mobility.csv"], files["manifest.json"], files["windows.csv"],
        time_zone="Europe/London",
    )  # fmt: skip
    traces = [cut[name] for name in sorted(cut) if name.startswith("trace-")]
    plans = [
        (PLANS[0], _labelled(files["baseline.csv"])),
        (PLANS[1], _labelled(files["extension.csv"])),
    ]
    protocol = freeze_siting(
        files["settings.json"], traces, plans,
        classes=files["classes.csv"], groups=files["zone_groups.csv"],
    )  # fmt: skip
    return json.dumps(run_siting(json.dumps(protocol).encode(), traces))


def _report() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_cached())
    return data


def _seal(report: dict[str, Any]) -> dict[str, Any]:
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    return {**body, "report_sha256": digest(body)}


def _text(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _expected(counts: list[int], threshold: int) -> tuple[int, int, int | None]:
    positive = [c for c in counts if c]
    small = sum(c < threshold for c in positive)
    return len(counts) - len(positive), small, min(positive, default=None)


def test_reviews_extend_each_unchanged_v1_review_in_plan_order() -> None:
    report = _report()
    before = copy.deepcopy(report)
    review = siting_disclosure(report)
    assert report == before  # An inventory, never an alteration.
    assert set(review) == {
        "format", "report_sha256", "min_offers", "evidence", "mobility_source_class",
        "warnings", "limitations", "reviews",
    }  # fmt: skip
    assert review["format"] == SITING_REVIEW_FORMAT
    assert review["report_sha256"] == report["report_sha256"]
    assert (review["min_offers"], review["evidence"]) == (5, "SIMULATED_EXPLORATORY")
    assert review["mobility_source_class"] == "synthetic"
    assert _text(review) == _text(siting_disclosure(_report()))
    assert json.loads(_text(review)) == review
    assert len(review["reviews"]) == len(PLANS)
    for position, plan in enumerate(PLANS):
        study = report["studies"][position]
        assert study["plan"] == plan
        v1 = disclosure_review(study["report"])
        got = review["reviews"][position]
        assert set(got) == V1_KEYS
        assert got["report_sha256"] == study["report"]["report_sha256"]
        assert {k: v for k, v in got.items() if k != "checks"} == {
            k: v for k, v in v1.items() if k != "checks"
        }
        assert got["checks"][: len(v1["checks"])] == v1["checks"]
        extra = got["checks"][len(v1["checks"]) :]
        assert [(row["scope"], row["unit"]) for row in extra] == V2_ROWS
        sources = {
            "presence_spans": [
                r["spans"] for r in report["protocol"]["support"] if r["plan"] == plan
            ],
            "arriving_tasks": [r["arrivals"] for r in report["site_load"] if r["plan"] == plan],
            "offered_local_tasks": [
                r["offered_local"] for r in report["service"] if r["plan"] == plan
            ],
            "offered_v2i_tasks": [r["offered_v2i"] for r in report["service"] if r["plan"] == plan],
        }
        for row in extra:
            counts = sources[row["unit"]]
            assert counts, row["unit"]  # The example populates every v2 table.
            assert row["rows"] == len(counts)
            assert (row["empty"], row["below_threshold"], row["min_positive"]) == _expected(
                counts, 5
            )
    # The extension plan covers every zone, so it never offers a local-only task,
    # and its extra site adds site load rows.
    base, extension = (r["checks"][-4:] for r in review["reviews"])
    assert extension[2] == {
        "scope": "service", "unit": "offered_local_tasks", "rows": 20, "empty": 20,
        "below_threshold": 0, "min_positive": None,
    }  # fmt: skip
    assert (base[1]["rows"], extension[1]["rows"]) == (120, 180)


def test_warnings_and_limitations_explain_spans_and_tasks_without_approval() -> None:
    review = siting_disclosure(_report())
    text = " ".join([*review["warnings"], review["limitations"]])
    assert "not people or vehicles" in review["limitations"]
    assert "presence spans and simulated tasks" in review["limitations"]
    assert any("subtracting" in w for w in review["warnings"])
    assert any("low_support" in w for w in review["warnings"])
    assert any("below the threshold" in w for w in review["warnings"])
    for word in BANNED:
        assert word not in _text(review).lower(), word
    assert "approval to share" in text  # Only ever as a negation.
    assert "not a de-identification" in text


def test_output_never_names_plans_sites_dates_or_other_hashes() -> None:
    report = _report()
    dumped = json.dumps(report)
    assert all(s in dumped for s in (*PLANS, *SITES, *RAW))
    text = _text(siting_disclosure(report, min_offers=50)).lower()
    allowed = {report["report_sha256"], *(s["report"]["report_sha256"] for s in report["studies"])}
    for secret in (*PLANS, *SITES, *RAW, "qzx"):
        assert secret.lower() not in text, secret
    hashes = {report["protocol"]["protocol_sha256"]}
    for study in report["studies"]:
        hashes.add(study["report"]["protocol"]["protocol_sha256"])
        hashes.update(row["tasks_sha256"] for row in study["report"]["runs"])
        hashes.update(row["scenario_sha256"] for row in study["report"]["runs"])
    assert hashes and not hashes & allowed
    for value in hashes:
        assert value not in text


def test_threshold_moves_only_sparse_counts_and_is_bounded() -> None:
    report = _report()
    low, high = siting_disclosure(report, min_offers=2), siting_disclosure(report, min_offers=1000)
    for review in high["reviews"]:
        assert [r["below_threshold"] for r in review["checks"]] == [
            r["rows"] - r["empty"] for r in review["checks"]
        ]
    for a, b in zip(low["reviews"], high["reviews"], strict=True):
        assert a["exposures"] == b["exposures"]
        assert [r["min_positive"] for r in a["checks"]] == [r["min_positive"] for r in b["checks"]]
    for bad in (True, 1, 1001, 5.0, "5", None):
        with pytest.raises(ValueError, match="from 2 to 1000"):
            siting_disclosure(report, min_offers=bad)  # type: ignore[arg-type]


def test_v2_rows_alone_raise_the_sparse_warning() -> None:
    from traffictwin.urban.disclosure import _with_v2

    quiet = {"checks": [], "warnings": [WARNINGS["locations"], WARNINGS["difference"]]}
    row = {"scope": "support", "unit": "presence_spans", "rows": 1, "empty": 0,
           "below_threshold": 1, "min_positive": 1}  # fmt: skip
    assert _with_v2(quiet, [{**row, "below_threshold": 0}])["warnings"] == quiet["warnings"]
    raised = _with_v2(quiet, [row])
    assert raised["warnings"] == [WARNINGS["sparse"], WARNINGS["locations"], WARNINGS["difference"]]
    assert raised["checks"] == [row]


def test_row_order_of_v2_tables_does_not_change_the_review() -> None:
    report = _report()
    shuffled = copy.deepcopy(report)
    for rows in (shuffled["site_load"], shuffled["service"], shuffled["protocol"]["support"]):
        random.Random(11).shuffle(rows)  # noqa: S311
    a, b = siting_disclosure(report), siting_disclosure(_seal(shuffled))
    assert a["report_sha256"] != b["report_sha256"]
    assert {**a, "report_sha256": ""} == {**b, "report_sha256": ""}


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
        (("format",), "QZX-ROW", "Expected a traffictwin.urban.report.v2"),
        (("evidence",), "QZX-ROW", "SIMULATED_EXPLORATORY"),
        (("mobility_source_class",), "QZX-ROW", "source class"),
        (("site_load", 0, "arrivals"), -1, "non-negative"),
        (("site_load", 0, "arrivals"), "QZX-ROW", "non-negative"),
        (("service", 0, "offered_v2i"), True, "non-negative"),
        (("protocol", "support", 0, "spans"), 1.0, "non-negative"),
        (("site_load", 0, "plan"), "QZX-ROW", "declared site plan"),
        (("service", 0), ["QZX-ROW"], "objects"),
        (("protocol", "support"), "QZX-ROW", "list"),
        (("protocol", "plans", 1, "plan"), "QZX-ROW", "protocol plans in order"),
        (("studies", 1, "plan"), PLANS[0], "distinct"),
        (("studies", 0, "extra"), "QZX-ROW", "exactly a plan label"),
        (("studies", 0, "report"), "QZX-ROW", "object"),
        (("studies", 0, "report", "cells", 0, "offered"), 1, "Site plan 1 report: .*digest"),
        (("studies", 1, "report", "format"), "QZX-ROW", "Site plan 2 report: Expected"),
    ],
)
def test_resealed_malformed_reports_are_refused_without_echo(
    path: tuple[Any, ...], value: object, message: str
) -> None:
    with pytest.raises(ValueError, match=message) as error:
        siting_disclosure(_seal(_edit(_report(), path, value)))
    assert "QZX" not in str(error.value) and "qzx" not in str(error.value)


def test_plan_counts_and_source_class_must_agree() -> None:
    report = _report()
    single = {**report, "studies": report["studies"][:1]}
    single["protocol"] = {**report["protocol"], "plans": report["protocol"]["plans"][:1]}
    with pytest.raises(ValueError, match="2 to 4 distinct"):
        siting_disclosure(_seal(single))
    study = _seal({**report["studies"][0]["report"], "mobility_source_class": "observed"})
    mixed = _edit(report, ("studies", 0, "report"), study)
    with pytest.raises(ValueError, match="share the report mobility source class"):
        siting_disclosure(_seal(mixed))


def test_unsealed_edits_and_non_reports_are_refused() -> None:
    report = _report()
    with pytest.raises(ValueError, match="digest"):
        siting_disclosure(_edit(report, ("site_load", 0, "arrivals"), 1))
    with pytest.raises(ValueError, match="digest"):
        siting_disclosure({**report, "report_sha256": "QZX"})
    with pytest.raises(ValueError, match="digest"):
        siting_disclosure({k: v for k, v in report.items() if k != "report_sha256"})
    with pytest.raises(ValueError, match="finite JSON"):
        siting_disclosure({**report, "limitations": float("nan")})
    with pytest.raises(ValueError, match="object"):
        siting_disclosure(["QZX"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Expected a traffictwin.urban.report.v2"):
        siting_disclosure(report["studies"][0]["report"])  # A v1 report is not a v2 one.
