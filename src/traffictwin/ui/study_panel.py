"""Trace study view of the Benchmarks page.

A trace study repeats a placement comparison on several independently generated
mobility traces of the synthetic street grid, at several ages of load information.
The view builds a ``StudyPlan``, shows what it will cost, freezes it, runs it only on
request and presents the report returned by ``traffictwin.env.study``. Every statistic
on screen is read from that report. The view adds layout, labels and plan arithmetic.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots
from pydantic import ValidationError

from traffictwin.env.model import EXTENDED_LIMITATIONS, Outage
from traffictwin.env.policies import PLACEMENTS
from traffictwin.env.study import FrozenStudy, StudyPlan, freeze_study, run_study, study_markdown
from traffictwin.env.study_cli import runs_csv
from traffictwin.ui.study_policy import PolicyInputs, policy_inputs, show_holdout

Report = dict[str, Any]
Row = dict[str, Any]

PREFIX = "trace_study_"
FROZEN_KEY = f"{PREFIX}frozen"
OUTCOME_KEY = f"{PREFIX}outcome"
# Design values outlive a switch to the single-trace view and a visit to another page,
# as the frozen plan and the latest report already do.
KEEP = "session"

PLACEMENT_RULES = ("ingress", "least-loaded", "power-of-two", "random")
LEARNED = "learned"
UPLINK_MODELS = {
    "independent": "Independent uplinks",
    "shared": "Shared uplinks",
    "fixed-rate": "Fixed-rate uplinks",
    "fixed-shared": "Fixed-rate shared uplinks",
}
STALE_AGES_MS = (10, 20, 50, 100, 200, 500, 1000, 2000)
GRID_RSUS = ("rsu-01", "rsu-02", "rsu-03", "rsu-04")
PRIMARY_MEASURES = {
    "on_time_rate": "On-time rate",
    "macro_on_time_rate": "On-time rate averaged over task classes",
    "T1": "On-time rate of class T1",
    "T2": "On-time rate of class T2",
    "T3": "On-time rate of class T3",
}
OUTAGE_MEASURES = {
    "outage_window": "On-time rate inside the outage window",
    "recovery": "On-time rate after the outage",
}
CLASS_MEASURES = ("T1", "T2", "T3")
FIELD_LABELS = {
    "mobility_seeds": "mobility traces",
    "seeds_per_trace": "workload seeds per trace",
    "first_seed": "first workload seed",
    "vehicles": "vehicles",
    "duration_s": "duration",
    "rate": "task rate",
    "ages_ms": "load information ages",
    "policies": "placement rules",
    "variants": "uplink models",
    "outages": "outage",
    "margin": "margin",
    "repetitions": "bootstrap repetitions",
    "primary": "primary measure",
}

# Widget ranges and the budget that ``freeze_study`` enforces. Freezing stays the authority.
# These copies bound the inputs and explain the estimate.
MAX_TRACES = 40
MAX_SEEDS = 40
MAX_SEED = 1_000_000
MAX_VEHICLES = 300
MIN_DURATION_S = 10
MAX_DURATION_S = 300
MAX_RUNS = 4_096
MAX_TASKS_PER_RUN = 40_000
MAX_TASKS = 1_500_000

HOLDOUT_COMMAND = (
    "traffictwin bench run --protocol plan.json \\\n"
    "  --policy-artifact policy.json --policy-manifest training.json \\\n"
    "  --output results"
)
FCD_COMMAND = "traffictwin bench sweep --fcd a.xml --fcd b.xml --rsu 100,200 --output results"

_PALETTE = ("#0072B2", "#D55E00", "#009E73", "#CC79A7")
_SYMBOLS = ("circle", "square", "diamond", "triangle-up")
_NEUTRAL = "#595959"
_FAINT = "#B8B8B8"
_NUMBER_FORMATS = {
    "Difference": "%+.4f",
    "Interval low": "%+.4f",
    "Interval high": "%+.4f",
    "Change from fresh": "%+.4f",
    "p-value": "%.4f",
    "Holm p-value": "%.4f",
    "On-time rate": "%.4f",
    "Rank agreement": "%+.2f",
    "Sign agreement": "%.2f",
}


@dataclass(frozen=True)
class StudyCost:
    """Planned size of a study, from plan arithmetic alone."""

    runs: int
    tasks_per_run: float

    @property
    def tasks(self) -> float:
        return self.runs * self.tasks_per_run

    def over_budget(self) -> list[str]:
        """Name every limit that the estimate exceeds."""

        checks = (
            (self.runs, MAX_RUNS, "runs"),
            (self.tasks_per_run, MAX_TASKS_PER_RUN, "expected tasks per run"),
            (self.tasks, MAX_TASKS, "expected tasks in total"),
        )
        return [f"{limit:,} {name}" for value, limit, name in checks if value > limit]


@dataclass(frozen=True)
class StudyOutcome:
    """One finished study with the frozen plan that produced it."""

    frozen: FrozenStudy
    report: Report
    report_json: str
    markdown: str
    elapsed_s: float


def study_cost(plan: StudyPlan) -> StudyCost:
    """Count the runs a plan asks for and the tasks each one is expected to create."""

    runs = len(plan.mobility_seeds) * plan.runs_per_trace()
    return StudyCost(runs, plan.vehicles * plan.duration_s * plan.rate)


def changed_settings(current: StudyPlan, reference: StudyPlan) -> list[str]:
    """Readable names of the plan fields that differ between two designs."""

    now, then = current.model_dump(mode="json"), reference.model_dump(mode="json")
    return [FIELD_LABELS.get(name, name) for name in then if now.get(name) != then[name]]


def render_study_panel() -> None:
    """Render the design form, the frozen plan, the run control and the latest report."""

    source = st.radio(
        "Study type",
        ["Generated grid", "Local data", "Site plans"],
        horizontal=True,
        key="trace_study_source",
        help="Use Local data to compare scheduling rules. Choose Site plans to compare "
        "infrastructure alternatives on the same journeys and task arrivals.",
    )
    # A study can hold private movements in memory. Drop its saved analysis when
    # leaving that study type, even if the browser later submits the same files.
    for key in list(st.session_state):
        name = str(key)
        if (source != "Site plans" and name.startswith(("siting_saved_", "siting_disclosure"))) or (
            source != "Local data" and name.startswith(("urban_result_", "urban_disclosure"))
        ):
            st.session_state.pop(key, None)
    if source == "Site plans":
        from traffictwin.ui.siting_panel import render_siting_panel

        render_siting_panel()
        return
    if source == "Local data":
        from traffictwin.ui.urban_panel import render_urban_panel

        render_urban_panel()
        return
    from traffictwin.ui.benchmark_studio import SCOPE_STATEMENT

    st.info(SCOPE_STATEMENT)
    st.caption(
        "A trace study repeats one placement comparison on several independently generated "
        "sets of vehicle paths. Each rule is compared with the baseline at every age of load "
        "information, and the uncertainty comes from resampling whole traces."
    )
    with st.expander("Model limitations"):
        st.write(EXTENDED_LIMITATIONS)
    plan = _design()
    st.divider()
    inputs = policy_inputs(plan)
    _review(plan, inputs)
    _run(plan, inputs)
    outcome = st.session_state.get(OUTCOME_KEY)
    if isinstance(outcome, StudyOutcome):
        st.divider()
        _results(outcome, plan, inputs)
    st.divider()
    _command_line()


def _key(name: str) -> str:
    return f"{PREFIX}{name}"


def _problem(error: ValueError) -> str:
    """Turn a refused design or plan into plain sentences."""

    parts = [str(error).rstrip(".")]
    if isinstance(error, ValidationError):
        parts = []
        for item in error.errors():
            message = str(item["msg"]).removeprefix("Value error, ").rstrip(".")
            field = FIELD_LABELS.get(str(item["loc"][0])) if item["loc"] else None
            parts.append(f"{message} ({field})" if field else message)
    return " ".join(f"{part[:1].upper()}{part[1:]}." for part in parts)


def _changes(plan: StudyPlan | str, reference: FrozenStudy, inputs: PolicyInputs) -> str:
    """Describe how the design on screen differs from a frozen or finished plan."""

    if isinstance(plan, str):
        return "the design is incomplete"
    names = changed_settings(plan, reference.plan)
    if not inputs.matches(reference):
        names.append("placement table or training manifest")
    return ", ".join(f"**{name}**" for name in names)


# -- design ------------------------------------------------------------------

_HELP = {
    "traces": "Each trace is a separately generated set of vehicle paths on the street grid. "
    "Intervals need at least three traces.",
    "seeds": "Each seed draws a new set of tasks on the same vehicle paths. Every placement "
    "rule serves the same tasks.",
    "compared": "Each rule is compared with the baseline. A learned rule needs a policy file, "
    "which you can supply below.",
    "ages": "How old the load figures are when a placement rule reads them. Fresh information "
    "(0 ms) is always included as the reference.",
    "first_trace": "Traces use consecutive mobility seeds from this value.",
    "variants": "The first model is the reference. Distance-based rates apply unless "
    "fixed at 20 Mbps. Shared uplinks allow up to 100 ms of waiting at each ingress.",
    "with_outage": "Repeat each run with all units available and with one unit closed to "
    "new admissions for the chosen window. Work already accepted continues.",
    "primary": "Holm-adjusted p-values are reported for this measure.",
    "with_margin": "Show an equivalence band for the primary measure. The test requires "
    "the entire 90% interval to fall inside this band.",
    "margin": "0.02 means two on-time tasks in every hundred.",
}


def _kept(name: str) -> dict[str, Any]:
    """Key, help text and session persistence shared by the design controls."""

    return {"key": _key(name), "help": _HELP.get(name), "persist_state": KEEP}


def _rule_label(name: str) -> str:
    return f"{name} (JSON table)" if name == LEARNED else name


def _rule_help() -> str:
    lines = [
        f"**{name}** {(PLACEMENTS[name].__doc__ or '').strip().splitlines()[0]}"
        for name in PLACEMENT_RULES
    ]
    return "\n\n".join(lines)


def _design() -> StudyPlan | str:
    """Draw the design form and return the plan, or the reason it is incomplete."""

    st.subheader("1. Design")
    left, right = st.columns(2)
    traces = left.number_input("Independent mobility traces", 1, MAX_TRACES, 3, **_kept("traces"))
    seeds = right.number_input("Workload seeds per trace", 1, MAX_SEEDS, 2, **_kept("seeds"))
    baseline = left.selectbox(
        "Baseline placement rule", PLACEMENT_RULES, **(_kept("baseline") | {"help": _rule_help()})
    )
    compared = right.multiselect(
        "Compared placement rules",
        (*PLACEMENT_RULES, LEARNED),
        default=["least-loaded"],
        format_func=_rule_label,
        **_kept("compared"),
    )
    if baseline in compared:
        right.caption(f"`{baseline}` is the baseline and is left out of the compared rules.")
    stale_ages = st.multiselect(
        "Stale load information ages",
        STALE_AGES_MS,
        default=[50, 200],
        format_func=lambda age: f"{age} ms",
        max_selections=9,
        **_kept("ages"),
    )

    with st.expander("Scenario size and seeds"):
        cells = st.columns(3)
        vehicles = cells[0].number_input("Vehicles", 1, MAX_VEHICLES, 24, **_kept("vehicles"))
        duration_s = cells[1].number_input(
            "Duration (s)", MIN_DURATION_S, MAX_DURATION_S, 30, **_kept("duration_s")
        )
        rate = cells[2].number_input(
            "Tasks per vehicle per second", 0.05, 2.0, 0.5, step=0.05, **_kept("rate")
        )
        first_trace = cells[0].number_input(
            "First mobility seed", 0, MAX_SEED, 0, **_kept("first_trace")
        )
        first_seed = cells[1].number_input(
            "First workload seed", 0, MAX_SEED, 1, **_kept("first_seed")
        )

    with st.expander("Robustness checks"):
        variants = st.multiselect(
            "Uplink models",
            list(UPLINK_MODELS),
            default=["independent"],
            format_func=lambda name: UPLINK_MODELS[name],
            **_kept("variants"),
        )
        with_outage = st.toggle("Include a roadside unit outage", **_kept("with_outage"))
        rsu, start_s, end_s = GRID_RSUS[0], 0, 0
        if with_outage:
            cells = st.columns(3)
            rsu = cells[0].selectbox("Unit closed to new admissions", GRID_RSUS, **_kept("rsu"))
            start_s = cells[1].number_input(
                "Outage start (s)", 0, MAX_DURATION_S - 1, 10, **_kept("outage_start_s")
            )
            end_s = cells[2].number_input(
                "Outage end (s)", 1, MAX_DURATION_S, 20, **_kept("outage_end_s")
            )

    with st.expander("Statistics"):
        cells = st.columns(2)
        primary = cells[0].selectbox(
            "Primary measure",
            list(PRIMARY_MEASURES),
            format_func=lambda name: PRIMARY_MEASURES[name],
            **_kept("primary"),
        )
        repetitions = cells[1].number_input(
            "Bootstrap repetitions", 1_000, 20_000, 2_000, step=1_000, **_kept("repetitions")
        )
        margin: float | None = None
        if st.toggle("Set a margin", **_kept("with_margin")):
            margin = float(
                st.number_input(
                    "Margin (absolute difference in rate)",
                    0.001,
                    0.999,
                    0.02,
                    step=0.005,
                    format="%.3f",
                    **_kept("margin"),
                )
            )

    policies = (str(baseline), *(str(rule) for rule in compared if rule != baseline))
    if len(policies) < 2:
        return "Choose at least one placement rule to compare with the baseline."
    if not variants:
        return "Choose at least one uplink model."
    if with_outage and end_s <= start_s:
        return "The outage must end after it starts."
    if with_outage and end_s > duration_s:
        return f"The outage must end within the simulated duration of {duration_s} s."
    window = (int(start_s) * 1_000_000, int(end_s) * 1_000_000)
    try:
        return StudyPlan.model_validate(
            {
                "mobility_seeds": tuple(range(int(first_trace), int(first_trace) + int(traces))),
                "seeds_per_trace": int(seeds),
                "first_seed": int(first_seed),
                "vehicles": int(vehicles),
                "duration_s": int(duration_s),
                "rate": float(rate),
                "ages_ms": (0, *sorted(int(age) for age in stale_ages)),
                "policies": policies,
                "variants": tuple(str(name) for name in variants),
                "outages": (
                    (Outage(rsu_id=str(rsu), start_us=window[0], end_us=window[1]),)
                    if with_outage
                    else ()
                ),
                "margin": margin,
                "repetitions": int(repetitions),
                "primary": str(primary),
            }
        )
    except ValueError as error:
        return _problem(error)


# -- cost, freezing and running ----------------------------------------------


def _plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}" if count == 1 else f"{count:,} {noun}s"


def _review(plan: StudyPlan | str, inputs: PolicyInputs) -> None:
    st.subheader("2. Review cost and freeze")
    if isinstance(plan, str):
        st.error(f"Complete the design before freezing. {plan}")
    else:
        cost = study_cost(plan)
        cells = st.columns(3)
        cells[0].metric("Simulation runs", f"{cost.runs:,}")
        cells[1].metric("Expected tasks per run", f"{cost.tasks_per_run:,.0f}")
        cells[2].metric("Expected tasks in total", f"{cost.tasks:,.0f}")
        factors = [
            _plural(len(plan.mobility_seeds), "trace"),
            _plural(plan.seeds_per_trace, "seed"),
            _plural(len(plan.ages_ms), "age"),
            _plural(len(plan.policies), "placement rule"),
            _plural(len(plan.variants), "uplink model"),
            *(["2 conditions (all units available, outage)"] if plan.outages else []),
        ]
        st.caption(
            f"{' × '.join(factors)}. Each run simulates {plan.vehicles} vehicles for "
            f"{plan.duration_s} s at {plan.rate:g} tasks per vehicle per second on the "
            f"synthetic street grid with four roadside units. Freezing checks the plan "
            f"against the limits of {MAX_RUNS:,} runs, {MAX_TASKS_PER_RUN:,} expected tasks "
            f"per run and {MAX_TASKS:,} expected tasks in total."
        )
        if over := cost.over_budget():
            st.warning(
                f"This estimate is above the limit of {' and '.join(over)}. Use fewer traces, "
                "seeds, ages, rules or uplink models, or a smaller scenario."
            )
        if len(plan.mobility_seeds) < 3:
            st.warning(
                "With fewer than three traces the report gives differences without intervals."
            )

    frozen = _frozen()
    current = frozen is not None and frozen.plan == plan and inputs.matches(frozen)
    if (
        st.button(
            "Freeze plan",
            key=_key("freeze"),
            type="secondary" if current else "primary",
            disabled=isinstance(plan, str) or not inputs.ready,
        )
        and isinstance(plan, StudyPlan)
        and inputs.ready
    ):
        try:
            st.session_state[FROZEN_KEY] = freeze_study(
                plan, artifact=inputs.artifact, manifest=inputs.manifest
            )
        except ValueError as error:
            st.error(f"This plan cannot be frozen. {_problem(error)}")
        frozen = _frozen()
    if frozen is None:
        st.caption("Freezing fixes the design under a SHA-256 identity. Nothing runs yet.")
        return
    with st.container(border=True):
        st.markdown("**Frozen plan**")
        if changes := _changes(plan, frozen, inputs):
            st.warning(
                f"The design has changed since this plan was frozen ({changes}). Freeze "
                "again to run the new design."
            )
        st.code(f"protocol_sha256: {frozen.protocol_sha256}", language=None)
        st.download_button(
            "Download plan JSON",
            frozen.model_dump_json(indent=2),
            file_name=f"trace-study-plan-{frozen.protocol_sha256[:12]}.json",
            mime="application/json",
            key=_key("download_plan"),
            help="The frozen plan, in the form the command line reads with --protocol.",
        )


def _frozen() -> FrozenStudy | None:
    frozen = st.session_state.get(FROZEN_KEY)
    return frozen if isinstance(frozen, FrozenStudy) else None


def _run(plan: StudyPlan | str, inputs: PolicyInputs) -> None:
    st.subheader("3. Run")
    frozen = _frozen()
    ready = frozen is not None and frozen.plan == plan and inputs.matches(frozen)
    if frozen is None:
        st.caption("Freeze the plan to enable the run.")
    elif not ready:
        st.caption("Freeze the changed design to enable the run.")
    else:
        st.caption(
            f"Runs the frozen plan `{frozen.protocol_sha256[:12]}` on this machine, "
            f"{_plural(study_cost(frozen.plan).runs, 'simulation')} in all. The page stays "
            "busy until the report is ready."
        )
    clicked = st.button("Run frozen study", key=_key("run"), type="primary", disabled=not ready)
    if not clicked or frozen is None or not ready:
        return
    with st.spinner("Running the frozen study"):
        started = time.perf_counter()
        try:
            report = run_study(frozen, artifact=inputs.artifact, manifest=inputs.manifest)
            outcome = StudyOutcome(
                frozen=frozen,
                report=report,
                report_json=json.dumps(report, indent=2, allow_nan=False),
                markdown=study_markdown(report),
                elapsed_s=time.perf_counter() - started,
            )
        except ValueError as error:
            st.error(f"The study did not finish. {_problem(error)}")
            return
    # Each new report opens on its own primary measure, first uplink model and first trace.
    for name in ("measure", "variant", "condition", "trace", "outage_measure"):
        st.session_state.pop(_key(f"result_{name}"), None)
    st.session_state[OUTCOME_KEY] = outcome
    st.success(f"Finished {_plural(len(report['runs']), 'run')} in {outcome.elapsed_s:.1f} s.")


# -- report rows -------------------------------------------------------------


def _select(rows: list[Row], **where: object) -> list[Row]:
    return [row for row in rows if all(row[name] == value for name, value in where.items())]


def _bounds(interval: list[float] | None) -> tuple[float | None, float | None]:
    return (None, None) if interval is None else (interval[0], interval[1])


def _condition(outage: bool) -> str:
    return "With the planned outage" if outage else "All units available"


def _measure(name: str) -> str:
    return PRIMARY_MEASURES.get(name) or OUTAGE_MEASURES.get(name, name)


def _ages(brackets: object) -> str:
    """Write a list of ``[start_age_ms, end_age_ms]`` brackets as age ranges."""

    if not isinstance(brackets, list) or not brackets:
        return "none"
    return ", ".join(f"{start} to {end} ms" for start, end in brackets)


def contrast_rows(rows: list[Row], *, with_measure: bool = False) -> list[Row]:
    """Table rows for baseline differences, in the order the report gives them."""

    table: list[Row] = []
    for row in rows:
        low, high = _bounds(row["interval"])
        table.append(
            ({"Measure": _measure(row["metric"])} if with_measure else {})
            | {
                "Placement rule": row["policy"],
                "Age (ms)": row["age_ms"],
                "Difference": row["mean"],
                "Interval low": low,
                "Interval high": high,
                "p-value": row["p_value"],
                "Holm p-value": row["holm_p_value"],
                "Reading": row["status"],
            }
        )
    return table


def interaction_rows(rows: list[Row]) -> list[Row]:
    """How each difference moves away from its value with fresh load information."""

    table: list[Row] = []
    for row in rows:
        change = row["interaction"]
        if change is None:
            continue
        low, high = _bounds(change.get("interval"))
        table.append(
            {
                "Placement rule": row["policy"],
                "Age (ms)": row["age_ms"],
                "Change from fresh": change.get("mean"),
                "Interval low": low,
                "Interval high": high,
                "Holm p-value": change.get("holm_p_value"),
            }
        )
    return table


def run_rows(rows: list[Row]) -> list[Row]:
    """Lifecycle counts of individual runs, with the counts behind each class rate."""

    table: list[Row] = []
    for row in rows:
        line: Row = {
            "Seed": row["seed"],
            "Age (ms)": row["age_ms"],
            "Placement rule": row["policy"],
            "Offered": row["offered"],
            "On time": row["on_time"],
            "Dropped": row["dropped"],
            "On-time rate": row["on_time_rate"],
            "Status": row["status"],
        }
        for name, counts in row["classes"].items():
            line[f"{name} on time / offered"] = f"{counts['on_time']} / {counts['offered']}"
        table.append(line)
    return table


def outage_rows(rows: list[Row]) -> list[Row]:
    """Counts inside the outage window for every run made with the outage."""

    return [
        {
            "Trace": row["trace"],
            "Seed": row["seed"],
            "Age (ms)": row["age_ms"],
            "Placement rule": row["policy"],
            "Offered in window": row["window"]["offered"],
            "On time in window": row["window"]["on_time"],
            "Dropped by the outage": row["outage_drops"],
            "Offered after outage": row["recovery"]["offered"],
            "On time after outage": row["recovery"]["on_time"],
        }
        for row in rows
        if row["window"] is not None
    ]


def ranking_rows(report: Report) -> list[Row]:
    """Reported rankings with their agreement with the first uplink model."""

    return [
        {
            "Uplink model": UPLINK_MODELS.get(row["variant"], row["variant"]),
            "Condition": _condition(row["outage"]),
            "Age (ms)": row["age_ms"],
            "Ranking": " > ".join(row["ranking"]),
            "Rank agreement": row["rank_agreement"],
            "Sign agreement": row["sign_agreement"],
        }
        for row in report["robustness"]
    ]


def crossover_rows(report: Report) -> list[Row]:
    """Where a rule's difference from the baseline was seen to change direction."""

    return [
        {
            "Placement rule": row["policy"],
            "Uplink model": UPLINK_MODELS.get(row["variant"], row["variant"]),
            "Condition": _condition(row["outage"]),
            "Reading": row["status"],
            "Observed sign change": _ages(row["brackets"]),
            "Supported endpoints": _ages(row["supported_brackets"]),
        }
        for row in report["crossovers"]
    ]


# -- figures -----------------------------------------------------------------


def _canvas(titles: tuple[str, ...] = ()) -> go.Figure:
    return make_subplots(
        rows=1, cols=max(1, len(titles)), shared_yaxes=True, subplot_titles=titles or None
    )


def _finish(figure: go.Figure, plan: Row, *, title: str, y_title: str) -> go.Figure:
    figure.update_xaxes(
        type="category",
        categoryorder="array",
        categoryarray=[str(age) for age in plan["ages_ms"]],
        title_text="Load information age (ms)",
    )
    figure.update_yaxes(title_text=y_title, col=1)
    figure.update_layout(
        template="plotly_white",
        title=title,
        height=400,
        margin={"l": 10, "r": 10, "t": 70, "b": 10},
        legend={"orientation": "h", "y": -0.25},
        scattermode="group",
    )
    return figure


def _finish_differences(figure: go.Figure, plan: Row, *, title: str) -> go.Figure:
    """Mark the baseline at zero and label the difference axis."""

    baseline = plan["policies"][0]
    figure.add_hline(y=0, line_dash="dash", line_color=_NEUTRAL, line_width=1.5)
    figure.add_scatter(
        x=[None],
        y=[None],
        mode="lines",
        line={"dash": "dash", "color": _NEUTRAL, "width": 1.5},
        name=f"{baseline} (baseline, zero line)",
    )
    figure.update_yaxes(tickformat="+.3f")
    return _finish(
        figure, plan, title=title, y_title=f"Difference from {baseline} (rate, 0 to 1 scale)"
    )


def _hover(row: Row) -> str:
    low, high = _bounds(row["interval"])
    interval = "no interval" if low is None or high is None else f"95% {low:+.4f} to {high:+.4f}"
    return f"{interval}<br>{row['status']}"


def _add_rule(
    figure: go.Figure, rows: list[Row], *, position: int, column: int = 1, legend: bool = True
) -> None:
    """Add one rule's reported differences by age. Rows without a value are left out."""

    shown = sorted((row for row in rows if row["mean"] is not None), key=lambda row: row["age_ms"])
    if not shown:
        return
    policy = shown[0]["policy"]
    colour = _PALETTE[position % len(_PALETTE)]
    bounds = [_bounds(row["interval"]) for row in shown]
    figure.add_scatter(
        x=[str(row["age_ms"]) for row in shown],
        y=[row["mean"] for row in shown],
        mode="lines+markers" if len(shown) == len(rows) else "markers",
        name=policy,
        legendgroup=policy,
        showlegend=legend,
        line={"color": colour, "width": 1.5},
        marker={"color": colour, "symbol": _SYMBOLS[position % len(_SYMBOLS)], "size": 10},
        error_y={
            "type": "data",
            "symmetric": False,
            "array": [
                0.0 if high is None else high - row["mean"]
                for row, (_, high) in zip(shown, bounds, strict=True)
            ],
            "arrayminus": [
                0.0 if low is None else row["mean"] - low
                for row, (low, _) in zip(shown, bounds, strict=True)
            ],
        },
        customdata=[_hover(row) for row in shown],
        hovertemplate=(
            f"{policy}, %{{x}} ms<br>difference %{{y:+.4f}}<br>%{{customdata}}<extra></extra>"
        ),
        row=1,
        col=column,
    )


def effect_figure(report: Report, metric: str, variant: str, outage: bool) -> go.Figure:
    """Reported difference from the baseline at each information age, with its interval."""

    plan = report["protocol"]["plan"]
    figure = _canvas()
    for position, policy in enumerate(plan["policies"][1:]):
        rows = _select(
            report["contrasts"], metric=metric, variant=variant, outage=outage, policy=policy
        )
        _add_rule(figure, rows, position=position)
    if metric == plan["primary"] and plan["margin"] is not None:
        figure.add_hrect(
            y0=-plan["margin"],
            y1=plan["margin"],
            fillcolor=_NEUTRAL,
            opacity=0.1,
            line_width=0,
            annotation_text=f"margin ±{plan['margin']:g}",
            annotation_position="top left",
        )
    title = f"{_measure(metric)} relative to {plan['policies'][0]}"
    if any(
        r["interval"]
        for r in _select(report["contrasts"], metric=metric, variant=variant, outage=outage)
    ):
        title += ", with 95% intervals"
    return _finish_differences(figure, plan, title=title)


def class_figure(report: Report, variant: str, outage: bool) -> go.Figure:
    """The same difference within each task class, one panel per class."""

    plan = report["protocol"]["plan"]
    classes = tuple(name for name in CLASS_MEASURES if _select(report["contrasts"], metric=name))
    figure = _canvas(tuple(f"Class {name}" for name in classes))
    for column, name in enumerate(classes, start=1):
        for position, policy in enumerate(plan["policies"][1:]):
            rows = _select(
                report["contrasts"], metric=name, variant=variant, outage=outage, policy=policy
            )
            _add_rule(figure, rows, position=position, column=column, legend=column == 1)
    title = f"On-time rate by task class relative to {plan['policies'][0]}"
    return _finish_differences(figure, plan, title=title)


def trace_figure(
    report: Report, metric: str, variant: str, outage: bool, highlight: int
) -> go.Figure:
    """Each trace's own difference from the baseline, one panel per placement rule."""

    plan = report["protocol"]["plan"]
    rules = tuple(plan["policies"][1:])
    figure = _canvas(rules)
    for column, policy in enumerate(rules, start=1):
        rows = sorted(
            _select(
                report["contrasts"], metric=metric, variant=variant, outage=outage, policy=policy
            ),
            key=lambda row: row["age_ms"],
        )
        ages = [str(row["age_ms"]) for row in rows]
        count = max((len(row["trace_means"]) for row in rows), default=0)
        others = [trace for trace in range(1, count + 1) if trace != highlight]
        for trace in (*others, *([highlight] if 1 <= highlight <= count else [])):
            chosen = trace == highlight
            figure.add_scatter(
                x=ages,
                y=[
                    row["trace_means"][trace - 1] if trace <= len(row["trace_means"]) else None
                    for row in rows
                ],
                mode="lines+markers",
                name=f"Trace {trace}" if chosen else "Other traces",
                legendgroup="chosen" if chosen else "others",
                showlegend=column == 1 and (chosen or trace == others[0]),
                line={
                    "color": _PALETTE[(column - 1) % len(_PALETTE)] if chosen else _FAINT,
                    "width": 3 if chosen else 1,
                },
                marker={"size": 8 if chosen else 4},
                hovertemplate=(
                    f"trace {trace}, %{{x}} ms<br>difference %{{y:+.4f}}<extra></extra>"
                ),
                row=1,
                col=column,
            )
        valued = [row for row in rows if row["mean"] is not None]
        figure.add_scatter(
            x=[str(row["age_ms"]) for row in valued],
            y=[row["mean"] for row in valued],
            mode="lines+markers" if len(valued) == len(rows) else "markers",
            name="Mean over traces",
            legendgroup="mean",
            showlegend=column == 1,
            line={"color": "#000000", "width": 2, "dash": "dot"},
            marker={"symbol": "x", "size": 8},
            hovertemplate="mean, %{x} ms<br>difference %{y:+.4f}<extra></extra>",
            row=1,
            col=column,
        )
    title = f"{_measure(metric)} relative to {plan['policies'][0]} on each trace"
    return _finish_differences(figure, plan, title=title).update_layout(scattermode="overlay")


def run_figure(report: Report, trace: int, variant: str, outage: bool) -> go.Figure:
    """On-time rate of every run on one trace, so each seed stays visible."""

    plan = report["protocol"]["plan"]
    figure = _canvas()
    for position, policy in enumerate(plan["policies"]):
        rows = sorted(
            _select(report["runs"], trace=trace, variant=variant, outage=outage, policy=policy),
            key=lambda row: (row["age_ms"], row["seed"]),
        )
        colour = _NEUTRAL if position == 0 else _PALETTE[(position - 1) % len(_PALETTE)]
        symbol = "circle-open" if position == 0 else _SYMBOLS[(position - 1) % len(_SYMBOLS)]
        figure.add_scatter(
            x=[str(row["age_ms"]) for row in rows],
            y=[row["on_time_rate"] for row in rows],
            mode="markers",
            name=f"{policy} (baseline)" if position == 0 else policy,
            marker={"color": colour, "symbol": symbol, "size": 10},
            customdata=[
                [row["seed"], row["on_time"], row["offered"], row["dropped"]] for row in rows
            ],
            hovertemplate=(
                f"{policy}, %{{x}} ms, seed %{{customdata[0]}}<br>on-time rate %{{y:.4f}}<br>"
                "%{customdata[1]} on time of %{customdata[2]} offered, "
                "%{customdata[3]} dropped<extra></extra>"
            ),
        )
    return _finish(
        figure,
        plan,
        title=f"On-time rate of every run on trace {trace}",
        y_title="On-time rate (0 to 1 scale)",
    )


# -- results -----------------------------------------------------------------


def _table(rows: list[Row]) -> None:
    formats = {
        name: st.column_config.NumberColumn(format=pattern)
        for name, pattern in _NUMBER_FORMATS.items()
        if any(row.get(name) is not None for row in rows)
    }
    st.dataframe(rows, hide_index=True, width="stretch", column_config=formats)


def _results(outcome: StudyOutcome, plan: StudyPlan | str, inputs: PolicyInputs) -> None:
    report = outcome.report
    design = report["protocol"]["plan"]
    baseline = design["policies"][0]
    traces = sorted({row["trace"] for row in report["runs"]})
    st.subheader("Results")
    if changes := _changes(plan, outcome.frozen, inputs):
        st.warning(
            f"The design has changed since this study ran ({changes}). The results below "
            f"belong to the earlier plan `{outcome.frozen.protocol_sha256[:12]}`. Freeze and "
            "run again to update them."
        )
    st.caption(
        f"**{report['evidence']}** · {_plural(len(report['runs']), 'run')} on "
        f"{_plural(len(traces), 'independent trace')} · baseline `{baseline}` · primary "
        f"measure {PRIMARY_MEASURES.get(design['primary'], design['primary']).lower()}"
    )

    cells = st.columns(3)
    measures = [name for name in PRIMARY_MEASURES if _select(report["contrasts"], metric=name)]
    metric = str(
        cells[0].selectbox(
            "Measure",
            measures,
            index=measures.index(design["primary"]) if design["primary"] in measures else 0,
            key=_key("result_measure"),
            format_func=lambda name: PRIMARY_MEASURES[name],
        )
    )
    variant = str(design["variants"][0])
    if len(design["variants"]) > 1:
        variant = str(
            cells[1].selectbox(
                "Uplink model",
                design["variants"],
                key=_key("result_variant"),
                format_func=lambda name: UPLINK_MODELS.get(name, name),
            )
        )
    outage = False
    if design["outages"]:
        outage = bool(
            cells[2].selectbox(
                "Condition", [False, True], key=_key("result_condition"), format_func=_condition
            )
        )

    names = ["Effects", "Traces", "Task classes", "Rankings", "Outage"]
    tabs = st.tabs(names if design["outages"] else names[:-1])
    with tabs[0]:
        _effects_tab(report, metric, variant, outage)
    with tabs[1]:
        _traces_tab(report, metric, variant, outage, traces)
    with tabs[2]:
        _classes_tab(report, variant, outage)
    with tabs[3]:
        _rankings_tab(report)
    if design["outages"]:
        with tabs[4]:
            _outage_tab(report, variant)
    show_holdout(report["holdout"])
    _export(outcome)


def _missing_note(rows: list[Row]) -> None:
    missing = sum(row["mean"] is None for row in rows)
    if missing:
        st.caption(
            f"{_plural(missing, 'comparison')} without a reported value stay blank in the "
            "table and are left out of the chart."
        )


def _effects_tab(report: Report, metric: str, variant: str, outage: bool) -> None:
    design = report["protocol"]["plan"]
    rows = _select(report["contrasts"], metric=metric, variant=variant, outage=outage)
    st.plotly_chart(
        effect_figure(report, metric, variant, outage), width="stretch", key=_key("chart_effect")
    )
    _missing_note(rows)
    _table(contrast_rows(rows))
    st.caption(
        f"Each difference is the placement rule minus `{design['policies'][0]}` on the same "
        "traces and seeds, so values above zero favour the rule. Intervals are 95% bootstrap "
        f"intervals over independent traces with {design['repetitions']:,} repetitions, and "
        "they need at least three traces. "
        "Holm-adjusted p-values cover the primary measure under the first uplink model with "
        "all units available, and every other comparison is exploratory. The differences "
        "describe this simulated grid only."
    )
    if metric == design["primary"] and design["margin"] is not None:
        with st.expander("Equivalence at the chosen margin"):
            st.caption(report["method"]["equivalence"])
            table = []
            for row in rows:
                check = row["equivalence"]
                lower, upper = _bounds(check["interval"])
                table.append(
                    {
                        "Placement rule": row["policy"],
                        "Age (ms)": row["age_ms"],
                        "90% low": lower,
                        "90% high": upper,
                        "Within margin": {True: "Yes", False: "No", None: check["status"]}[
                            check["demonstrated"]
                        ],
                    }
                )
            _table(table)
    changes = interaction_rows(rows)
    if changes:
        with st.expander("Change in each difference relative to fresh information"):
            _table(changes)
            st.caption(
                "Each row is the difference at that age minus the same rule's difference "
                "with fresh load information (0 ms)."
            )


def _traces_tab(report: Report, metric: str, variant: str, outage: bool, traces: list[int]) -> None:
    trace = int(
        st.selectbox(
            "Trace to inspect",
            traces,
            key=_key("result_trace"),
            format_func=lambda number: f"Trace {number}",
        )
    )
    st.plotly_chart(
        trace_figure(report, metric, variant, outage, trace),
        width="stretch",
        key=_key("chart_traces"),
    )
    st.caption(
        "Each solid line follows one trace. The dotted line shows the mean across traces. "
        "The selected trace is highlighted."
    )
    with st.expander("Variation between traces and within each trace"):
        rows = _select(report["contrasts"], metric=metric, variant=variant, outage=outage)
        _table(
            [
                {
                    "Placement rule": row["policy"],
                    "Age (ms)": row["age_ms"],
                    "Between traces": row["between_trace_variance"],
                    "Within traces": row["within_trace_variance"],
                }
                for row in rows
            ]
        )
        st.caption(
            "Between traces uses the sample variance of trace means. Within traces pools "
            "the variance across workloads inside each trace. Both use squared rate units."
        )
    st.plotly_chart(
        run_figure(report, trace, variant, outage), width="stretch", key=_key("chart_runs")
    )
    with st.expander("Every run on this trace, with counts"):
        _table(run_rows(_select(report["runs"], trace=trace, variant=variant, outage=outage)))
        st.caption("Offered, on-time and dropped tasks are counted separately for each run.")


def _classes_tab(report: Report, variant: str, outage: bool) -> None:
    st.plotly_chart(
        class_figure(report, variant, outage), width="stretch", key=_key("chart_classes")
    )
    rows = [
        row
        for row in _select(report["contrasts"], variant=variant, outage=outage)
        if row["metric"] in (*CLASS_MEASURES, "macro_on_time_rate")
    ]
    _missing_note(rows)
    _table(contrast_rows(rows, with_measure=True))
    st.caption(
        "The class average weights T1, T2 and T3 equally, whatever share of the tasks each "
        "class has."
    )


def _rankings_tab(report: Report) -> None:
    st.markdown("**Rankings by uplink model, condition and age**")
    _table(ranking_rows(report))
    st.caption(
        "Rules are listed in rank order, and rules that share a rank are joined with an "
        "equals sign. Rank agreement runs from -1 (reversed) to +1 (same order) against the "
        "first uplink model at the same age and condition. Sign agreement is the share of "
        "baseline differences that keep their direction. Both are one for a complete "
        "comparison of a model with itself."
    )
    if len(report["protocol"]["plan"]["variants"]) > 1:
        st.markdown("**Direction across uplink models**")
        _table(
            [
                {
                    "Placement rule": row["policy"],
                    "Condition": _condition(row["outage"]),
                    "Age (ms)": row["age_ms"],
                    "Agree with first": row["agree"],
                    "Available": row["available"],
                    "Planned": row["total"],
                    **{
                        UPLINK_MODELS[name]: {
                            -1: "Lower",
                            0: "Tied",
                            1: "Higher",
                            None: "Unavailable",
                        }[sign]
                        for name, sign in row["signs"].items()
                    },
                }
                for row in report["directions"]
            ]
        )
        st.caption("Counts include the reference model. A tie is a separate direction.")
    st.markdown("**Changes of direction across ages**")
    _table(crossover_rows(report))
    st.caption(
        "An observed sign change brackets two tested ages. A supported reversal needs "
        "opposite directions with intervals excluding zero and Holm p-values at most 0.05 "
        "at both endpoints. Intermediate ages may be inconclusive."
    )


def _outage_tab(report: Report, variant: str) -> None:
    design = report["protocol"]["plan"]
    windows = [
        f"`{item['rsu_id']}` closed to new admissions from {item['start_us'] / 1_000_000:g} s to "
        f"{item['end_us'] / 1_000_000:g} s"
        for item in design["outages"]
    ]
    st.caption(
        f"Planned outage with {' and '.join(windows)}. Every run was made with and without it."
    )
    measures = [name for name in OUTAGE_MEASURES if _select(report["contrasts"], metric=name)]
    if measures:
        metric = str(
            st.selectbox(
                "Outage measure",
                measures,
                key=_key("result_outage_measure"),
                format_func=lambda name: OUTAGE_MEASURES[name],
            )
        )
        rows = _select(report["contrasts"], metric=metric, variant=variant, outage=True)
        st.plotly_chart(
            effect_figure(report, metric, variant, True), width="stretch", key=_key("chart_outage")
        )
        _missing_note(rows)
        _table(contrast_rows(rows))
    st.markdown("**Effect of the outage on each rule**")
    st.caption(
        "Each difference compares the same rule with and without the outage. "
        "Window and recovery counts group tasks by creation time. A task can reach "
        "its destination later. Existing work drains during a closure."
    )
    effects = _select(report["outage_effects"], variant=variant)
    _table(contrast_rows(effects, with_measure=True))
    _missing_note(effects)
    with st.expander("Outage window counts for every run"):
        _table(outage_rows(_select(report["runs"], variant=variant, outage=True)))


def _export(outcome: StudyOutcome) -> None:
    report = outcome.report
    st.markdown("**Export**")
    stem = f"trace-study-{report['report_sha256'][:12]}"
    left, middle, right = st.columns(3)
    left.download_button(
        "Download report JSON",
        outcome.report_json,
        file_name=f"{stem}.json",
        mime="application/json",
        key=_key("download_json"),
        help="The full report with every run, contrast and ranking.",
    )
    middle.download_button(
        "Download runs CSV",
        runs_csv(report),
        file_name=f"{stem}.csv",
        mime="text/csv",
        key=_key("download_csv"),
    )
    right.download_button(
        "Download report Markdown",
        outcome.markdown,
        file_name=f"{stem}.md",
        mime="text/markdown",
        key=_key("download_md"),
    )
    st.code(
        "\n".join(
            [
                f"protocol_sha256: {outcome.frozen.protocol_sha256}",
                f"report_sha256:   {report['report_sha256']}",
                f"evidence:        {report['evidence']}",
            ]
        ),
        language=None,
    )
    st.caption(
        "The report records the frozen plan it ran. Run time "
        f"({outcome.elapsed_s:.1f} s here) is left out of the record."
    )


# -- command line ------------------------------------------------------------


def _command_line() -> None:
    with st.expander("Learned policies and recorded traces from the command line"):
        st.markdown(
            "**Replay a learned policy.** Select the learned rule, supply both JSON files, "
            "freeze and download the plan. Use the same files below. Substitute the actual "
            "file names and choose a new output directory."
        )
        st.code(HOLDOUT_COMMAND, language="bash")
        st.markdown(
            "**Recorded SUMO traces.** This mode generates grid traces only. To compare "
            "rules on recorded floating car data, give one `--fcd` file per independent "
            "trace and one `--rsu x,y` position in metres per roadside unit."
        )
        st.code(FCD_COMMAND, language="bash")
