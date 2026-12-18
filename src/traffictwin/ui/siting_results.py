"""Results view of an urban siting v2 report: one site plan compared with the reference.

The view reads a report from ``traffictwin.urban.siting.run_siting`` (format
``traffictwin.urban.report.v2``) and presents it. Every estimate on screen is a report
value. The view only selects rows, converts fractions to percentage points and sums
aggregate counts for descriptive context.

A comparison fixes four things: the candidate plan, the placement rule (the same rule
runs in both plans), the matching condition (load age, uplink variant, outage) and the
estimate (weighted across periods, or one period). An effect is the candidate plan minus
the reference plan on-time fraction for that rule on the same matched workload.

Descriptive counts (offered tasks, support, local and offloaded service, site load and
utilisation) are pooled over the traces of the selected estimate: every trace for the
weighted estimate, and only the traces whose declared context
(``protocol.design.settings.contexts``) is the selected period otherwise. Pooled counts
are plain sums and are never reweighted by the period weights.

Site load counts tasks by *execution site* (the v2 service ledger's target): arrivals
are ``admitted + rejected`` there and ``forwarded_in`` is the subset of arrivals whose
ingress was another site. Counts follow the task's creation time, so tasks finished in
the drain after the study window are included. Utilisation is pooled as busy
unit-seconds within the window divided by declared units × study duration × runs, never
as an average of per-row fractions.

Only aggregate rows and declared plan, site, zone and group identifiers are read. Traces,
vehicles and window identifiers are never shown. Text from the report is escaped before
it reaches Markdown, no HTML is rendered unsafely and no network resource is used.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import streamlit as st

if TYPE_CHECKING:
    import plotly.graph_objects as go

    from traffictwin.ui.urban_map import MapData, Site

__all__ = [
    "FORMAT",
    "Selection",
    "check_report",
    "comparison_map",
    "conditions",
    "condition_label",
    "effect_rows",
    "effect_table",
    "interval_pp",
    "overall_effect",
    "period_traces",
    "plan_names",
    "policies",
    "render_siting_results",
    "service_summary",
    "signed_pp",
    "site_changes",
    "site_load",
    "status_counts",
    "strata",
    "support_summary",
]

Row = dict[str, Any]
Condition = tuple[int, str, bool]

FORMAT = "traffictwin.urban.report.v2"
EVIDENCE = "SIMULATED_EXPLORATORY"
PREFIX = "siting_result_"
WEIGHTED = ""
MAP_RULE = "siting-difference"
OUTSIDE = "outside"
SAME_POSITION_M = 0.5
MAX_PLANS = 4
REFERENCE_COLOUR = "#7f7f7f"
CANDIDATE_COLOUR = "#2166ac"
QUEUE_COLOUR = "#d6604d"
UNAVAILABLE_COLOUR = "#762a83"
ADMITTED_COLOUR = "#4d9221"
_MARKDOWN = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~$:])")


@dataclass(frozen=True)
class Selection:
    """One comparison: candidate plan minus reference plan, rule and condition held fixed."""

    plan: str
    reference: str
    policy: str
    condition: Condition
    stratum: str = WEIGHTED


# -- small helpers -----------------------------------------------------------------------


def _key(name: str) -> str:
    return f"{PREFIX}{name}"


def plain(text: object) -> str:
    """Escape Markdown so report text is shown literally, never as markup."""

    return _MARKDOWN.sub(r"\\\1", str(text)).replace("\n", " ")


def _fraction(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("Effect values must be finite numbers or empty")
    if abs(value) > 1:
        raise ValueError("A difference in on-time fraction must lie between -1 and 1")
    return float(value)


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Aggregate counts must be whole non-negative numbers")
    return value


def _seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("Durations must be finite numbers")
    if value < 0:
        raise ValueError("Durations must not be negative")
    return float(value)


def _list(value: object, what: str) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(row, Mapping) for row in value):
        raise ValueError(f"The report {what} must be a list of objects")
    return value


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _signed(value: float) -> str:
    text = f"{value:+.1f}"
    return "0.0" if text in ("+0.0", "-0.0") else text


def signed_pp(fraction: float | None) -> str:
    """A difference in on-time fraction as signed percentage points, or 'no estimate'."""

    if fraction is None:
        return "no estimate"
    return f"{_signed(fraction * 100)} pp"


def interval_pp(lower: float | None, upper: float | None) -> str:
    if lower is None or upper is None:
        return "not available"
    return f"{_signed(lower * 100)} to {_signed(upper * 100)} pp"


def _p(value: object) -> str:
    if value is None or isinstance(value, bool) or not isinstance(value, int | float):
        return "—"
    return f"{value:.3g}"


def _share(part: float, whole: float) -> float | None:
    return part / whole if whole > 0 else None


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def condition_label(condition: Condition) -> str:
    age, variant, outage = condition
    return f"load age {age} ms, {variant} uplinks, {'with' if outage else 'no'} outage"


def stratum_label(stratum: str) -> str:
    return "Weighted across periods" if stratum == WEIGHTED else f"Period {stratum}"


def _estimate_text(stratum: str) -> str:
    return "weighted across periods" if stratum == WEIGHTED else f"period {stratum}"


def _pool_text(stratum: str) -> str:
    """Short name of the traces pooled for descriptive counts (never 'weighted')."""

    return "all traces pooled" if stratum == WEIGHTED else f"period {stratum} traces"


def _condition(row: Mapping[str, Any]) -> Condition:
    return (row.get("age_ms"), row.get("variant"), row.get("outage"))  # type: ignore[return-value]


# -- report structure --------------------------------------------------------------------


def check_report(report: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` unless ``report`` has the v2 shape this view reads.

    This is a presentation check only; the siting module owns full validation.
    """

    if not isinstance(report, Mapping) or report.get("format") != FORMAT:
        raise ValueError("This view needs an urban siting v2 report")
    protocol = report.get("protocol")
    if not isinstance(protocol, Mapping):
        raise ValueError("The report has no siting protocol")
    names = plan_names(report)
    if not 2 <= len(names) <= MAX_PLANS or len(set(names)) != len(names):
        raise ValueError("The report must compare 2 to 4 distinctly named plans")
    if protocol.get("reference") != names[0]:
        raise ValueError("The first plan must be the reference plan")
    studies = _list(report.get("studies"), "studies")
    if [study.get("plan") for study in studies] != names:
        raise ValueError("The report studies must follow the plan order")
    if not all(isinstance(study.get("report"), Mapping) for study in studies):
        raise ValueError("Each plan needs its own study report")
    for name in ("effects", "service", "site_load"):
        _list(report.get(name), name)


def plan_names(report: Mapping[str, Any]) -> list[str]:
    """Plan names in protocol order; the first is the reference."""

    plans = _list(_mapping(report.get("protocol")).get("plans"), "plans")
    names = [plan.get("plan") for plan in plans]
    if not all(isinstance(name, str) and name for name in names):
        raise ValueError("Every plan needs a name")
    return [str(name) for name in names]


def study(report: Mapping[str, Any], plan: str) -> Mapping[str, Any]:
    """The v1 report of one plan."""

    for item in _list(report.get("studies"), "studies"):
        if item.get("plan") == plan:
            return _mapping(item.get("report"))
    raise ValueError("The report has no study for the selected plan")


def _settings(report: Mapping[str, Any], plan: str) -> Mapping[str, Any]:
    protocol = _mapping(study(report, plan).get("protocol"))
    return _mapping(_mapping(protocol.get("design")).get("settings"))


def _contexts(report: Mapping[str, Any], plan: str) -> list[str]:
    """The declared period (``day_type/period``) of each trace, in trace order."""

    periods = []
    for context in _list(_settings(report, plan).get("contexts"), "trace contexts"):
        day, period = context.get("day_type"), context.get("period")
        if not (isinstance(day, str) and day and isinstance(period, str) and period):
            raise ValueError("Every trace context needs a day type and a period")
        periods.append(f"{day}/{period}")
    return periods


def period_traces(report: Mapping[str, Any], plan: str, stratum: str) -> frozenset[int] | None:
    """Trace numbers (1-based) of ``plan`` in period ``stratum``; ``None`` means every trace.

    The weighted estimate uses every trace. A named period uses the traces whose declared
    context in ``protocol.design.settings.contexts`` has that period. Raises
    ``ValueError`` when the report declares no trace for the period.
    """

    if stratum == WEIGHTED:
        return None
    traces = frozenset(
        index for index, name in enumerate(_contexts(report, plan), start=1) if name == stratum
    )
    if not traces:
        raise ValueError("The report declares no trace for the selected period")
    return traces


def _in(row: Mapping[str, Any], traces: frozenset[int] | None) -> bool:
    return traces is None or row.get("trace") in traces


def scope_text(report: Mapping[str, Any], plan: str, stratum: str) -> str:
    """Which traces the descriptive counts of ``plan`` pool, in words."""

    total = len(_contexts(report, plan))
    traces = period_traces(report, plan, stratum)
    if traces is None:
        return f"all {total} traces pooled (plain sums, not reweighted by period)"
    return f"period {stratum} only ({len(traces)} of {total} traces)"


def _plan_rows(report: Mapping[str, Any], plan: str) -> list[Mapping[str, Any]]:
    return [
        row
        for row in _list(report.get("effects"), "effects")
        if row.get("plan") == plan and row.get("reference") != plan
    ]


def policies(report: Mapping[str, Any], plan: str) -> list[str]:
    """Rules with effect rows for ``plan``, sorted."""

    return sorted({str(row.get("policy")) for row in _plan_rows(report, plan)})


def conditions(report: Mapping[str, Any], plan: str, policy: str) -> list[Condition]:
    found = {_condition(row) for row in _plan_rows(report, plan) if row.get("policy") == policy}
    return sorted(found, key=lambda item: (item[0], str(item[1]), bool(item[2])))


def strata(report: Mapping[str, Any], selection: Selection) -> list[str]:
    """Weighted first (``""``), then named periods present for the selection."""

    found = {
        str(row.get("stratum", ""))
        for row in _plan_rows(report, selection.plan)
        if row.get("policy") == selection.policy and _condition(row) == selection.condition
    }
    return sorted(found, key=lambda name: (name != WEIGHTED, name))


def effect_rows(report: Mapping[str, Any], selection: Selection, scope: str) -> list[Row]:
    """Effect rows of one scope that match every part of ``selection``."""

    rows = []
    for row in _plan_rows(report, selection.plan):
        if (
            row.get("scope") == scope
            and row.get("reference") == selection.reference
            and row.get("policy") == selection.policy
            and _condition(row) == selection.condition
            and row.get("stratum", "") == selection.stratum
        ):
            rows.append(dict(row))
    return rows


def overall_effect(report: Mapping[str, Any], selection: Selection) -> Row | None:
    rows = effect_rows(report, selection, "overall")
    if len(rows) > 1:
        raise ValueError("The report repeats an overall effect")
    return rows[0] if rows else None


def statuses(report: Mapping[str, Any], plan: str) -> dict[str, str]:
    meanings = _mapping(_mapping(study(report, plan).get("method")).get("statuses"))
    return {str(name): str(text) for name, text in meanings.items()}


def status_counts(report: Mapping[str, Any], selection: Selection) -> list[Row]:
    """Rows per status across every scope of the selection, with meanings."""

    counts: dict[str, int] = {}
    for scope in ("overall", "zone", "group"):
        for row in effect_rows(report, selection, scope):
            name = str(row.get("status", ""))
            counts[name] = counts.get(name, 0) + 1
    meanings = statuses(report, selection.plan)
    return [
        {"Status": name, "Rows": count, "Meaning": meanings.get(name, "")}
        for name, count in sorted(counts.items())
    ]


# -- descriptive counts ------------------------------------------------------------------


def _matches(row: Mapping[str, Any], policy: str, condition: Condition) -> bool:
    return row.get("policy") == policy and _condition(row) == condition


def run_totals(
    report: Mapping[str, Any],
    plan: str,
    policy: str,
    condition: Condition,
    stratum: str = WEIGHTED,
) -> Row:
    """Runs, offered and on-time tasks of one plan, rule and condition, summed over runs.

    Only runs of traces in ``stratum`` count (every trace for the weighted estimate).
    """

    traces = period_traces(report, plan, stratum)
    runs = [
        row
        for row in _list(study(report, plan).get("runs"), "runs")
        if _matches(row, policy, condition) and _in(row, traces)
    ]
    offered = sum(_count(row.get("offered")) for row in runs)
    on_time = sum(_count(row.get("on_time")) for row in runs)
    return {"runs": len(runs), "offered": offered, "on_time": on_time}


def zone_offered(
    report: Mapping[str, Any],
    plan: str,
    policy: str,
    condition: Condition,
    stratum: str = WEIGHTED,
) -> dict[str, int]:
    """Offered tasks per creation zone summed over runs and bins of ``stratum`` traces."""

    traces = period_traces(report, plan, stratum)
    totals: dict[str, int] = {}
    for row in _list(study(report, plan).get("cells"), "cells"):
        if _matches(row, policy, condition) and _in(row, traces):
            zone = str(row.get("zone_id"))
            totals[zone] = totals.get(zone, 0) + _count(row.get("offered"))
    return totals


def zone_groups(report: Mapping[str, Any]) -> dict[tuple[str, str], list[str]]:
    """Member zones of each (group set, group), from the frozen protocol."""

    members: dict[tuple[str, str], list[str]] = {}
    for row in _list(_mapping(report.get("protocol")).get("groups"), "groups"):
        key = (str(row.get("group_set")), str(row.get("group")))
        members.setdefault(key, []).append(str(row.get("zone_id")))
    return {key: sorted(zones) for key, zones in sorted(members.items())}


def support_summary(
    report: Mapping[str, Any], stratum: str = WEIGHTED
) -> dict[tuple[str, str], Row]:
    """Per (plan, zone): bins, low-support bins, spans and covered share of span time.

    Only support rows of traces in ``stratum`` count (every trace for the weighted
    estimate).
    """

    traces = {plan: period_traces(report, plan, stratum) for plan in plan_names(report)}
    summary: dict[tuple[str, str], Row] = {}
    for row in _list(_mapping(report.get("protocol")).get("support"), "support"):
        plan = str(row.get("plan"))
        if plan not in traces:
            raise ValueError("A support row names an unknown plan")
        if not _in(row, traces[plan]):
            continue
        key = (plan, str(row.get("zone_id")))
        entry = summary.setdefault(
            key, {"bins": 0, "low_support": 0, "spans": 0, "span_s": 0.0, "covered_s": 0.0}
        )
        entry["bins"] += 1
        entry["low_support"] += row.get("low_support") is True
        entry["spans"] += _count(row.get("spans"))
        entry["span_s"] += _seconds(row.get("span_s"))
        entry["covered_s"] += _seconds(row.get("covered_s"))
    for entry in summary.values():
        entry["coverage_share"] = _share(entry["covered_s"], entry["span_s"])
    return summary


def _plan_support(summary: Mapping[tuple[str, str], Row], plan: str) -> Row:
    rows = [entry for (name, _), entry in summary.items() if name == plan]
    span = math.fsum(entry["span_s"] for entry in rows)
    return {
        "bins": sum(entry["bins"] for entry in rows),
        "low_support": sum(entry["low_support"] for entry in rows),
        "coverage_share": _share(math.fsum(entry["covered_s"] for entry in rows), span),
    }


def effect_table(report: Mapping[str, Any], selection: Selection, scope: str) -> list[Row]:
    """Readable zone or group rows with Holm values and descriptive offered counts.

    Offered and low-support counts are pooled over runs of the selected rule and
    condition in each plan, for the traces of the selected estimate. Holm values are the
    report's; period rows are unadjusted and show '—'.
    """

    reference, candidate = selection.reference, selection.plan
    offered = {
        plan: zone_offered(report, plan, selection.policy, selection.condition, selection.stratum)
        for plan in (reference, candidate)
    }
    support = support_summary(report, selection.stratum)
    members = zone_groups(report)
    table = []
    for row in effect_rows(report, selection, scope):
        if scope == "group":
            key = (str(row.get("group_set")), str(row.get("group")))
            zones = members.get(key, [])
            label = {"Group set": key[0], "Group": key[1], "Zones": len(zones)}
        else:
            zones = [str(row.get("zone_id"))]
            label = {"Zone": zones[0]}
        mean = _fraction(row.get("mean"))
        lower, upper = _fraction(row.get("lower")), _fraction(row.get("upper"))
        low = {
            plan: sum(support.get((plan, zone), {}).get("low_support", 0) for zone in zones)
            for plan in (reference, candidate)
        }
        table.append(
            {
                **label,
                "Difference": signed_pp(mean),
                "95% interval": interval_pp(lower, upper),
                "Blocks": row.get("n_units"),
                "Status": str(row.get("status", "")),
                "p": _p(row.get("p_value")),
                "Holm p": _p(row.get("holm_p_value")),
                f"Offered ({reference})": sum(offered[reference].get(z, 0) for z in zones),
                f"Offered ({candidate})": sum(offered[candidate].get(z, 0) for z in zones),
                f"Low-support bins ({reference})": low[reference],
                f"Low-support bins ({candidate})": low[candidate],
            }
        )
    if scope == "group":
        table.sort(key=lambda item: (item["Group set"], item["Group"]))
    else:
        table.sort(key=lambda item: (item["Zone"] == OUTSIDE, item["Zone"]))
    return table


# -- service and sites -------------------------------------------------------------------


def _sites(report: Mapping[str, Any], plan: str) -> dict[str, Mapping[str, Any]]:
    protocol = _mapping(study(report, plan).get("protocol"))
    features = _list(_mapping(protocol.get("sites_geojson")).get("features"), "sites")
    sites = {}
    for feature in features:
        properties = _mapping(feature.get("properties"))
        sites[str(properties.get("site_id", ""))] = properties
    return sites


def _position(site: Mapping[str, Any]) -> tuple[float, float] | None:
    x, y = site.get("x_m"), site.get("y_m")
    if all(isinstance(v, int | float) and not isinstance(v, bool) for v in (x, y)):
        return float(x), float(y)  # type: ignore[arg-type]
    return None


def site_changes(report: Mapping[str, Any], reference: str, plan: str) -> dict[str, str]:
    """Per site: ``kept``, ``moved``, ``added`` (candidate only) or ``removed``."""

    old, new = _sites(report, reference), _sites(report, plan)
    changes = {}
    for site in sorted(set(old) | set(new)):
        if site not in new:
            changes[site] = "removed"
        elif site not in old:
            changes[site] = "added"
        else:
            a, b = _position(old[site]), _position(new[site])
            same = a is not None and b is not None and math.dist(a, b) <= SAME_POSITION_M
            changes[site] = "kept" if same else "moved"
    return changes


LOAD_FIELDS = (
    "arrivals",
    "admitted",
    "rejected_queue_full",
    "rejected_unavailable",
    "forwarded_in",
    "compute_completed",
    "on_time",
)


def site_load(report: Mapping[str, Any], selection: Selection) -> list[Row]:
    """Per execution site and plan: summed lifecycle counts and pooled utilisation.

    Counts are by execution site: ``arrivals`` = ``admitted`` + ``rejected`` there, and
    ``forwarded_in`` is the subset of arrivals whose ingress was another site. Only rows
    of traces in ``selection.stratum`` count (every trace for the weighted estimate).
    Utilisation is busy unit-seconds over declared units × study duration × runs of
    those traces. A site absent from a plan has no row for that plan.
    """

    changes = site_changes(report, selection.reference, selection.plan)
    rows: list[Row] = []
    for plan in (selection.reference, selection.plan):
        sites = _sites(report, plan)
        duration = _settings(report, plan).get("duration_s")
        traces = period_traces(report, plan, selection.stratum)
        runs = run_totals(report, plan, selection.policy, selection.condition, selection.stratum)[
            "runs"
        ]
        sums: dict[str, Row] = {
            site: dict.fromkeys(LOAD_FIELDS, 0) | {"busy_unit_s": 0.0} for site in sites
        }
        for row in _list(report.get("site_load"), "site_load"):
            if (
                row.get("plan") != plan
                or not _matches(row, selection.policy, selection.condition)
                or not _in(row, traces)
            ):
                continue
            site = str(row.get("site_id"))
            if site not in sums:
                raise ValueError("A site load row names a site outside its plan")
            for field in LOAD_FIELDS:
                sums[site][field] += _count(row.get(field))
            sums[site]["busy_unit_s"] += _seconds(row.get("busy_unit_s"))
        for site, total in sorted(sums.items()):
            units = sites[site].get("units")
            capacity = (
                units * duration * runs
                if isinstance(units, int) and isinstance(duration, int) and units > 0
                else 0
            )
            rows.append(
                {
                    "site_id": site,
                    "plan": plan,
                    "change": changes[site],
                    **total,
                    "rejected": total["rejected_queue_full"] + total["rejected_unavailable"],
                    "capacity_unit_s": capacity,
                    "utilisation": _share(total["busy_unit_s"], capacity),
                }
            )
    return rows


SERVICE_FIELDS = ("offered_local", "local_on_time", "offered_v2i", "channel_busy", "in_flight")


def service_summary(report: Mapping[str, Any], selection: Selection) -> list[Row]:
    """Per plan: offered, local and offloaded tasks and coverage share, summed over runs.

    Only runs of traces in ``selection.stratum`` count (every trace for the weighted
    estimate); sums are never reweighted by period.
    """

    support = support_summary(report, selection.stratum)
    rows = []
    for plan in (selection.reference, selection.plan):
        traces = period_traces(report, plan, selection.stratum)
        totals = run_totals(report, plan, selection.policy, selection.condition, selection.stratum)
        sums = dict.fromkeys(SERVICE_FIELDS, 0)
        for row in _list(report.get("service"), "service"):
            if (
                row.get("plan") == plan
                and _matches(row, selection.policy, selection.condition)
                and _in(row, traces)
            ):
                for field in SERVICE_FIELDS:
                    sums[field] += _count(row.get(field))
        offered = totals["offered"]
        rows.append(
            {
                "Plan": plan,
                "Runs": totals["runs"],
                "Offered": offered,
                "On-time share": _percent(_share(totals["on_time"], offered)),
                "Local": sums["offered_local"],
                "Local on-time share": _percent(
                    _share(sums["local_on_time"], sums["offered_local"])
                ),
                "Offloaded (V2I)": sums["offered_v2i"],
                "Offloaded share": _percent(_share(sums["offered_v2i"], offered)),
                "Channel busy": sums["channel_busy"],
                "Not delivered (in flight)": sums["in_flight"],
                "Coverage share": _percent(_plan_support(support, plan)["coverage_share"]),
            }
        )
    return rows


# -- figures -----------------------------------------------------------------------------


def load_figure(rows: Sequence[Row], scope: str = "all traces pooled") -> go.Figure:
    """Arrivals at each execution site, stacked as admitted and rejected by cause.

    Plans are side by side. Hover shows the arrivals and how many were forwarded in
    from another ingress site. ``scope`` names the pooled traces in the title.
    """

    import plotly.graph_objects as go

    x = [
        [html.escape(str(r["site_id"])) for r in rows],
        [html.escape(str(r["plan"])) for r in rows],
    ]
    figure = go.Figure()
    for field, name, colour in (
        ("admitted", "Admitted", ADMITTED_COLOUR),
        ("rejected_queue_full", "Rejected: waiting room full", QUEUE_COLOUR),
        ("rejected_unavailable", "Rejected: site unavailable", UNAVAILABLE_COLOUR),
    ):
        figure.add_trace(
            go.Bar(
                x=x,
                y=[row[field] for row in rows],
                name=name,
                marker_color=colour,
                customdata=[[row["arrivals"], row["forwarded_in"]] for row in rows],
                hovertemplate=(
                    "Execution site %{x[0]}, plan %{x[1]}<br>"
                    f"{name}: %{{y}} of %{{customdata[0]}} arrivals<br>"
                    "Forwarded in from another ingress: %{customdata[1]}<extra></extra>"
                ),
            )
        )
    figure.update_layout(
        barmode="stack",
        template="plotly_white",
        height=320,
        margin={"l": 10, "r": 10, "t": 40, "b": 10},
        title={
            "text": html.escape(
                f"Tasks arriving at each execution site: admitted or rejected ({scope})"
            ),
            "font": {"size": 14},
        },
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.0, "x": 0},
        yaxis_title="Tasks (count, summed over runs)",
        xaxis_title="Execution site / plan",
    )
    return figure


def utilisation_figure(
    rows: Sequence[Row], reference: str, scope: str = "all traces pooled"
) -> go.Figure:
    """Pooled busy share of declared compute capacity per site, one bar per plan."""

    import plotly.graph_objects as go

    figure = go.Figure()
    for plan in dict.fromkeys(str(row["plan"]) for row in rows):
        chosen = [row for row in rows if row["plan"] == plan and row["utilisation"] is not None]
        figure.add_trace(
            go.Bar(
                x=[html.escape(str(row["site_id"])) for row in chosen],
                y=[row["utilisation"] * 100 for row in chosen],
                name=html.escape(f"Plan {plan}"),
                marker_color=REFERENCE_COLOUR if plan == reference else CANDIDATE_COLOUR,
                hovertemplate=html.escape(f"Plan {plan}")
                + ", site %{x}: %{y:.1f}% of compute capacity busy<extra></extra>",
            )
        )
    figure.update_layout(
        barmode="group",
        template="plotly_white",
        height=280,
        margin={"l": 10, "r": 10, "t": 40, "b": 10},
        title={
            "text": html.escape(f"Compute utilisation: busy ÷ (units × duration × runs) ({scope})"),
            "font": {"size": 14},
        },
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.0, "x": 0},
        xaxis_title="Execution site",
        yaxis={"title": "Busy share of capacity (%)", "rangemode": "tozero"},
    )
    return figure


def _map_view(report: Mapping[str, Any], selection: Selection, sites_plan: str) -> Row:
    """A v1-shaped view so :func:`urban_map.build_map` draws the selected zone rows."""

    candidate = study(report, selection.plan)
    protocol = _mapping(candidate.get("protocol"))
    sites = _mapping(study(report, sites_plan).get("protocol")).get("sites_geojson")
    rows = [
        {
            **row,
            "scope": "zone",
            "stratum": "",
            "policy": MAP_RULE,
        }
        for row in effect_rows(report, selection, "zone")
    ]
    return {
        "protocol": {"epsg": protocol.get("epsg"), "sites_geojson": sites},
        "zones_geojson": candidate.get("zones_geojson"),
        "effects": rows,
        "baseline": selection.reference,
        "method": {"statuses": statuses(report, selection.plan)},
    }


def _site_trace(
    sites: Sequence[Site],
    name: str,
    symbol: str,
    colour: str,
    note: str,
    loads: Mapping[str, str] | None = None,
) -> go.Scatter:
    import plotly.graph_objects as go

    return go.Scatter(
        x=[site.x_m for site in sites],
        y=[site.y_m for site in sites],
        mode="markers",
        marker={
            "symbol": symbol,
            "size": 12,
            "color": colour,
            "line": {"color": "white", "width": 1},
        },
        hovertext=[
            f"<b>Site {html.escape(site.site_id)}</b><br>{html.escape(note)}"
            + (loads or {}).get(site.site_id, "")
            for site in sites
        ],
        hoverinfo="text",
        name=html.escape(name),
    )


def _place(site: Site) -> tuple[str, int, int]:
    """Site identity and position to within :data:`SAME_POSITION_M` metres."""

    return site.site_id, round(site.x_m / SAME_POSITION_M), round(site.y_m / SAME_POSITION_M)


def _site_notes(report: Mapping[str, Any], selection: Selection) -> dict[str, str]:
    """Per site: one hover line per plan with execution-site load for the selection."""

    notes: dict[str, str] = {}
    for row in site_load(report, selection):
        notes[row["site_id"]] = notes.get(row["site_id"], "") + html.escape(
            f"Plan {row['plan']}: {row['arrivals']:,} arrivals executed here "
            f"({row['forwarded_in']:,} forwarded in), {row['admitted']:,} admitted, "
            f"{row['rejected']:,} rejected, {_percent(row['utilisation'])} busy"
        ).join(("<br>", ""))
    return notes


def comparison_map(
    report: Mapping[str, Any], selection: Selection
) -> tuple[go.Figure, MapData] | None:
    """Zone map of candidate minus reference for the fixed rule, with both plans' sites.

    Zone colours are the selected estimate (weighted or one period). Site hover shows
    execution-site load of each plan pooled over the same traces. Returns ``None`` when
    the candidate study has no zone geometry. Raises ``ValueError`` for malformed rows or
    geometry.
    """

    from traffictwin.ui.urban_map import build_map, map_figure

    condition = selection.condition
    data = build_map(_map_view(report, selection, selection.plan), condition, MAP_RULE)
    old = build_map(_map_view(report, selection, selection.reference), condition, MAP_RULE)
    if data is None or old is None:
        return None
    estimate = _estimate_text(selection.stratum)
    data = replace(
        data,
        rule=f"Plan {selection.plan}",
        baseline=f"plan {selection.reference} (rule {selection.policy} in both, {estimate})",
    )
    figure = map_figure(data)
    figure.data = tuple(trace for trace in figure.data if trace.name != "Roadside site")
    if selection.stratum != WEIGHTED:
        for trace in figure.data:
            for field in ("text", "hovertext"):
                value = getattr(trace, field, None)
                if isinstance(value, str):
                    value = value.replace("no weighted row", "no row for this period")
                elif isinstance(value, tuple | list):
                    value = [
                        v.replace("no weighted row", "no row for this period")
                        if isinstance(v, str)
                        else v
                        for v in value
                    ]
                else:
                    continue
                trace[field] = value
    notes = _site_notes(report, selection)
    before = {_place(site) for site in old.sites}
    after = {_place(site) for site in data.sites}
    groups = (
        ([s for s in data.sites if _place(s) in before], "Site in both plans", "triangle-up",
         "#111111", "In both plans"),
        ([s for s in data.sites if _place(s) not in before], f"Only in plan {selection.plan}",
         "star", CANDIDATE_COLOUR, f"Only in plan {selection.plan} (added or moved)"),
        ([s for s in old.sites if _place(s) not in after], f"Only in plan {selection.reference}",
         "x-open", "#b2182b", f"Only in reference plan {selection.reference} (removed or moved)"),
    )  # fmt: skip
    for sites, name, symbol, colour, note in groups:
        if sites:
            figure.add_trace(_site_trace(sites, name, symbol, colour, note, notes))
    figure.update_layout(
        title={
            "text": html.escape(
                f"Plan {selection.plan} minus plan {selection.reference}, rule "
                f"{selection.policy} held fixed, {estimate} (pp)"
            ),
            "font": {"size": 14},
        }
    )
    return figure, data


# -- Streamlit ---------------------------------------------------------------------------


def _choose(report: Mapping[str, Any]) -> Selection | None:
    names = plan_names(report)
    pairwise = _mapping(report.get("protocol")).get("pairwise") is True
    columns = st.columns(4 if pairwise else 3)
    left, middle, right = columns[0], columns[-2], columns[-1]
    plan = str(
        left.selectbox(
            "Site plan",
            names[1:],
            key=_key("plan"),
            help="An estimate is the selected plan minus its comparator.",
        )
    )
    reference = names[0]
    if pairwise:
        earlier = names[: names.index(plan)]
        key = _key("reference")
        if key in st.session_state and st.session_state[key] not in earlier:
            del st.session_state[key]
        reference = str(
            columns[1].selectbox(
                "Compared with",
                earlier,
                key=key,
                help="Each pair appears once, with the earlier plan as the comparator.",
            )
        )
    rules = policies(report, plan)
    if not rules:
        st.warning("The report has no effect rows for this plan.")
        return None
    policy = str(
        middle.selectbox(
            "Placement rule (the same in both plans)",
            rules,
            key=_key("policy"),
            help="The rule is held fixed, so the difference comes from the sites alone.",
        )
    )
    options = conditions(report, plan, policy)
    condition = right.selectbox(
        "Matching condition", options, format_func=condition_label, key=_key("condition")
    )
    if condition is None:
        return None
    base = Selection(plan, reference, policy, condition)
    stratum = st.radio(
        "Estimate",
        strata(report, base),
        format_func=stratum_label,
        key=_key("stratum"),
        horizontal=True,
        help="A period shows that period's estimate, and every count, support, service and "
        "site load figure below uses only that period's traces. The weighted estimate "
        "combines periods by the declared weights; counts below then pool all traces "
        "without reweighting.",
    )
    return replace(base, stratum=str(stratum or WEIGHTED))


def _warnings(report: Mapping[str, Any]) -> None:
    evidence = str(report.get("evidence", ""))
    st.warning(
        f"Evidence {plain(evidence)}. These exploratory simulations hold the journeys "
        "fixed. The estimates are not causal effects or citywide forecasts. "
        "Check coverage, support and denominators below.",
        icon=":material/science:",
    )
    if evidence != EVIDENCE:
        st.error(f"Unexpected evidence label; expected {EVIDENCE}.", icon=":material/block:")


def _headline(report: Mapping[str, Any], selection: Selection) -> None:
    row = overall_effect(report, selection)
    mean = None if row is None else _fraction(row.get("mean"))
    status = "no row" if row is None else str(row.get("status", ""))
    first, second, third, fourth = st.columns(4)
    first.metric(
        "Overall difference",
        signed_pp(mean),
        help="Candidate minus reference on-time fraction × 100, percentage points.",
    )
    if row is not None:
        second.metric(
            "95% interval", interval_pp(_fraction(row.get("lower")), _fraction(row.get("upper")))
        )
        third.metric("Independent blocks", str(row.get("n_units", "—")))
        fourth.metric(
            "Holm p" if selection.stratum == WEIGHTED else "p (unadjusted)",
            _p(row.get("holm_p_value") if selection.stratum == WEIGHTED else row.get("p_value")),
        )
    meaning = statuses(report, selection.plan).get(status, "")
    st.caption(plain(f"Status {status}" + (f": {meaning}" if meaning else "")))
    parts = []
    for plan in (selection.reference, selection.plan):
        totals = run_totals(report, plan, selection.policy, selection.condition, selection.stratum)
        share = _percent(_share(totals["on_time"], totals["offered"]))
        parts.append(
            f"plan {plan}: {totals['on_time']:,} of {totals['offered']:,} offered tasks on "
            f"time ({share}) over {totals['runs']} runs"
        )
    scope = scope_text(report, selection.plan, selection.stratum)
    st.caption(plain(f"Descriptive counts, not the estimate, {scope}: " + "; ".join(parts) + "."))


def _resolution(report: Mapping[str, Any], selection: Selection) -> None:
    protocol = _mapping(report.get("protocol"))
    resolution = _mapping(protocol.get("resolution"))
    blocks = resolution.get("n_blocks", "—")
    complete = resolution.get("complete_blocks")
    min_p = resolution.get("min_p")
    text = (
        f"Weighted comparison across {blocks} independent blocks"
        + ("" if complete is not False else ", not every block covers every period")
        + f". Method used for the design is {resolution.get('method', '—')}"
        + ("" if min_p is None else f". The p-value floor is {_p(min_p)}")
        + "."
    )
    st.caption(plain(text))
    if resolution.get("note"):
        st.caption(plain(resolution["note"]))
    support = support_summary(report, selection.stratum)
    sparse = []
    for plan in (selection.reference, selection.plan):
        totals = _plan_support(support, plan)
        if totals["low_support"]:
            sparse.append(
                f"{totals['low_support']} of {totals['bins']} zone-time bins in plan {plan}"
            )
    if sparse:
        st.warning(
            plain(
                f"Sparse support (fewer than {protocol.get('min_spans', '—')} vehicle spans), "
                f"{_pool_text(selection.stratum)}: "
                + "; ".join(sparse)
                + ". Check the counts before drawing conclusions. Small counts can still "
                "reveal individual movements."
            ),
            icon=":material/grain:",
        )
    missing = [
        row for row in status_counts(report, selection) if row["Status"] == "zero_denominator"
    ]
    if missing:
        st.warning(
            f"{missing[0]['Rows']} effect row(s) have no estimate because a paired run offered "
            "no tasks there. Missing is not zero.",
            icon=":material/help:",
        )
    with st.expander("Statuses and test families"):
        st.dataframe(status_counts(report, selection), hide_index=True, key=_key("statuses"))
        families = _list(resolution.get("families"), "families")
        if families:
            st.dataframe(
                [{str(k): str(v) for k, v in item.items()} for item in families],
                hide_index=True,
                key=_key("families"),
            )
        st.caption(
            "Holm adjustment is the report's own, per declared family. Period rows are unadjusted."
        )


def _zone_map(report: Mapping[str, Any], selection: Selection) -> None:
    try:
        result = comparison_map(report, selection)
    except ValueError as error:
        st.warning(f"The zone map is unavailable: {plain(error)}", icon=":material/map:")
        return
    if result is None:
        st.info("The study has no zone geometry, so no map is drawn.")
        return
    figure, data = result
    st.plotly_chart(
        figure,
        width="stretch",
        key=_key("map"),
        config={"displaylogo": False, "scrollZoom": False},
    )
    outside = data.outside
    outside_text = (
        "no row"
        if outside is None
        else f"{signed_pp(None if outside.difference_pp is None else outside.difference_pp / 100)}"
        f", status {outside.status}"
    )
    st.caption(
        plain(
            f"Colour is plan {selection.plan} minus plan {selection.reference} on-time fraction "
            f"× 100 in percentage points, {_estimate_text(selection.stratum)}, with rule "
            f"{selection.policy} in both plans. Blue is higher in the candidate, red lower. "
            "Hatched zones have no estimate, which is not zero. Triangles are sites in both "
            "plans, stars sites only in the candidate and crosses sites only in the reference. "
            "Site hover shows each plan's execution-site load, "
            f"{scope_text(report, selection.plan, selection.stratum)}. Tasks created outside "
            f"every zone (not drawn): {outside_text}."
        )
    )


def _breakdown(report: Mapping[str, Any], selection: Selection) -> None:
    groups = effect_table(report, selection, "group")
    zones = effect_table(report, selection, "zone")
    if groups:
        st.markdown("**By zone group**")
        st.dataframe(groups, hide_index=True, key=_key("groups"))
    with st.expander(f"By zone ({len(zones)} rows)"):
        st.dataframe(zones, hide_index=True, key=_key("zones"))
    st.caption(
        plain(
            "Offered and low-support counts are descriptive, pooled over runs of the selected "
            f"rule and condition, {scope_text(report, selection.plan, selection.stratum)}. "
            "They are not effect estimates."
        )
    )


def _service(report: Mapping[str, Any], selection: Selection) -> None:
    scope = scope_text(report, selection.plan, selection.stratum)
    st.markdown("**Load at each execution site**")
    st.caption(plain(f"Counts are summed over runs, {scope}."))
    rows = site_load(report, selection)
    if not any(row["arrivals"] or row["compute_completed"] for row in rows):
        st.info("The report has no site load rows for this selection.")
    else:
        st.plotly_chart(
            load_figure(rows, _pool_text(selection.stratum)),
            width="stretch",
            key=_key("load_chart"),
            config={"displaylogo": False, "scrollZoom": False},
        )
        st.plotly_chart(
            utilisation_figure(rows, selection.reference, _pool_text(selection.stratum)),
            width="stretch",
            key=_key("util_chart"),
            config={"displaylogo": False, "scrollZoom": False},
        )
        busiest = max(rows, key=lambda row: (row["rejected"], row["site_id"]))
        if busiest["rejected"]:
            st.caption(
                plain(
                    f"Most rejections: execution site {busiest['site_id']} in plan "
                    f"{busiest['plan']} "
                    f"({busiest['rejected_queue_full']} waiting room full, "
                    f"{busiest['rejected_unavailable']} site unavailable)."
                )
            )
    st.caption(
        "Every count is by execution site, the site the placement rule chose to run the "
        "task. Arrivals = admitted + rejected there; forwarded in is the part of those "
        "arrivals whose ingress was another site, not an extra count. Tasks are counted by "
        "their creation time in the study window, including any finished in the drain "
        "after it. Utilisation counts busy time inside the window only: busy unit-seconds "
        "÷ (declared units × duration × runs). Sites marked added or removed exist in one "
        "plan only."
    )
    with st.expander("Site lifecycle table"):
        st.dataframe(
            [
                {
                    "Site": row["site_id"],
                    "Plan": row["plan"],
                    "Change": row["change"],
                    "Arrivals at execution site": row["arrivals"],
                    "of which forwarded in": row["forwarded_in"],
                    "Admitted": row["admitted"],
                    "Rejected: waiting room full": row["rejected_queue_full"],
                    "Rejected: site unavailable": row["rejected_unavailable"],
                    "Executed (compute completed)": row["compute_completed"],
                    "On time (executed here)": row["on_time"],
                    "Busy unit-seconds": round(row["busy_unit_s"], 3),
                    "Capacity unit-seconds": row["capacity_unit_s"],
                    "Utilisation": _percent(row["utilisation"]),
                }
                for row in rows
            ],
            hide_index=True,
            key=_key("site_table"),
        )
    st.markdown("**Local and offloaded tasks**")
    st.dataframe(service_summary(report, selection), hide_index=True, key=_key("service"))
    st.caption(
        plain(
            f"Summed over runs, {scope}. Offloaded share = V2I offers ÷ all offered tasks. "
            "Channel busy offers never reached a site. Not delivered (in flight) are V2I "
            "tasks that had no execution site yet, or were forwarded and had not arrived, "
            "when the run ended; they are neither admitted nor rejected. Coverage share = "
            "vehicle time within site coverage ÷ observed vehicle time, from the frozen "
            "support table."
        )
    )


def _rules(report: Mapping[str, Any]) -> None:
    with st.expander("Rule comparisons within each plan"):
        st.caption(
            "This table uses the weighted estimate across all periods and all conditions. "
            "Each comparison changes the placement rule within one plan."
        )
        for plan in plan_names(report):
            item = study(report, plan)
            rows = [
                {
                    "Rule": row.get("policy"),
                    "Condition": condition_label(_condition(row)),
                    "Rule minus baseline": signed_pp(_fraction(row.get("mean"))),
                    "95% interval": interval_pp(
                        _fraction(row.get("lower")), _fraction(row.get("upper"))
                    ),
                    "Status": row.get("status"),
                    "Holm p": _p(row.get("holm_p_value")),
                }
                for row in _list(item.get("effects"), "effects")
                if row.get("scope") == "overall" and row.get("stratum") == ""
            ]
            st.markdown(plain(f"Plan {plan}, baseline rule {item.get('baseline', '—')}"))
            st.dataframe(rows, hide_index=True, key=_key(f"rules_{plan_names(report).index(plan)}"))


def render_siting_results(report: dict[str, Any]) -> None:
    """Render a v2 siting report: plan difference, map, groups, sites and service."""

    try:
        check_report(report)
    except ValueError as error:
        st.error(f"Cannot show these results: {plain(error)}", icon=":material/block:")
        return
    _warnings(report)
    st.caption(plain(f"Report digest {report.get('report_sha256', '')}"))
    try:
        selection = _choose(report)
        if selection is None:
            return
        _headline(report, selection)
        _resolution(report, selection)
        _zone_map(report, selection)
        _breakdown(report, selection)
        st.divider()
        _service(report, selection)
        _rules(report)
    except ValueError as error:
        st.error(f"Cannot show these results: {plain(error)}", icon=":material/block:")
    with st.expander("Limitations"):
        st.text(str(report.get("limitations", "")))
