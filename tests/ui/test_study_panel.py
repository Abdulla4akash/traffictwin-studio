"""Trace study view of the Benchmarks page: AppTest flow, stale checks and figures."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import shlex
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.env.holdout import build_training_manifest
from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import EVIDENCE_LABEL, Outage
from traffictwin.env.study import StudyPlan, freeze_study, run_study, study_markdown
from traffictwin.ui.study_panel import (
    FCD_COMMAND,
    FROZEN_KEY,
    HOLDOUT_COMMAND,
    OUTCOME_KEY,
    changed_settings,
    class_figure,
    contrast_rows,
    crossover_rows,
    effect_figure,
    ranking_rows,
    run_figure,
    study_cost,
    trace_figure,
)

TIMEOUT = 120
STUDY_VIEW = "Trace study"
SINGLE_VIEW = "Single trace"


def _page() -> None:
    from traffictwin.ui.pages.benchmarks import render

    render()


def _app() -> AppTest:
    app = AppTest.from_function(_page, default_timeout=TIMEOUT).run()
    assert not app.exception
    return app


def _show(app: AppTest, view: str) -> AppTest:
    app.segmented_control(key="bench_view").set_value(view).run()
    assert not app.exception
    return app


def _study(*, small: bool = True) -> AppTest:
    """Open the trace study, by default with a scenario of about sixty tasks per run."""

    app = _show(_app(), STUDY_VIEW)
    if small:
        app.number_input(key="trace_study_vehicles").set_value(12).run()
        app.number_input(key="trace_study_duration_s").set_value(10).run()
        app.number_input(key="trace_study_repetitions").set_value(1000).run()
    assert not app.exception
    return app


def _click(app: AppTest, name: str) -> AppTest:
    button = app.button(key=f"trace_study_{name}")
    assert not button.disabled, name
    button.click().run()
    assert not app.exception
    return app


def _texts(app: AppTest, *kinds: str) -> str:
    chosen = kinds or ("markdown", "caption", "info", "code", "warning", "error", "success")
    return "\n".join(str(getattr(item, "value", "")) for kind in chosen for item in app.get(kind))


def _downloads(app: AppTest) -> list[str]:
    return [item.proto.label for item in app.get("download_button")]


def _values(app: AppTest) -> dict[tuple[str, str], object]:
    widgets = (*app.selectbox, *app.toggle, *app.number_input, *app.text_input, *app.multiselect)
    return {(widget.type, str(widget.key)): widget.value for widget in widgets}


def _numbers(values: Any) -> list[float]:  # noqa: ANN401 - a table column or a report list
    """Compare table cells with report values, where a missing number is blank in both."""

    return [math.nan if value is None or value != value else float(value) for value in values]


def _primary(report: dict[str, Any], metric: str = "on_time_rate") -> list[dict[str, Any]]:
    """Contrasts of one measure under the first uplink model with all units available."""

    plan = report["protocol"]["plan"]
    return [
        row
        for row in report["contrasts"]
        if row["metric"] == metric and row["variant"] == plan["variants"][0] and not row["outage"]
    ]


def _by_age(rows: list[dict[str, Any]], policy: str) -> list[dict[str, Any]]:
    return sorted((row for row in rows if row["policy"] == policy), key=lambda row: row["age_ms"])


@pytest.fixture(scope="module")
def plan() -> StudyPlan:
    """A small design with two uplink models, an outage and a margin."""

    return StudyPlan(
        seeds_per_trace=1,
        vehicles=12,
        duration_s=10,
        ages_ms=(0, 100),
        policies=("ingress", "least-loaded", "random"),
        variants=("independent", "shared"),
        outages=(Outage(rsu_id="rsu-01", start_us=2_000_000, end_us=6_000_000),),
        margin=0.02,
        repetitions=1000,
    )


@pytest.fixture(scope="module")
def report(plan: StudyPlan) -> dict[str, Any]:
    return run_study(freeze_study(plan))


# -- entry from the Benchmarks page ------------------------------------------


def test_benchmarks_opens_on_the_single_trace_view_without_study_controls() -> None:
    app = _app()
    view = app.segmented_control(key="bench_view")
    assert view.value == SINGLE_VIEW and list(view.options) == [SINGLE_VIEW, STUDY_VIEW]
    assert [item.value for item in app.subheader][:3] == [
        "1. Scenario",
        "2. Policy sets",
        "3. Seeds and statistics",
    ]
    assert not any(str(key).startswith("trace_study_") for _, key in _values(app))
    assert "Freeze plan" not in [button.label for button in app.button]
    assert FROZEN_KEY not in app.session_state and OUTCOME_KEY not in app.session_state


def test_study_view_reviews_design_and_cost_before_anything_runs() -> None:
    app = _study(small=False)
    assert app.title[0].value == "Benchmarks"
    assert [item.value for item in app.subheader] == [
        "1. Design",
        "2. Review cost and freeze",
        "3. Run",
    ]
    assert app.number_input(key="trace_study_traces").value == 3
    assert app.selectbox(key="trace_study_baseline").value == "ingress"
    assert app.multiselect(key="trace_study_compared").value == ["least-loaded"]
    assert app.multiselect(key="trace_study_ages").value == [50, 200]
    assert {metric.label: metric.value for metric in app.metric} == {
        "Simulation runs": "36",
        "Expected tasks per run": "360",
        "Expected tasks in total": "12,960",
    }
    assert "3 traces × 2 seeds × 3 ages × 2 placement rules × 1 uplink model" in _texts(app)
    assert not app.button(key="trace_study_freeze").disabled
    assert app.button(key="trace_study_run").disabled
    assert not app.get("plotly_chart") and not app.dataframe and not _downloads(app)
    assert not app.warning and not app.error
    assert FROZEN_KEY not in app.session_state and OUTCOME_KEY not in app.session_state


def test_default_form_freezes_the_default_plan_and_freezing_runs_nothing() -> None:
    app = _click(_study(small=False), "freeze")
    frozen = app.session_state[FROZEN_KEY]
    assert frozen.plan == StudyPlan()
    assert frozen.protocol_sha256 == freeze_study(StudyPlan()).protocol_sha256
    assert f"protocol_sha256: {frozen.protocol_sha256}" in _texts(app, "code")
    assert _downloads(app) == ["Download plan JSON"]
    assert not app.button(key="trace_study_run").disabled
    # Reruns that follow a freeze still wait for the Run button.
    app.run()
    assert OUTCOME_KEY not in app.session_state
    assert not app.get("plotly_chart") and not app.dataframe and not app.warning
    assert "Results" not in [item.value for item in app.subheader]


def test_run_presents_the_report_with_drilldown_and_exports() -> None:
    app = _click(_click(_study(), "freeze"), "run")
    outcome = app.session_state[OUTCOME_KEY]
    report = outcome.report
    assert any(f"Finished {len(report['runs'])} runs" in item.value for item in app.success)
    assert len(report["runs"]) == study_cost(outcome.frozen.plan).runs == 36
    assert report["protocol"]["protocol_sha256"] == outcome.frozen.protocol_sha256
    assert [tab.label for tab in app.tabs] == ["Effects", "Traces", "Task classes", "Rankings"]
    assert len(app.get("plotly_chart")) == 4
    assert _downloads(app) == [
        "Download plan JSON",
        "Download report JSON",
        "Download runs CSV",
        "Download report Markdown",
    ]
    assert json.loads(outcome.report_json) == report
    assert outcome.markdown == study_markdown(report)
    text = _texts(app)
    assert f"report_sha256:   {report['report_sha256']}" in text
    assert f"**{EVIDENCE_LABEL}**" in text and report["evidence"] == EVIDENCE_LABEL
    assert "exploratory" in text and "simulated grid only" in text

    # The effects table carries the report's own numbers for the primary measure.
    effects = app.dataframe[0].value
    rows = _primary(report)
    assert list(effects["Placement rule"]) == [row["policy"] for row in rows]
    assert list(effects["Age (ms)"]) == [0, 50, 200]
    for column, name in (("Difference", "mean"), ("p-value", "p_value")):
        assert _numbers(effects[column]) == pytest.approx(
            _numbers(row[name] for row in rows), nan_ok=True
        )
    assert list(effects["Reading"]) == [row["status"] for row in rows]

    # Another measure and another trace redraw from the same report.
    app.selectbox(key="trace_study_result_measure").set_value("T1").run()
    app.selectbox(key="trace_study_result_trace").set_value(2).run()
    assert not app.exception
    assert _numbers(app.dataframe[0].value["Difference"]) == pytest.approx(
        _numbers(row["mean"] for row in _primary(report, "T1")), nan_ok=True
    )
    runs = next(table.value for table in app.dataframe if "Offered" in table.value)
    expected = [row for row in report["runs"] if row["trace"] == 2]
    assert list(runs["Offered"]) == [row["offered"] for row in expected]
    assert list(runs["On time"]) == [row["on_time"] for row in expected]
    assert list(runs["Dropped"]) == [row["dropped"] for row in expected]


def test_outage_and_second_uplink_model_add_their_views() -> None:
    app = _study()
    app.number_input(key="trace_study_seeds").set_value(1).run()
    app.multiselect(key="trace_study_ages").set_value([100]).run()
    app.multiselect(key="trace_study_variants").set_value(["independent", "shared"]).run()
    app.toggle(key="trace_study_with_outage").set_value(True).run()
    app.number_input(key="trace_study_outage_start_s").set_value(2).run()
    app.number_input(key="trace_study_outage_end_s").set_value(6).run()
    assert not app.exception and not app.error
    assert app.metric[0].value == "48"
    assert "2 conditions (all units available, outage)" in _texts(app, "caption")
    _click(_click(app, "freeze"), "run")
    frozen = app.session_state[FROZEN_KEY]
    assert frozen.plan.outages == (Outage(rsu_id="rsu-01", start_us=2_000_000, end_us=6_000_000),)
    report = app.session_state[OUTCOME_KEY].report
    assert len(report["runs"]) == 48
    assert [tab.label for tab in app.tabs][-1] == "Outage"
    assert "`rsu-01` closed to new admissions from 2 s to 6 s" in _texts(app, "caption")
    rankings = next(table.value for table in app.dataframe if "Ranking" in table.value)
    assert len(rankings) == len(report["robustness"])
    counts = next(table.value for table in app.dataframe if "Agree with first" in table.value)
    assert list(counts["Available"]) == [d["available"] for d in report["directions"]]
    assert "Effect of the outage on each rule" in _texts(app)
    assert any("Between traces" in t.value for t in app.dataframe)
    assert "Offered after outage" in next(
        t.value for t in app.dataframe if "Offered in window" in t.value
    )
    assert set(rankings["Condition"]) == {"All units available", "With the planned outage"}
    windows = next(table.value for table in app.dataframe if "Offered in window" in table.value)
    with_outage = [row for row in report["runs"] if row["outage"]]
    assert len(with_outage) == 24
    assert len(windows) == sum(row["variant"] == "independent" for row in with_outage) == 12

    app.selectbox(key="trace_study_result_variant").set_value("shared").run()
    app.selectbox(key="trace_study_result_condition").set_value(True).run()
    assert not app.exception
    shown = [
        row
        for row in report["contrasts"]
        if row["metric"] == "on_time_rate" and row["variant"] == "shared" and row["outage"]
    ]
    assert _numbers(app.dataframe[0].value["Difference"]) == pytest.approx(
        _numbers(row["mean"] for row in shown), nan_ok=True
    )

    # A later, smaller study replaces the views that no longer apply.
    app.multiselect(key="trace_study_variants").set_value(["independent"]).run()
    app.toggle(key="trace_study_with_outage").set_value(False).run()
    _click(_click(app, "freeze"), "run")
    assert [tab.label for tab in app.tabs] == ["Effects", "Traces", "Task classes", "Rankings"]
    assert "Uplink model" not in [box.label for box in app.selectbox]


# -- changed design and stale outcomes ---------------------------------------


def _warnings(app: AppTest, phrase: str) -> list[str]:
    return [item.value for item in app.warning if phrase in item.value]


def test_changed_design_marks_the_frozen_plan_and_the_outcomes_stale() -> None:
    app = _click(_click(_study(), "freeze"), "run")
    first = app.session_state[OUTCOME_KEY].frozen.protocol_sha256
    assert not app.warning

    app.multiselect(key="trace_study_ages").set_value([50]).run()
    (plan_note,) = _warnings(app, "since this plan was frozen")
    (result_note,) = _warnings(app, "since this study ran")
    assert "**load information ages**" in plan_note and "Freeze again" in plan_note
    assert "**load information ages**" in result_note and f"`{first[:12]}`" in result_note
    assert app.button(key="trace_study_run").disabled
    assert app.session_state[OUTCOME_KEY].frozen.protocol_sha256 == first

    # Restoring the value restores both identities.
    app.multiselect(key="trace_study_ages").set_value([50, 200]).run()
    assert not app.warning and not app.button(key="trace_study_run").disabled

    # A setting inside a collapsed section is named too.
    app.selectbox(key="trace_study_primary").set_value("T2").run()
    app.selectbox(key="trace_study_baseline").set_value("random").run()
    (plan_note,) = _warnings(app, "since this plan was frozen")
    assert "**placement rules**" in plan_note and "**primary measure**" in plan_note
    assert "ages" not in plan_note

    # Freezing the new design clears the plan note. The outcomes stay stale until a run.
    _click(app, "freeze")
    second = app.session_state[FROZEN_KEY].protocol_sha256
    assert second != first
    assert not _warnings(app, "since this plan was frozen")
    assert _warnings(app, "since this study ran")
    assert not app.button(key="trace_study_run").disabled
    assert app.session_state[OUTCOME_KEY].frozen.protocol_sha256 == first
    assert app.selectbox(key="trace_study_result_measure").value == "on_time_rate"
    _click(app, "run")
    assert not app.warning
    assert app.session_state[OUTCOME_KEY].frozen.protocol_sha256 == second
    # The new report opens on its own primary measure and baseline.
    assert app.selectbox(key="trace_study_result_measure").value == "T2"
    assert "baseline `random`" in _texts(app, "caption")


def test_incomplete_design_blocks_freezing_and_marks_earlier_work_stale() -> None:
    app = _click(_study(), "freeze")
    app.multiselect(key="trace_study_compared").set_value(["ingress"]).run()
    assert any("Choose at least one placement rule" in item.value for item in app.error)
    assert "`ingress` is the baseline" in _texts(app, "caption")
    assert app.button(key="trace_study_freeze").disabled
    assert app.button(key="trace_study_run").disabled
    assert "the design is incomplete" in _warnings(app, "since this plan was frozen")[0]
    assert not app.metric

    app.multiselect(key="trace_study_compared").set_value(["least-loaded"]).run()
    assert not app.error and not app.warning
    app.toggle(key="trace_study_with_outage").set_value(True).run()
    app.number_input(key="trace_study_outage_end_s").set_value(5).run()
    assert any("must end after it starts" in item.value for item in app.error)
    app.number_input(key="trace_study_outage_end_s").set_value(11).run()
    assert any("within the simulated duration of 10 s" in item.value for item in app.error)
    app.multiselect(key="trace_study_variants").set_value([]).run()
    assert any("Choose at least one uplink model" in item.value for item in app.error)
    assert app.button(key="trace_study_freeze").disabled


def test_plan_over_budget_is_refused_and_the_earlier_plan_stays() -> None:
    app = _click(_study(), "freeze")
    earlier = app.session_state[FROZEN_KEY].protocol_sha256
    app.number_input(key="trace_study_vehicles").set_value(300).run()
    app.number_input(key="trace_study_duration_s").set_value(300).run()
    app.number_input(key="trace_study_rate").set_value(2.0).run()
    assert app.metric[1].value == "180,000"
    (estimate,) = _warnings(app, "above the limit")
    assert "40,000 expected tasks per run" in estimate
    _click(app, "freeze")
    assert any("cannot be frozen" in item.value for item in app.error)
    assert app.session_state[FROZEN_KEY].protocol_sha256 == earlier
    assert app.button(key="trace_study_run").disabled
    assert OUTCOME_KEY not in app.session_state


def test_fewer_than_three_traces_warn_before_the_run() -> None:
    app = _study()
    app.number_input(key="trace_study_traces").set_value(2).run()
    assert _warnings(app, "fewer than three traces")
    _click(_click(app, "freeze"), "run")
    assert all(
        row["interval"] is None for row in app.session_state[OUTCOME_KEY].report["contrasts"]
    )
    assert "Interval low" in app.dataframe[0].value
    chart = effect_figure(
        app.session_state[OUTCOME_KEY].report, "on_time_rate", "independent", False
    )
    assert "with 95% intervals" not in chart.layout.title.text


def _policy() -> bytes:
    ids = [site.rsu_id for site in StudyPlan().rsus()]
    return json.dumps(
        {"format": "traffictwin.placement.v1", "actions": {s: s for s in ids}}
    ).encode()


def _training(seed: int = 100) -> bytes:
    training = [
        grid_mobility(vehicles=5, blocks=4, spacing_m=200, speed_m_s=10, duration_s=30, seed=i)
        for i in (49, 50)
    ]
    record = build_training_manifest(
        policy_name="learned",
        artifact_sha256=hashlib.sha256(_policy()).hexdigest(),
        training_traces=training,
        training_workload_seeds=[seed],
        scenario_fingerprints=["1" * 64],
        training_on_time_rates=[0.6, 0.5],
    )
    return record.model_dump_json().encode()


def _upload(app: AppTest, key: str, data: bytes) -> None:
    app.file_uploader(key="trace_study_" + key).set_value(
        [(f"{key}.json", data, "application/json")]
    ).run()
    assert not app.exception


def test_learned_rule_requires_a_table_and_checks_the_frozen_files() -> None:
    app = _study()
    app.multiselect(key="trace_study_compared").set_value(["least-loaded", "learned"]).run()
    assert app.button(key="trace_study_freeze").disabled
    assert app.button(key="trace_study_run").disabled
    _upload(app, "table", b"{}")
    assert app.error and app.button(key="trace_study_freeze").disabled
    _upload(app, "table", _policy())
    _upload(app, "history", _training(1))
    _click(app, "freeze")
    assert FROZEN_KEY not in app.session_state
    assert "shared_workload_seed" in _texts(app, "error")
    _upload(app, "history", _training())
    _click(_click(app, "freeze"), "run")
    frozen = app.session_state[FROZEN_KEY]
    assert frozen.plan.policies == ("ingress", "least-loaded", "learned")
    assert frozen.policy_sha256 == hashlib.sha256(_policy()).hexdigest()
    assert frozen.training_sha256
    assert app.session_state[OUTCOME_KEY].report["holdout"]["status"] == "NO_OVERLAP_DETECTED"
    assert "Evaluation minus training" in [m.label for m in app.metric]
    assert "Tuning data" in _texts(app, "warning")
    _upload(app, "history", _training(120))
    assert "placement table or training manifest" in _texts(app, "warning")
    assert app.button(key="trace_study_run").disabled
    _upload(app, "table", _policy() + b" ")
    assert "different placement table" in _texts(app, "error")
    assert app.button(key="trace_study_freeze").disabled
    assert frozen == app.session_state[FROZEN_KEY]


def test_learned_table_without_manifest_shows_unverified() -> None:
    app = _study()
    app.multiselect(key="trace_study_compared").set_value(["learned"]).run()
    _upload(app, "table", _policy())
    _click(_click(app, "freeze"), "run")
    assert "Unverified" in _texts(app, "warning")
    assert app.session_state[OUTCOME_KEY].report["holdout"]["status"] == "unverified"


# -- switching views ---------------------------------------------------------


def test_switching_views_keeps_single_trace_and_study_settings() -> None:
    app = _app()
    app.toggle(key="bench_customise").set_value(True).run()
    app.number_input(key="bench_vehicles__grid-small").set_value(20).run()
    app.number_input(key="bench_duration_s__grid-small").set_value(20).run()
    app.number_input(key="bench_first_seed").set_value(77).run()
    app.number_input(key="bench_seed_count").set_value(2).run()
    app.number_input(key="bench_repetitions").set_value(1000).run()
    app.text_input(key="bench_ps_name_0").set_value("mine").run()
    app.selectbox(key="bench_ps_placement_1").set_value("power-of-two").run()
    app.button(key="bench_run").click().run()
    assert not app.exception
    single = _values(app)
    sha = app.session_state["bench_outcome"].report_sha256

    _show(app, STUDY_VIEW)
    app.number_input(key="trace_study_traces").set_value(4).run()
    app.multiselect(key="trace_study_ages").set_value([20]).run()
    app.toggle(key="trace_study_with_margin").set_value(True).run()
    study = _values(app)
    assert not any(key.startswith("bench_") for _, key in study)
    app.run()

    # The single-trace form, its results and its action buttons all come back.
    _show(app, SINGLE_VIEW)
    assert _values(app) == single
    assert app.session_state["bench_outcome"].report_sha256 == sha
    assert len(app.get("download_button")) == 3 and app.get("plotly_chart")
    assert not any("changed since this benchmark ran" in item.value for item in app.warning)
    app.button(key="bench_run").click().run()
    assert not app.exception
    assert app.session_state["bench_outcome"].report_sha256 == sha

    app.run()
    _show(app, STUDY_VIEW)
    assert _values(app) == study
    _click(_click(app, "freeze"), "run")
    _show(_show(app, SINGLE_VIEW), STUDY_VIEW)
    assert app.get("plotly_chart") and not app.warning
    assert not app.button(key="trace_study_run").disabled


def test_study_view_controls_have_distinct_labels() -> None:
    app = _study()
    app.multiselect(key="trace_study_variants").set_value(["independent", "shared"]).run()
    app.toggle(key="trace_study_with_outage").set_value(True).run()
    app.number_input(key="trace_study_outage_start_s").set_value(2).run()
    app.number_input(key="trace_study_outage_end_s").set_value(6).run()
    app.toggle(key="trace_study_with_margin").set_value(True).run()
    _click(_click(app, "freeze"), "run")
    assert [tab.label for tab in app.tabs][-1] == "Outage"
    for kind in ("button", "selectbox", "multiselect", "number_input", "toggle", "expander"):
        labels = [str(item.label).strip().lower() for item in getattr(app, kind)]
        assert all(labels), kind
        assert len(labels) == len(set(labels)), (kind, sorted(labels))
    assert len(_downloads(app)) == len(set(_downloads(app))) == 4


# -- command-line guidance ---------------------------------------------------


def test_command_line_guidance_uses_options_the_cli_declares() -> None:
    import typer

    from traffictwin.env.cli import app as bench_app

    shown = [item.value for item in _study(small=False).code]
    assert HOLDOUT_COMMAND in shown and FCD_COMMAND in shown
    commands = typer.main.get_command(bench_app).commands  # type: ignore[attr-defined]
    for text, name in ((HOLDOUT_COMMAND, "run"), (FCD_COMMAND, "sweep")):
        words = shlex.split(text.replace("\\\n", " "))
        assert words[:3] == ["traffictwin", "bench", name]
        declared = {option for parameter in commands[name].params for option in parameter.opts}
        used = {word for word in words[3:] if word.startswith("--")}
        assert used and used <= declared, sorted(used - declared)
    words = shlex.split(HOLDOUT_COMMAND.replace("\\\n", " "))
    assert words[3:] == [
        "--protocol",
        "plan.json",
        "--policy-artifact",
        "policy.json",
        "--policy-manifest",
        "training.json",
        "--output",
        "results",
    ]
    assert shlex.split(FCD_COMMAND)[3:] == [
        "--fcd",
        "a.xml",
        "--fcd",
        "b.xml",
        "--rsu",
        "100,200",
        "--output",
        "results",
    ]


# -- plan arithmetic and changed settings ------------------------------------


def test_cost_counts_every_factor_and_matches_the_engine(
    plan: StudyPlan, report: dict[str, Any]
) -> None:
    cost = study_cost(plan)
    assert cost.runs == 3 * 1 * 2 * 3 * 2 * 2 == len(report["runs"])
    assert cost.tasks_per_run == 60 and cost.tasks == 72 * 60
    assert cost.over_budget() == []
    without = study_cost(plan.model_copy(update={"outages": ()}))
    assert without.runs == 36
    assert study_cost(StudyPlan()).runs == 36
    large = study_cost(StudyPlan(mobility_seeds=tuple(range(40)), seeds_per_trace=40))
    assert large.runs == 9_600
    assert large.over_budget() == ["4,096 runs", "1,500,000 expected tasks in total"]


def test_changed_settings_names_each_differing_field(plan: StudyPlan) -> None:
    assert changed_settings(plan, plan) == []
    other = plan.model_copy(update={"margin": None, "ages_ms": (0, 50), "outages": ()})
    assert sorted(changed_settings(other, plan)) == ["load information ages", "margin", "outage"]
    assert changed_settings(StudyPlan(first_seed=2), StudyPlan()) == ["first workload seed"]


# -- figures and tables ------------------------------------------------------


def _trace(figure: Any, name: str) -> Any:  # noqa: ANN401 - Plotly objects are untyped
    return next(item for item in figure.data if item.name == name)


def test_effect_figure_labels_units_baseline_and_reported_intervals(
    report: dict[str, Any],
) -> None:
    figure = effect_figure(report, "on_time_rate", "independent", False)
    assert figure.layout.xaxis.title.text == "Load information age (ms)"
    assert figure.layout.yaxis.title.text == "Difference from ingress (rate, 0 to 1 scale)"
    assert "On-time rate relative to ingress" in figure.layout.title.text
    assert "95% intervals" in figure.layout.title.text
    zero = [shape for shape in figure.layout.shapes if shape.type == "line"]
    assert [(shape.y0, shape.y1, shape.line.dash) for shape in zero] == [(0, 0, "dash")]
    assert _trace(figure, "ingress (baseline, zero line)").line.dash == "dash"
    band = [shape for shape in figure.layout.shapes if shape.type == "rect"]
    assert [(shape.y0, shape.y1) for shape in band] == [(-0.02, 0.02)]
    assert list(figure.layout.xaxis.categoryarray) == ["0", "100"]

    symbols = set()
    for policy in ("least-loaded", "random"):
        drawn = _trace(figure, policy)
        symbols.add(drawn.marker.symbol)
        rows = [row for row in _by_age(_primary(report), policy) if row["mean"] is not None]
        assert list(drawn.x) == [str(row["age_ms"]) for row in rows]
        assert list(drawn.y) == [row["mean"] for row in rows]
        for row, above, below in zip(
            rows, drawn.error_y.array, drawn.error_y.arrayminus, strict=True
        ):
            low, high = row["interval"] or (row["mean"], row["mean"])
            assert row["mean"] + above == pytest.approx(high)
            assert row["mean"] - below == pytest.approx(low)
    assert len(symbols) == 2

    # The equivalence declaration applies only to the primary measure.
    other = effect_figure(report, "T1", "independent", False)
    assert not any(shape.type == "rect" for shape in other.layout.shapes)
    # Without a margin in the plan there is no band.
    plain = copy.deepcopy(report)
    plain["protocol"]["plan"]["margin"] = None
    shapes = effect_figure(plain, "on_time_rate", "independent", False).layout.shapes
    assert [shape.type for shape in shapes] == ["line"]


def test_missing_values_stay_blank_and_never_plot_as_zero(report: dict[str, Any]) -> None:
    edited = copy.deepcopy(report)
    fresh, stale = _by_age(_primary(edited), "random")
    fresh.update(mean=0.25, interval=None, p_value=None, holm_p_value=None)
    stale.update(mean=None, interval=None, p_value=None, holm_p_value=None)
    drawn = _trace(effect_figure(edited, "on_time_rate", "independent", False), "random")
    assert list(drawn.x) == ["0"] and list(drawn.y) == [0.25]
    assert list(drawn.error_y.array) == [0.0] and list(drawn.error_y.arrayminus) == [0.0]
    assert "no interval" in drawn.customdata[0]
    assert drawn.mode == "markers"
    table = contrast_rows(_by_age(_primary(edited), "random"))
    assert [row["Difference"] for row in table] == [0.25, None]
    assert all(row["Interval low"] is None and row["p-value"] is None for row in table)

    for row in _primary(edited):
        if row["policy"] == "random":
            row["mean"] = None
    names = [item.name for item in effect_figure(edited, "on_time_rate", "independent", False).data]
    assert "random" not in names and "least-loaded" in names


def test_trace_figure_draws_every_trace_and_highlights_the_chosen_one(
    report: dict[str, Any],
) -> None:
    figure = trace_figure(report, "on_time_rate", "independent", False, 2)
    assert [note.text for note in figure.layout.annotations] == ["least-loaded", "random"]
    assert "on each trace" in figure.layout.title.text
    rows = _by_age(_primary(report), "least-loaded")
    lines = [item for item in figure.data if item.xaxis == "x" and item.legendgroup != "mean"]
    lines = [item for item in lines if item.name != "ingress (baseline, zero line)"]
    assert [item.name for item in lines] == ["Other traces", "Other traces", "Trace 2"]
    assert [item.line.width for item in lines] == [1, 1, 3]
    assert [item.showlegend for item in lines] == [True, False, True]
    assert list(lines[-1].y) == [row["trace_means"][1] for row in rows]
    assert list(lines[0].y) == [row["trace_means"][0] for row in rows]
    mean = next(item for item in figure.data if item.legendgroup == "mean" and item.xaxis == "x")
    assert list(mean.y) == [row["mean"] for row in rows if row["mean"] is not None]
    assert any(shape.y0 == 0 == shape.y1 for shape in figure.layout.shapes)


def test_run_figure_shows_one_point_for_every_run_on_the_trace(report: dict[str, Any]) -> None:
    figure = run_figure(report, 3, "shared", True)
    assert figure.layout.yaxis.title.text == "On-time rate (0 to 1 scale)"
    assert figure.layout.title.text == "On-time rate of every run on trace 3"
    assert [item.name for item in figure.data] == ["ingress (baseline)", "least-loaded", "random"]
    assert not figure.layout.shapes
    for item, policy in zip(figure.data, report["protocol"]["plan"]["policies"], strict=True):
        runs = [
            row
            for row in report["runs"]
            if (row["trace"], row["variant"], row["outage"], row["policy"])
            == (3, "shared", True, policy)
        ]
        assert len(runs) == 2 and item.mode == "markers"
        assert sorted(item.y) == sorted(row["on_time_rate"] for row in runs)
        assert sorted(tuple(point) for point in item.customdata) == sorted(
            (row["seed"], row["on_time"], row["offered"], row["dropped"]) for row in runs
        )


def test_class_figure_has_one_panel_for_each_task_class(report: dict[str, Any]) -> None:
    figure = class_figure(report, "independent", False)
    assert [note.text for note in figure.layout.annotations] == ["Class T1", "Class T2", "Class T3"]
    assert figure.layout.yaxis.title.text == "Difference from ingress (rate, 0 to 1 scale)"
    for axis, name in (("x", "T1"), ("x2", "T2"), ("x3", "T3")):
        rows = _by_age(_primary(report, name), "least-loaded")
        drawn = [item for item in figure.data if item.name == "least-loaded" and item.xaxis == axis]
        valued = [row["mean"] for row in rows if row["mean"] is not None]
        assert [list(item.y) for item in drawn] == ([valued] if valued else [])


def test_ranking_and_crossover_tables_keep_ties_blanks_and_brackets() -> None:
    rows = ranking_rows(
        {
            "robustness": [
                {
                    "age_ms": 50,
                    "variant": "shared",
                    "outage": True,
                    "ranking": ["ingress = random", "least-loaded"],
                    "rank_agreement": -1.0,
                    "sign_agreement": None,
                }
            ]
        }
    )
    assert rows == [
        {
            "Uplink model": "Shared uplinks",
            "Condition": "With the planned outage",
            "Age (ms)": 50,
            "Ranking": "ingress = random > least-loaded",
            "Rank agreement": -1.0,
            "Sign agreement": None,
        }
    ]
    crossing = {
        "policy": "random",
        "variant": "independent",
        "outage": False,
        "status": "reversal observed",
        "brackets": [[0, 50], [200, 500]],
        "supported_brackets": [],
    }
    (plain,) = crossover_rows({"crossovers": [crossing]})
    assert plain == {
        "Placement rule": "random",
        "Uplink model": "Independent uplinks",
        "Condition": "All units available",
        "Reading": "reversal observed",
        "Observed sign change": "0 to 50 ms, 200 to 500 ms",
        "Supported endpoints": "none",
    }
    (extended,) = crossover_rows(
        {"crossovers": [crossing | {"brackets": [[0, 50]], "supported_brackets": [[0, 200]]}]}
    )
    assert extended["Observed sign change"] == "0 to 50 ms"
    assert extended["Supported endpoints"] == "0 to 200 ms"


def test_report_tables_follow_the_report(report: dict[str, Any]) -> None:
    assert len(ranking_rows(report)) == len(report["robustness"])
    assert len(crossover_rows(report)) == len(report["crossovers"])
    rows = _primary(report)
    table = contrast_rows(rows, with_measure=True)
    assert [row["Measure"] for row in table] == ["On-time rate"] * len(rows)
    assert [row["Holm p-value"] for row in table] == [row["holm_p_value"] for row in rows]
    assert [(row["Interval low"], row["Interval high"]) for row in table] == [
        tuple(row["interval"]) if row["interval"] else (None, None) for row in rows
    ]
