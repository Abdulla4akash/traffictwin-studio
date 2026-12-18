"""Siting v2 results view on tiny synthetic report dictionaries (no study is run).

The fixture has two traces with declared contexts, as real v1 study reports do: trace 1
is ``weekday/AM`` and trace 2 is ``weekday/PM``. Their counts differ on purpose, so a
summary that ignores the selected period gives a visibly wrong number.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest
from pyproj import Transformer
from streamlit.testing.v1 import AppTest

from traffictwin.ui import siting_results as view
from traffictwin.ui.siting_results import Selection

TIMEOUT = 60
REF, CAND = "base", "plus"
CONDITION = (0, "independent", False)
OTHER = (100, "independent", False)
PERIOD = "weekday/AM"
EVENING = "weekday/PM"
CONTEXTS = [
    {"block_id": "day-1", "day_type": "weekday", "period": "AM", "recorded_date": "2026-01-12"},
    {"block_id": "day-1", "day_type": "weekday", "period": "PM", "recorded_date": "2026-01-12"},
]
# Per trace (AM, PM): offered tasks and their split over the two zones.
OFFERED = {1: 30, 2: 70}
ZONE_OFFERED = {1: (("r00c00", 20), ("r00c01", 10)), 2: (("r00c00", 10), ("r00c01", 60))}
SELECTION = Selection(CAND, REF, "least-loaded", CONDITION)
SITE_TRACES = {"Site in both plans", "Only in plan plus", "Only in plan base"}
TO_LONLAT = Transformer.from_crs("EPSG:32630", "EPSG:4326", always_xy=True)


def _lonlat(x: float, y: float) -> list[float]:
    lon, lat = TO_LONLAT.transform(x, y)
    return [lon, lat]


def _square(x0: float, y0: float) -> list[list[list[float]]]:
    corners = [(x0, y0), (x0 + 100, y0), (x0 + 100, y0 + 100), (x0, y0 + 100), (x0, y0)]
    return [[_lonlat(x, y) for x, y in corners]]


def _site(site: str, zone: str, x: float, y: float, units: int) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": _lonlat(x, y)},
        "properties": {"site_id": site, "zone_id": zone, "x_m": x, "y_m": y, "units": units},
    }


def _run(policy: str, trace: int, condition: tuple[int, str, bool] = CONDITION) -> dict[str, Any]:
    age, variant, outage = condition
    return {"trace": trace, "seed": 1, "policy": policy, "age_ms": age, "variant": variant,
            "outage": outage}  # fmt: skip


def _study(plan: str, sites: list[dict[str, Any]], on_time: tuple[int, int]) -> dict[str, Any]:
    zones = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"zone_id": zone},
                "geometry": {"type": "Polygon", "coordinates": _square(x0, 5900000)},
            }
            for zone, x0 in (("r00c00", 500000), ("r00c01", 500100))
        ],
    }
    runs, cells, effects = [], [], []
    for policy in ("ingress", "least-loaded"):
        for trace in (1, 2):
            runs.append(
                {**_run(policy, trace), "offered": OFFERED[trace], "on_time": on_time[trace - 1]}
            )
            for zone, offered in (*ZONE_OFFERED[trace], ("outside", 0)):
                cells.append({**_run(policy, trace), "zone_id": zone, "offered": offered})
    effects.append(
        {
            "scope": "overall",
            "zone_id": "",
            "stratum": "",
            "policy": "least-loaded",
            "age_ms": 0,
            "variant": "independent",
            "outage": False,
            "mean": 0.05,
            "n_units": 1,
            "status": "too_few_blocks",
            "lower": None,
            "upper": None,
            "p_value": None,
            "holm_p_value": None,
        }  # fmt: skip
    )
    return {
        "format": "traffictwin.urban.report.v1",
        "baseline": "ingress",
        "protocol": {
            "epsg": 32630,
            "sites_geojson": {"type": "FeatureCollection", "features": sites},
            "design": {
                "settings": {
                    "contexts": CONTEXTS,
                    "weights": {PERIOD: 0.6, EVENING: 0.4},
                    "duration_s": 20,
                    "bin_s": 10,
                }
            },
        },
        "zones_geojson": zones,
        "runs": runs,
        "cells": cells,
        "effects": effects,
        "method": {
            "statuses": {
                "too_few_blocks": "Fewer than 3 independent blocks: point estimate only.",
                "zero_denominator": "A paired run offered no tasks in this scope: no estimate.",
                "available": "Point estimate, interval and p-value.",
            }
        },
    }


def _effect(scope: str, policy: str, mean: float | None, **extra: object) -> dict[str, Any]:
    row = {
        "scope": scope, "zone_id": "", "stratum": "", "policy": policy, "age_ms": 0,
        "variant": "independent", "outage": False, "mean": mean, "n_units": 4,
        "status": "available" if mean is not None else "zero_denominator",
        "lower": None if mean is None else mean - 0.02,
        "upper": None if mean is None else mean + 0.02,
        "p_value": None if mean is None else 0.04, "holm_p_value": None if mean is None else 0.08,
        "plan": CAND, "reference": REF, "group_set": "", "group": "",
    }  # fmt: skip
    row.update(extra)
    return row


def _report() -> dict[str, Any]:
    ref_sites = [
        _site("west", "r00c00", 500050, 5900050, 1),
        _site("east", "r00c01", 500150, 5900050, 2),
    ]
    cand_sites = [
        _site("west", "r00c00", 500050, 5900050, 1),
        _site("north", "r00c01", 500150, 5900080, 2),
    ]
    effects = [
        _effect("overall", "least-loaded", 0.034),
        _effect("overall", "least-loaded", 0.5, age_ms=100),  # other condition
        _effect("overall", "ingress", -0.2),  # other rule
        _effect("overall", "least-loaded", 0.01, stratum=PERIOD, holm_p_value=None),
        _effect("overall", "least-loaded", 0.06, stratum=EVENING, holm_p_value=None),
        _effect("zone", "least-loaded", 0.12, zone_id="r00c00"),
        _effect("zone", "least-loaded", None, zone_id="r00c01"),
        _effect("zone", "least-loaded", None, zone_id="outside"),
        _effect("zone", "least-loaded", -0.25, zone_id="r00c00", stratum=PERIOD),
        _effect("group", "least-loaded", 0.07, group_set="ward", group="A", holm_p_value=0.12),
        _effect("group", "least-loaded", -0.03, group_set="ward", group="B", holm_p_value=0.5),
        _effect("group", "least-loaded", 0.2, group_set="ward", group="A", stratum=PERIOD),
    ]
    # (plan, trace, site, arrivals, admitted, queue full, unavailable, forwarded in,
    #  completed, on time, busy unit-seconds); arrivals = admitted + rejections.
    load = [
        {
            "plan": plan,
            **_run("least-loaded", trace),
            "site_id": site,
            "bin_start_us": 0,
            "arrivals": arrivals,
            "admitted": admitted,
            "rejected_queue_full": full,
            "rejected_unavailable": down,
            "forwarded_in": forwarded,
            "compute_completed": done,
            "on_time": on_time,
            "busy_unit_s": busy,
            "utilisation": busy / 10,
        }  # fmt: skip
        for plan, trace, site, arrivals, admitted, full, down, forwarded, done, on_time, busy in (
            (REF, 1, "west", 20, 15, 4, 1, 2, 14, 12, 10.0),
            (REF, 2, "west", 6, 6, 0, 0, 5, 6, 5, 6.0),
            (CAND, 1, "north", 20, 15, 4, 1, 2, 14, 12, 8.0),
        )
    ]
    load.append({**load[0], "policy": "ingress", "busy_unit_s": 999.0})  # other rule
    # Per trace: offered_local + offered_v2i equals the run's offered tasks.
    service = [
        {
            "plan": plan,
            **_run("least-loaded", trace),
            "local_on_time": local_on_time,
            "offered_local": local,
            "offered_v2i": OFFERED[trace] - local,
            "in_flight": in_flight,
            "channel_busy": busy,
        }  # fmt: skip
        for plan in (REF, CAND)
        for trace, local, local_on_time, in_flight, busy in ((1, 5, 3, 1, 2), (2, 10, 9, 0, 4))
    ]
    support = [
        {
            "plan": plan,
            "trace": trace,
            "zone_id": zone,
            "bin_start_us": 0,
            "span_s": 10.0,
            "covered_s": covered,
            "spans": spans,
            "expected_tasks": 5,
            "low_support": spans < 5,
        }  # fmt: skip
        for plan, trace, zone, covered, spans in (
            (REF, 1, "r00c00", 10.0, 6),
            (REF, 1, "r00c01", 4.0, 2),  # the only low-support bin is in the AM trace
            (REF, 2, "r00c00", 10.0, 6),
            (REF, 2, "r00c01", 10.0, 6),
            (CAND, 1, "r00c00", 10.0, 6),
            (CAND, 1, "r00c01", 10.0, 6),
            (CAND, 2, "r00c00", 10.0, 6),
            (CAND, 2, "r00c01", 10.0, 6),
        )
    ]
    protocol = {
        "format": "traffictwin.urban.protocol.v2",
        "evidence": "SIMULATED_EXPLORATORY",
        "reference": REF,
        "plans": [{"plan": REF, "protocol": {}}, {"plan": CAND, "protocol": {}}],
        "groups": [
            {"zone_id": "r00c00", "group_set": "ward", "group": "A"},
            {"zone_id": "r00c01", "group_set": "ward", "group": "B"},
        ],
        "min_spans": 5,
        "support": support,
        "resolution": {
            "n_blocks": 4,
            "complete_blocks": True,
            "method": "sign-flip",
            "min_p": 0.125,
            "families": [{"scope": "group", "group_set": "ward"}],
            "note": "Four blocks limit the smallest p-value.",
        },
    }
    return {
        "format": view.FORMAT,
        "report_sha256": "a" * 64,
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "limitations": "Synthetic limitations text.",
        "protocol": protocol,
        "studies": [
            {"plan": REF, "report": _study(REF, ref_sites, (15, 35))},
            {"plan": CAND, "report": _study(CAND, cand_sites, (18, 52))},
        ],
        "service": service,
        "site_load": load,
        "effects": effects,
        "trace_means": [],
    }


@pytest.fixture()
def report() -> dict[str, Any]:
    return _report()


def test_formatting_is_signed_percentage_points() -> None:
    assert view.signed_pp(0.034) == "+3.4 pp"
    assert view.signed_pp(-0.25) == "-25.0 pp"
    assert view.signed_pp(-0.0001) == "0.0 pp"
    assert view.signed_pp(None) == "no estimate"
    assert view.interval_pp(-0.012, 0.045) == "-1.2 to +4.5 pp"
    assert view.interval_pp(None, 0.1) == "not available"
    assert view.plain("a*b<c>") == "a\\*b\\<c\\>"


def test_selection_holds_plan_rule_and_condition_fixed(report: dict[str, Any]) -> None:
    view.check_report(report)
    assert view.plan_names(report) == [REF, CAND]
    assert view.policies(report, CAND) == ["ingress", "least-loaded"]
    assert view.conditions(report, CAND, "least-loaded") == [CONDITION, OTHER]
    assert view.strata(report, SELECTION) == ["", PERIOD, EVENING]
    row = view.overall_effect(report, SELECTION)
    assert row is not None and row["mean"] == 0.034
    period = view.overall_effect(report, Selection(CAND, REF, "least-loaded", CONDITION, PERIOD))
    assert period is not None and period["mean"] == 0.01
    other = view.overall_effect(report, Selection(CAND, REF, "ingress", CONDITION))
    assert other is not None and other["mean"] == -0.2
    assert view.overall_effect(report, Selection(CAND, "other", "ingress", CONDITION)) is None


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.update(format="traffictwin.urban.report.v1"),
        lambda r: r["protocol"].update(reference=CAND),
        lambda r: r["protocol"].update(plans=r["protocol"]["plans"][:1]),
        lambda r: r["protocol"]["plans"].append({"plan": REF}),
        lambda r: r["studies"].reverse(),
        lambda r: r.update(effects="rows"),
    ],
)
def test_reports_of_the_wrong_shape_are_refused(
    report: dict[str, Any], edit: Callable[[dict[str, Any]], object]
) -> None:
    edit(report)
    with pytest.raises(ValueError):
        view.check_report(report)


def test_group_and_zone_tables_keep_holm_counts_and_support(report: dict[str, Any]) -> None:
    groups = view.effect_table(report, SELECTION, "group")
    assert [(g["Group"], g["Difference"], g["Holm p"]) for g in groups] == [
        ("A", "+7.0 pp", "0.12"),
        ("B", "-3.0 pp", "0.5"),
    ]
    a, b = groups
    assert a["95% interval"] == "+5.0 to +9.0 pp" and a["Zones"] == 1
    # Pooled over both traces: 20 + 10 offered in zone A and 10 + 60 in zone B.
    assert (a["Offered (base)"], a["Offered (plus)"], b["Offered (plus)"]) == (30, 30, 70)
    assert (b["Low-support bins (base)"], b["Low-support bins (plus)"]) == (1, 0)

    zones = view.effect_table(report, SELECTION, "zone")
    assert [z["Zone"] for z in zones] == ["r00c00", "r00c01", "outside"]
    assert zones[1]["Difference"] == "no estimate" and zones[1]["Status"] == "zero_denominator"
    assert zones[1]["95% interval"] == "not available" and zones[2]["Offered (plus)"] == 0
    period = view.effect_table(
        report, Selection(CAND, REF, "least-loaded", CONDITION, PERIOD), "zone"
    )
    assert [(z["Zone"], z["Difference"]) for z in period] == [("r00c00", "-25.0 pp")]
    period_groups = view.effect_table(
        report, Selection(CAND, REF, "least-loaded", CONDITION, PERIOD), "group"
    )
    assert [(g["Group"], g["Offered (base)"]) for g in period_groups] == [("A", 20)]
    counts = {row["Status"]: row["Rows"] for row in view.status_counts(report, SELECTION)}
    assert counts == {"available": 4, "zero_denominator": 2}


def test_site_load_pools_capacity_time_and_marks_added_removed(report: dict[str, Any]) -> None:
    assert view.site_changes(report, REF, CAND) == {
        "east": "removed",
        "north": "added",
        "west": "kept",
    }
    rows = {(r["plan"], r["site_id"]): r for r in view.site_load(report, SELECTION)}
    assert set(rows) == {(REF, "east"), (REF, "west"), (CAND, "north"), (CAND, "west")}
    west = rows[(REF, "west")]
    # 16 busy unit-seconds over 1 unit × 20 s × 2 runs, not the mean of per-row fractions.
    assert west["capacity_unit_s"] == 40 and west["utilisation"] == pytest.approx(0.4)
    assert west["arrivals"] == 26 and west["forwarded_in"] == 7
    assert west["admitted"] == 21 and west["rejected"] == 5 and west["compute_completed"] == 20
    assert rows[(CAND, "north")]["utilisation"] == pytest.approx(8 / 80)
    assert rows[(REF, "east")]["utilisation"] == 0 and rows[(REF, "east")]["change"] == "removed"

    report["site_load"].append({**report["site_load"][0], "site_id": "ghost"})
    with pytest.raises(ValueError, match="outside its plan"):
        view.site_load(report, SELECTION)


def test_service_summary_shares_use_explicit_denominators(report: dict[str, Any]) -> None:
    ref, cand = view.service_summary(report, SELECTION)
    assert ref["Plan"] == REF and ref["Runs"] == 2 and ref["Offered"] == 100
    assert ref["On-time share"] == "50.0%" and cand["On-time share"] == "70.0%"
    assert ref["Local"] == 15 and ref["Local on-time share"] == "80.0%"
    assert ref["Offloaded (V2I)"] == 85 and ref["Offloaded share"] == "85.0%"
    assert (ref["Channel busy"], ref["Not delivered (in flight)"]) == (6, 1)
    assert ref["Coverage share"] == "85.0%" and cand["Coverage share"] == "100.0%"


AM = Selection(CAND, REF, "least-loaded", CONDITION, PERIOD)
PM = Selection(CAND, REF, "least-loaded", CONDITION, EVENING)


def test_period_traces_follow_declared_contexts(report: dict[str, Any]) -> None:
    assert view.period_traces(report, REF, "") is None
    assert view.period_traces(report, REF, PERIOD) == frozenset({1})
    assert view.period_traces(report, CAND, EVENING) == frozenset({2})
    assert view.scope_text(report, CAND, PERIOD) == "period weekday/AM only (1 of 2 traces)"
    assert "all 2 traces pooled" in view.scope_text(report, CAND, "")
    with pytest.raises(ValueError, match="no trace for the selected period"):
        view.period_traces(report, REF, "weekend/AM")
    # Reports without contexts keep the pooled view; a named period then cannot be resolved.
    del report["studies"][0]["report"]["protocol"]["design"]["settings"]["contexts"]
    assert view.run_totals(report, REF, "least-loaded", CONDITION)["offered"] == 100
    with pytest.raises(ValueError):
        view.service_summary(report, AM)


def test_selected_period_filters_every_descriptive_summary(report: dict[str, Any]) -> None:
    am = view.service_summary(report, AM)[0]
    pm = view.service_summary(report, PM)[0]
    assert (am["Runs"], am["Offered"], am["Local"], am["Offloaded (V2I)"]) == (1, 30, 5, 25)
    assert (pm["Runs"], pm["Offered"], pm["Local"], pm["Offloaded (V2I)"]) == (1, 70, 10, 60)
    assert (am["Channel busy"], am["Not delivered (in flight)"]) == (2, 1)
    assert (am["On-time share"], pm["On-time share"]) == ("50.0%", "50.0%")
    assert (am["Coverage share"], pm["Coverage share"]) == ("70.0%", "100.0%")

    load = {s: {(r["plan"], r["site_id"]): r for r in view.site_load(report, s)} for s in (AM, PM)}
    west_am, west_pm = load[AM][(REF, "west")], load[PM][(REF, "west")]
    assert (west_am["arrivals"], west_am["forwarded_in"], west_am["rejected"]) == (20, 2, 5)
    assert (west_pm["arrivals"], west_pm["forwarded_in"], west_pm["rejected"]) == (6, 5, 0)
    # One run per period, so capacity is 1 unit × 20 s × 1 run in each.
    assert west_am["capacity_unit_s"] == west_pm["capacity_unit_s"] == 20
    assert west_am["utilisation"] == pytest.approx(0.5)
    assert west_pm["utilisation"] == pytest.approx(0.3)
    assert load[PM][(CAND, "north")]["arrivals"] == 0
    assert load[PM][(CAND, "north")]["utilisation"] == 0

    assert view.support_summary(report, PERIOD)[(REF, "r00c01")]["low_support"] == 1
    assert view.support_summary(report, EVENING)[(REF, "r00c01")]["low_support"] == 0
    am_runs = view.run_totals(report, REF, "least-loaded", CONDITION, PERIOD)
    assert am_runs == {"runs": 1, "offered": 30, "on_time": 15}
    assert view.zone_offered(report, REF, "least-loaded", CONDITION, EVENING) == {
        "r00c00": 10, "r00c01": 60, "outside": 0,
    }  # fmt: skip


def test_pooled_summaries_are_plain_sums_of_periods_not_reweighted(
    report: dict[str, Any],
) -> None:
    for plan in (REF, CAND):
        total = view.run_totals(report, plan, "least-loaded", CONDITION)
        parts = [
            view.run_totals(report, plan, "least-loaded", CONDITION, s) for s in (PERIOD, EVENING)
        ]
        assert total == {key: parts[0][key] + parts[1][key] for key in total}
    pooled = {(r["plan"], r["site_id"]): r for r in view.site_load(report, SELECTION)}
    for key, row in pooled.items():
        split = [
            next(r for r in view.site_load(report, s) if (r["plan"], r["site_id"]) == key)
            for s in (AM, PM)
        ]
        for field in (*view.LOAD_FIELDS, "busy_unit_s", "capacity_unit_s"):
            assert row[field] == split[0][field] + split[1][field]
    # 0.6 × 30 + 0.4 × 70 = 46 would be a reweighted total; the pooled view shows 100.
    assert view.service_summary(report, SELECTION)[0]["Offered"] == 100


def test_site_load_labels_count_by_execution_site(report: dict[str, Any]) -> None:
    rows = view.site_load(report, SELECTION)
    figure = view.load_figure(rows, "period weekday/AM traces")
    title = figure.layout.title.text
    assert "execution site" in title and "period weekday/AM traces" in title
    assert "Ingress" not in title
    hover = " ".join(trace.hovertemplate for trace in figure.data)
    assert "Execution site" in hover and "arrivals" in hover and "Forwarded in" in hover
    assert [list(c) for c in figure.data[0].customdata][:1] == [[0, 0]]
    assert [26, 7] in [list(c) for c in figure.data[0].customdata]
    util = view.utilisation_figure(rows, REF)
    assert "units × duration × runs" in util.layout.title.text
    assert "all traces pooled" in util.layout.title.text


def test_map_shows_plan_difference_with_both_plans_sites(report: dict[str, Any]) -> None:
    result = view.comparison_map(report, SELECTION)
    assert result is not None
    figure, data = result
    title = figure.layout.title.text
    assert "Plan plus minus plan base, rule least-loaded held fixed" in title
    assert "weighted across periods" in title
    names = [trace.name for trace in figure.data]
    assert "Roadside site" not in names
    texts = " ".join(str(trace.text) + str(trace.hovertext) for trace in figure.data)
    assert view.MAP_RULE not in texts + title
    assert "Plan plus minus plan base (rule least-loaded in both, weighted across periods)" in texts
    assert "+12.0 pp" in texts and "no estimate" in texts
    assert data.outside is not None and data.outside.difference_pp is None
    sites = {
        trace.name: list(trace.hovertext) for trace in figure.data if trace.name in SITE_TRACES
    }
    assert ["west" in t for t in sites["Site in both plans"]] == [True]
    assert ["north" in t for t in sites["Only in plan plus"]] == [True]
    assert ["east" in t for t in sites["Only in plan base"]] == [True]

    assert "26 arrivals executed here (7 forwarded in)" in " ".join(sites["Site in both plans"])

    period = Selection(CAND, REF, "least-loaded", CONDITION, PERIOD)
    figure, _ = view.comparison_map(report, period) or (None, None)
    assert figure is not None and "period weekday/AM" in figure.layout.title.text
    texts = " ".join(str(trace.text) + str(trace.hovertext) for trace in figure.data)
    assert "-25.0 pp" in texts and "period weekday/AM" in texts
    assert "no weighted row" not in texts and "no row for this period" in texts
    # Site hover follows the period: 20 AM arrivals at west, not the pooled 26.
    assert "Plan base: 20 arrivals executed here (2 forwarded in)" in texts
    figure, _ = view.comparison_map(report, PM) or (None, None)
    assert figure is not None
    texts = " ".join(str(trace.hovertext) for trace in figure.data)
    assert "Plan base: 6 arrivals executed here (5 forwarded in)" in texts


def test_map_without_geometry_or_with_bad_values(report: dict[str, Any]) -> None:
    bare = copy.deepcopy(report)
    bare["studies"][1]["report"]["zones_geojson"] = None
    assert view.comparison_map(bare, SELECTION) is None
    zone = next(e for e in report["effects"] if e["scope"] == "zone" and e["mean"] == 0.12)
    zone["mean"] = 1.5
    with pytest.raises(ValueError):
        view.comparison_map(report, SELECTION)


def _page(report: dict[str, object]) -> None:
    from traffictwin.ui.siting_results import render_siting_results

    render_siting_results(dict(report))


def _frame(app: AppTest, column: str) -> dict[str, list[Any]]:
    """The one rendered table that has ``column``, as column lists."""

    (frame,) = [d.value for d in app.dataframe if column in d.value.columns]
    return {str(name): list(values) for name, values in frame.to_dict("list").items()}


def test_render_shows_comparison_warnings_charts_and_details(report: dict[str, Any]) -> None:
    app = AppTest.from_function(_page, args=(report,), default_timeout=TIMEOUT).run()
    assert not app.exception and not app.error
    warnings = " ".join(w.value for w in app.warning)
    assert "SIMULATED" in warnings and "not causal" in warnings and "citywide" in warnings
    assert "Sparse support" in warnings and "Missing is not zero" not in warnings
    assert app.selectbox(key="siting_result_plan").options == [CAND]
    assert app.selectbox(key="siting_result_policy").value == "ingress"
    app.selectbox(key="siting_result_policy").select("least-loaded").run()
    assert not app.exception
    assert "Missing is not zero" in " ".join(w.value for w in app.warning)
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Overall difference"] == "+3.4 pp"
    assert metrics["95% interval"] == "+1.4 to +5.4 pp" and metrics["Holm p"] == "0.08"
    assert metrics["Independent blocks"] == "4"
    assert len(app.get("plotly_chart")) == 3
    keys = [element.key for element in (*app.selectbox, *app.radio)]
    assert keys and all(str(key).startswith("siting_result_") for key in keys)

    captions = " ".join(c.value for c in app.caption)
    assert "Ingress" not in captions and "execution site" in captions
    assert "all 2 traces pooled" in captions and "Report digest" in captions
    service = _frame(app, "Coverage share")
    assert list(service["Offered"]) == [100, 100]

    app.radio(key="siting_result_stratum").set_value(PERIOD).run()
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Overall difference"] == "+1.0 pp" and metrics["p (unadjusted)"] == "0.04"
    captions = " ".join(c.value for c in app.caption)
    assert "period weekday/AM only \\(1 of 2 traces\\)" in captions
    assert "15 of 30 offered tasks" in captions
    assert list(_frame(app, "Coverage share")["Offered"]) == [30, 30]
    table = _frame(app, "Arrivals at execution site")
    assert "of which forwarded in" in table and "Rejected: site unavailable" in table
    assert not any("Ingress" in column for column in table)
    assert sorted(table["Arrivals at execution site"]) == [0, 0, 20, 20]
    assert any("Limitations" in e.label for e in app.expander)

    app.radio(key="siting_result_stratum").set_value(EVENING).run()
    assert not app.exception
    assert list(_frame(app, "Coverage share")["Offered"]) == [70, 70]
    assert "Sparse support" not in " ".join(w.value for w in app.warning)


def test_render_refuses_bad_reports_without_raw_values(report: dict[str, Any]) -> None:
    app = AppTest.from_function(_page, args=({"format": "x"},), default_timeout=TIMEOUT).run()
    assert not app.exception and "Cannot show these results" in app.error[0].value
    report["site_load"].append(
        {**report["site_load"][0], "site_id": "secret-site-77", "policy": "ingress"}
    )
    app = AppTest.from_function(_page, args=(report,), default_timeout=TIMEOUT).run()
    assert not app.exception
    assert app.error and all("secret-site-77" not in e.value for e in app.error)
