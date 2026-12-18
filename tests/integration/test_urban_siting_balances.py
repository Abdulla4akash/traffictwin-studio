"""Per-site balances and paired offers of matched site-plan studies, on tiny synthetic inputs.

The honest reports come from the real pipeline: the two-plan example of
``test_urban_siting_integrity`` and a variant with a shared-channel link, an
admission outage at ``west``, larger image uploads and a single-site ``solo``
plan. Each forgery keeps the v1 audit, the per-bin ledger totals and the service
table consistent and re-seals every digest, so only the new balance checks in
:mod:`traffictwin.urban.siting_checks` can refuse it.
"""

from __future__ import annotations

import copy
import functools
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from tests.integration.test_urban_siting_integrity import (
    GROUPS,
    LABELS,
    _forged,
    _inputs,
    _refit_v1,
    _refit_v2,
    _rehash,
    _report,
    _seal,
)

from traffictwin.env.study_plan import canonical
from traffictwin.urban import siting_checks
from traffictwin.urban.mobility import MAX_OUTPUT_SAMPLES
from traffictwin.urban.siting import freeze_siting, run_siting, validate_siting_report
from traffictwin.urban.siting_package import export_siting

pytest.importorskip("pyproj")

Row = dict[str, Any]
Edit = Callable[[Row], None]
RUN = ("trace", "seed", "policy", "age_ms", "variant", "outage")
BIN = 10_000_000  # The example uses two 10 s bins.
HIDDEN = (*LABELS, "solo")


@functools.cache
def _variant_bytes() -> bytes:
    """Shared channel, an outage at west from 2 s to 8 s and a west-only plan."""
    files, trace = _inputs()
    settings = json.loads(files["settings.json"])
    settings["variants"] = ["independent", "shared"]
    settings["outages"] = [{"rsu_id": "west", "start_us": 2_000_000, "end_us": 8_000_000}]
    classes = files["classes.csv"].replace(b"image,200000000,200000,", b"image,200000000,2000000,")
    solo = b"".join(
        line for line in files["sites.csv"].splitlines(keepends=True) if b"east" not in line
    )
    protocol = freeze_siting(
        canonical(settings),
        [trace],
        [("base", files["sites.csv"]), ("solo", solo)],
        classes=classes,
        groups=GROUPS,
        min_spans=1,
    )
    return canonical(run_siting(canonical(protocol), [trace]))


def _variant() -> Row:
    return dict(json.loads(_variant_bytes()))


def _match(row: Row, **fields: object) -> bool:
    return all(row[key] == value for key, value in fields.items())


def _load(report: Row, **fields: object) -> Row:
    return next(row for row in report["site_load"] if _match(row, **fields))


def _cell(report: Row, plan: str, **fields: object) -> Row:
    study = next(s for s in report["studies"] if s["plan"] == plan)
    return next(cell for cell in study["report"]["cells"] if _match(cell, **fields))


def _key(row: Row) -> tuple[Any, ...]:
    return tuple(row[field] for field in RUN)


# Real positives -----------------------------------------------------------------------


def test_honest_reports_with_forwards_carry_over_outages_and_one_site_validate() -> None:
    report = _report()
    validate_siting_report(report)
    loads = report["site_load"]
    # Least-loaded really forwards; ingress never does.
    assert any(r["forwarded_in"] for r in loads if r["policy"] == "least-loaded")
    assert not any(r["forwarded_in"] for r in loads if r["policy"] == "ingress")
    # Service started in one bin continues into a bin without new admissions.
    assert any(r["busy_unit_s"] and not r["admitted"] for r in loads)

    variant = _variant()
    validate_siting_report(variant)
    loads = variant["site_load"]
    unavailable = [r for r in loads if r["rejected_unavailable"]]
    assert unavailable and all(r["outage"] and r["site_id"] == "west" for r in unavailable)
    assert {r["bin_start_us"] for r in unavailable} == {0}
    assert any(r["channel_busy"] for r in variant["service"])
    for study in variant["studies"]:
        for cell in study["report"]["cells"]:
            assert not cell["dropped_channel_busy"] or cell["variant"] == "shared"
    assert not any(r["forwarded_in"] for r in loads if r["plan"] == "solo")
    export_siting(variant)


def test_support_span_cap_is_the_trace_position_limit() -> None:
    assert siting_checks.MAX_CELL_SPANS == MAX_OUTPUT_SAMPLES == 300_000


# Impossible service counts --------------------------------------------------------------


def _queue_drop_as(reason: str) -> Edit:
    """Relabel one ingress-policy queue-full drop in both the cell and its ledger row."""

    def edit(report: Row) -> None:
        cell = _cell(report, "base", policy="ingress", ingress="west", bin_start_us=0)
        row = _load(
            report,
            plan="base",
            site_id="west",
            bin_start_us=0,
            **dict(zip(RUN, _key(cell), strict=True)),
        )
        assert cell["dropped_queue_full"] and row["rejected_queue_full"]
        cell["dropped_queue_full"] -= 1
        row["rejected_queue_full"] -= 1
        cell[f"dropped_{reason}"] += 1
        if reason == "other":  # The ledger has no such column; admit the task there.
            row["admitted"] += 1
            row["compute_completed"] += 1
        elif reason == "rsu_unavailable":
            row["rejected_unavailable"] += 1
        else:  # channel_busy: the upload never reached the site.
            row["arrivals"] -= 1
            service = next(
                s
                for s in report["service"]
                if _match(s, plan="base", **dict(zip(RUN, _key(cell), strict=True)))
            )
            service["channel_busy"] += 1

    return edit


def _ingress_forward(report: Row) -> None:
    _load(report, plan="base", policy="ingress", site_id="west", bin_start_us=0)["forwarded_in"] = 1


def _forward_unsent(report: Row) -> None:
    # West keeps 18 of 27 uploads and passes 9 to east, which receives all 9.
    # Calling one west arrival forwarded leaves nothing passed on by others.
    fields = {"plan": "base", "policy": "least-loaded", "seed": 1, "age_ms": 0}
    assert _load(report, site_id="east", bin_start_us=0, **fields)["forwarded_in"] == 9
    _load(report, site_id="west", bin_start_us=0, **fields)["forwarded_in"] = 1


def _kept_unsent(report: Row) -> None:
    # Under ingress placement move one admitted task from west to east in bin 0.
    fields = {"plan": "base", "policy": "ingress", "seed": 1, "age_ms": 0, "bin_start_us": 0}
    west, east = _load(report, site_id="west", **fields), _load(report, site_id="east", **fields)
    assert west["on_time"] and not east["arrivals"]
    for field in ("arrivals", "admitted", "compute_completed", "on_time"):
        west[field] -= 1
        east[field] += 1


def _busy_unadmitted(report: Row) -> None:
    row = _load(
        report, plan="base", policy="ingress", seed=1, age_ms=0, site_id="east", bin_start_us=0
    )
    assert not row["admitted"] and not row["busy_unit_s"]
    row["busy_unit_s"] = 0.5
    row["utilisation"] = 0.5 / (2 * 10)  # east has two units in base.


IMPOSSIBLE: dict[str, tuple[Edit, str]] = {
    "dropped_other": (_queue_drop_as("other"), "drop reason that the simulator never produces"),
    "unavailable_without_outage": (
        _queue_drop_as("rsu_unavailable"),
        "Unavailable rejections need a declared outage",
    ),
    "channel_busy_without_shared_variant": (
        _queue_drop_as("channel_busy"),
        "Channel-busy drops need a shared-channel variant",
    ),
    "ingress_policy_forward": (_ingress_forward, "ingress placement policy never forwards"),
    "forward_not_passed_on": (_forward_unsent, "more forwarded tasks than other sites passed on"),
    "kept_more_than_uploaded": (_kept_unsent, "kept more tasks than vehicles uploaded"),
    "busy_before_admission": (_busy_unadmitted, "busy before any of its work was admitted"),
}


@pytest.mark.parametrize("case", sorted(IMPOSSIBLE))
def test_impossible_service_counts_are_refused(case: str) -> None:
    edit, reason = IMPOSSIBLE[case]
    forged = _forged(edit)
    with pytest.raises(ValueError, match=re.escape(reason)) as caught:
        validate_siting_report(forged)
    with pytest.raises(ValueError):
        export_siting(forged)
    assert not any(label in str(caught.value) for label in HIDDEN)


def _variant_forged(edit: Edit) -> Row:
    report = _variant()
    edit(report)
    return _seal(report)


def test_single_site_plans_cannot_forward() -> None:
    def forward(report: Row) -> None:
        row = next(
            r
            for r in report["site_load"]
            if r["plan"] == "solo" and r["policy"] == "least-loaded" and r["admitted"]
        )
        row["forwarded_in"] = 1

    with pytest.raises(ValueError, match="more forwarded tasks than other sites passed on"):
        validate_siting_report(_variant_forged(forward))


def test_unavailable_rejections_after_the_outage_ended_are_refused() -> None:
    # The west outage ends at 8 s, so a task created in the 10 s bin cannot meet it.
    def late(report: Row) -> None:
        fields = {"plan": "solo", "policy": "ingress", "seed": 1, "age_ms": 0, "outage": True}
        fields |= {"variant": "independent", "bin_start_us": BIN}
        row = _load(report, site_id="west", **fields)
        cell = _cell(
            report, "solo", ingress="west", **{k: v for k, v in fields.items() if k != "plan"}
        )
        assert row["rejected_queue_full"] and cell["dropped_queue_full"]
        row["rejected_queue_full"] -= 1
        row["rejected_unavailable"] += 1
        cell["dropped_queue_full"] -= 1
        cell["dropped_rsu_unavailable"] += 1

    with pytest.raises(ValueError, match="Unavailable rejections need a declared outage"):
        validate_siting_report(_variant_forged(late))


# Paired offers across plans and conditions ---------------------------------------------


def _move_task(plans: tuple[str, ...], chosen: Callable[[Row], bool], *, refit: bool) -> Edit:
    """Move one on-time task of trace 1, seed 1 from west's bin 0 to east's 10 s bin.

    Cells, ledger rows and v1 effects are refitted, so run totals, per-bin ledger
    totals and every same-condition v1 audit still hold. ``refit`` also refreshes
    the plan effects, which only succeeds while the plans still agree per condition.
    """
    moves = {("west", 0): -1, ("east", BIN): 1}

    def edit(report: Row) -> None:
        for item in report["studies"]:
            if item["plan"] not in plans:
                continue
            study = item["report"]
            runs = {_key(r) for r in study["runs"] if r["seed"] == 1 and chosen(r)}
            assert runs
            for cell in study["cells"]:
                if _key(cell) in runs and cell["ingress"]:
                    step = moves[cell["ingress"], cell["bin_start_us"]]
                    cell["offered"] += step
                    cell["on_time"] += step
                    cell["on_time_rate"] = cell["on_time"] / cell["offered"]
            for row in report["site_load"]:
                if row["plan"] == item["plan"] and _key(row) in runs:
                    step = moves.get((row["site_id"], row["bin_start_us"]), 0)
                    for field in ("arrivals", "admitted", "compute_completed", "on_time"):
                        row[field] += step
            _refit_v1(study)
            _rehash(study["protocol"], "protocol_sha256")
        if refit:
            _refit_v2(report)

    return edit


def _move_class(report: Row) -> None:
    """Relabel one location task of trace 1, seed 1 as an image task in every lean run."""
    study = report["studies"][1]["report"]
    assert report["studies"][1]["plan"] == "lean"
    for row in study["class_counts"]:
        if row["trace"] != 1 or row["seed"] != 1:
            continue
        step = -1 if row["task_class"] == "location" else 1
        row["offered"] += step
        row["on_time"] += step
        row["on_time_rate"] = row["on_time"] / row["offered"]


PAIRED: dict[str, tuple[Edit, str]] = {
    # Both plans agree within each condition, so v1 audits and plan effects hold.
    "zone_bin_across_conditions": (
        _move_task(("base", "lean"), lambda run: run["age_ms"] == 100, refit=True),
        "different counts by origin zone and bin",
    ),
    # plan_effects cannot be refitted here; the stale effects are never reached.
    "zone_bin_across_plans": (
        _move_task(("lean",), lambda run: True, refit=False),
        "different counts by origin zone and bin",
    ),
    "class_across_plans": (_move_class, "different counts by task class"),
}


@pytest.mark.parametrize("case", sorted(PAIRED))
def test_identical_tasks_offer_identical_counts_in_every_plan_and_condition(case: str) -> None:
    edit, reason = PAIRED[case]
    forged = _forged(edit)
    with pytest.raises(ValueError, match=re.escape(reason)) as caught:
        validate_siting_report(forged)
    assert not any(label in str(caught.value) for label in HIDDEN)


def test_check_tables_keeps_its_contract_and_reads_any_row_order() -> None:
    report = _variant()
    settings = siting_checks.check_tables(copy.deepcopy(report))
    assert settings.outages and settings.variants == ("independent", "shared")
    report["site_load"].reverse()  # Support order is sealed by the protocol digest.
    assert siting_checks.check_tables(report) == settings
