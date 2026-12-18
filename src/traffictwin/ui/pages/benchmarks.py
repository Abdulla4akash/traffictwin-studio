"""Benchmarks: run and compare policy sets on the open simulation core.

Every policy set runs on the same matched seeds of one built-in synthetic scenario,
so the comparison with the baseline is paired. The page offers only the packaged
baseline policies; your own ``module:Class`` policies run from the command line.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from traffictwin.env.model import EVIDENCE_LABEL, EXTENDED_LIMITATIONS, LIMITATIONS
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES, PeerIfAvailable
from traffictwin.env.scenarios import SCENARIOS
from traffictwin.ui.benchmark_charts import (
    metric_by_policy_figure,
    paired_difference_figure,
    paired_seed_figure,
)
from traffictwin.ui.benchmark_studio import (
    MAX_DURATION_S,
    MAX_FIRST_SEED,
    MAX_PEER_MBPS,
    MAX_PEER_RANGE_M,
    MAX_POLICY_SETS,
    MAX_RATE,
    MAX_REPETITIONS,
    MAX_SCALING_DELAY_S,
    MAX_SEEDS,
    MAX_STATE_AGE_MS,
    MAX_UNITS,
    MAX_VEHICLES,
    MAX_WAITING_SPACES,
    METRIC_LABELS,
    MIN_DURATION_S,
    MIN_PEER_RANGE_M,
    MIN_POLICY_SETS,
    MIN_RATE,
    MIN_REPETITIONS,
    SCOPE_STATEMENT,
    BenchmarkConfig,
    BenchmarkFailure,
    BenchmarkInputError,
    BenchmarkOutcome,
    check_budget,
    comparison_rows,
    default_policy_sets,
    execute_benchmark,
    expected_tasks_per_run,
    load_export,
    parse_config,
    preset_defaults,
    scenario_overrides,
    summary_rows,
    verify_export,
)
from traffictwin.ui.study_panel import render_study_panel

PREFIX = "bench_"
RESULT_KEY = f"{PREFIX}outcome"
VERIFY_KEY = f"{PREFIX}verification"
# Scenario fields a loaded export recorded as overrides: {"preset": str, "fields": [...]}.
EXPLICIT_KEY = f"{PREFIX}explicit_overrides"
CUSTOM_POLICY_COMMAND = (
    "traffictwin bench run --output bench-my-policy --scenario grid-small \\\n"
    "  --first-seed 1 --seeds 10 \\\n"
    "  --policy ingress=always-offload/ingress/fixed \\\n"
    "  --policy mine=always-offload/my_policy:MyPlacement/fixed"
)
CONFIDENCE_LEVELS = (0.80, 0.90, 0.95, 0.99)
SINGLE_VIEW, STUDY_VIEW = "Single trace", "Trace study"
VIEW_KEY = f"{PREFIX}view"
# Streamlit refuses a script-assigned value for the view control once it is drawn, and
# for buttons, downloads and the uploader at any time.
_UNASSIGNABLE_KEYS = frozenset(
    f"{PREFIX}{name}"
    for name in (
        "view",
        "run",
        "load",
        "verify",
        "verify_upload",
        "download_json",
        "download_csv",
        "download_md",
    )
)
OVERRIDE_FIELDS = (
    "vehicles",
    "duration_s",
    "arrival_rate_per_vehicle_s",
    "units",
    "max_units",
    "waiting_spaces",
    "state_age_ms",
    "scaling_delay_s",
)


def _key(name: str, preset: str | None = None) -> str:
    return f"{PREFIX}{name}" if preset is None else f"{PREFIX}{name}__{preset}"


def _doc(registry: Any, name: str) -> str:  # noqa: ANN401 - policy registry
    return (registry[name].__doc__ or "").strip().splitlines()[0]


def render() -> None:
    """Render the benchmark builder, the latest results and reproduction checks."""

    st.title("Benchmarks")
    st.caption(
        f"**{EVIDENCE_LABEL}** · TrafficTwin open simulation core (`traffictwin.env`). "
        "Policy sets run on identical vehicles and tasks for each seed, and every one is "
        "compared with the first (the baseline)."
    )
    st.info(SCOPE_STATEMENT)
    view = st.segmented_control(
        "Benchmark view",
        (SINGLE_VIEW, STUDY_VIEW),
        default=SINGLE_VIEW,
        required=True,
        key=VIEW_KEY,
        help="Single trace compares policy sets on one set of vehicle paths. Trace study "
        "repeats a placement comparison on independent traces and load information ages.",
    )
    if view == STUDY_VIEW:
        _keep_single_trace_settings()
        render_study_panel()
        return
    with st.expander("Model limitations"):
        limitations = st.empty()
        st.caption(
            "Only the packaged baseline policies can be chosen here. To benchmark your own "
            "policy code, run this on your own machine from the folder that holds "
            "`my_policy.py` (with a class `MyPlacement`). The first `--policy` is the ingress "
            "baseline, and `--output` must name a new directory."
        )
        st.code(CUSTOM_POLICY_COMMAND, language="bash")

    config = _configuration()
    if isinstance(config, BenchmarkConfig):
        limitations.write(EXTENDED_LIMITATIONS if config.scenario.peer else LIMITATIONS)
    st.divider()
    _run_controls(config)
    outcome = st.session_state.get(RESULT_KEY)
    if isinstance(outcome, BenchmarkOutcome):
        st.divider()
        _results(outcome, config)
    st.divider()
    _reproduce()


def _keep_single_trace_settings() -> None:
    """Hold the single-trace form values while the trace study hides its widgets.

    Streamlit forgets a widget's value when a run does not draw it. Assigning each value
    back turns it into ordinary session state, which the form reads when it returns.
    """

    for key in list(st.session_state):
        if isinstance(key, str) and key.startswith(PREFIX) and key not in _UNASSIGNABLE_KEYS:
            st.session_state[key] = st.session_state[key]


# -- configuration -----------------------------------------------------------


def _default(key: str, value: Any) -> str:  # noqa: ANN401 - widget value
    """Seed a widget's value once, so loading an export can overwrite it safely."""

    st.session_state.setdefault(key, value)
    return key


def _configuration() -> BenchmarkConfig | BenchmarkInputError:
    st.subheader("1. Scenario")
    presets = list(SCENARIOS)
    preset = st.selectbox(
        "Built-in scenario",
        presets,
        key=_default(_key("preset"), presets[0]),
        format_func=lambda name: f"{name}: {preset_defaults(name).description}",
    )
    defaults = preset_defaults(preset)
    customise = st.toggle(
        "Adjust scenario settings",
        key=_default(_key("customise"), False),
        help="Change the load and capacity of the preset grid. Street layout stays the same.",
    )
    values: dict[str, Any] = {}
    mobility_seed = 0
    if customise:
        cells = st.columns(3)
        fields: tuple[tuple[str, str, Any, Any, dict[str, Any]], ...] = (
            ("vehicles", "Vehicles", 1, MAX_VEHICLES, {}),
            ("duration_s", "Duration (s)", MIN_DURATION_S, MAX_DURATION_S, {}),
            (
                "arrival_rate_per_vehicle_s",
                "Tasks per vehicle per second",
                MIN_RATE,
                MAX_RATE,
                {"step": 0.05, "format": "%.2f"},
            ),
            ("units", "Starting compute units per RSU", 1, MAX_UNITS, {}),
            ("max_units", "Maximum compute units per RSU", 1, MAX_UNITS, {}),
            (
                "waiting_spaces",
                "Waiting spaces per RSU",
                0,
                MAX_WAITING_SPACES,
                {"help": "Queue capacity, separate from compute capacity."},
            ),
            ("state_age_ms", "Load information age (ms)", 0, MAX_STATE_AGE_MS, {}),
            ("scaling_delay_s", "Scaling delay (s)", 0, MAX_SCALING_DELAY_S, {}),
        )
        for position, (name, label, low, high, extra) in enumerate(fields):
            start = getattr(defaults, name)
            start = float(start) if isinstance(low, float) else int(start)
            values[name] = cells[position % 3].number_input(
                label, low, high, key=_default(_key(name, preset), start), **extra
            )
        mobility_seed = int(
            cells[len(fields) % 3].number_input(
                "Mobility seed",
                0,
                MAX_FIRST_SEED,
                key=_default(_key("mobility_seed", preset), 0),
                help="Changes vehicle paths. It is fixed for all runs in a benchmark.",
            )
        )
    else:
        st.caption(
            f"{defaults.vehicles} vehicles · {defaults.rsus} roadside units · "
            f"{defaults.duration_s} s · {defaults.arrival_rate_per_vehicle_s:g} tasks per "
            "vehicle per second"
        )

    st.subheader("2. Policy sets")
    st.caption(
        "The first policy set is the baseline. Each set combines a vehicle offloading policy, "
        "an RSU placement rule and a compute scaling rule."
    )
    count = int(
        st.number_input(
            "Number of policy sets",
            MIN_POLICY_SETS,
            MAX_POLICY_SETS,
            key=_default(_key("policy_count"), 3),
        )
    )
    starting = default_policy_sets()
    policy_sets: list[dict[str, str]] = []
    for index in range(count):
        row = starting[index] if index < len(starting) else None
        columns = st.columns(4)
        name = columns[0].text_input(
            "Baseline name" if index == 0 else f"Policy set {index + 1} name",
            key=_default(_key(f"ps_name_{index}"), row.name if row else f"set-{index + 1}"),
        )
        chosen: dict[str, str] = {"name": name}
        for column, (slot, label, registry, fallback) in zip(
            columns[1:],
            (
                ("vehicle", "Vehicle policy", VEHICLE_POLICIES, "always-offload"),
                ("placement", "Placement", PLACEMENTS, "least-loaded"),
                ("scaling", "Scaling", SCALINGS, "fixed"),
            ),
            strict=True,
        ):
            chosen[slot] = column.selectbox(
                f"{label} · {'baseline' if index == 0 else f'set {index + 1}'}",
                list(registry),
                key=_default(_key(f"ps_{slot}_{index}"), getattr(row, slot) if row else fallback),
                help="; ".join(f"{n}: {_doc(registry, n)}" for n in registry),
            )
        policy_sets.append(chosen)

    loaded = st.session_state.get(EXPLICIT_KEY)
    explicit = (
        loaded["fields"] if isinstance(loaded, dict) and loaded.get("preset") == preset else ()
    )
    scenario = scenario_overrides(preset, values, mobility_seed, explicit=explicit)
    if any(item["vehicle"] == PeerIfAvailable.name for item in policy_sets):
        st.caption(
            "All peer-if-available policies share these simulated settings. Each task uses "
            "the nearest idle vehicle in range that remains present through upload and "
            "execution. If none qualifies, the task runs locally."
        )
        left, right = st.columns(2)
        scenario["peer"] = {
            "range_m": left.number_input(
                "Peer range (m)",
                MIN_PEER_RANGE_M,
                MAX_PEER_RANGE_M,
                key=_default(_key("peer_range_m"), 100.0),
            ),
            "mbps": right.number_input(
                "Peer upload rate (Mbps)",
                1,
                MAX_PEER_MBPS,
                key=_default(_key("peer_mbps"), 10),
            ),
        }

    st.subheader("3. Seeds and statistics")
    left, right = st.columns(2)
    first_seed = left.number_input(
        "First seed", 0, MAX_FIRST_SEED, key=_default(_key("first_seed"), 1)
    )
    seed_count = right.number_input(
        "Matched seeds",
        1,
        MAX_SEEDS,
        key=_default(_key("seed_count"), 10),
        help="Intervals and p-values need at least three seeds.",
    )
    with st.expander("Statistical settings"):
        confidence = st.selectbox(
            "Interval confidence",
            CONFIDENCE_LEVELS,
            key=_default(_key("confidence"), 0.95),
            format_func=lambda value: f"{value:.0%}",
        )
        repetitions = st.number_input(
            "Bootstrap repetitions",
            MIN_REPETITIONS,
            MAX_REPETITIONS,
            step=1000,
            key=_default(_key("repetitions"), 10_000),
        )
        resampling_seed = st.number_input(
            "Resampling seed", 0, 2**31 - 1, key=_default(_key("resampling_seed"), 20_260_720)
        )
        st.caption(
            "Interval: paired percentile bootstrap of the mean difference. Test: two-sided "
            "paired sign-flip test (exact up to 16 seeds). Not adjusted for multiple comparisons."
        )
    try:
        return parse_config(
            {
                "scenario": scenario,
                "policy_sets": policy_sets,
                "first_seed": int(first_seed),
                "seed_count": int(seed_count),
                "confidence": float(confidence),
                "repetitions": int(repetitions),
                "resampling_seed": int(resampling_seed),
            }
        )
    except BenchmarkInputError as exc:
        return exc


# -- running -----------------------------------------------------------------


def _run_controls(config: BenchmarkConfig | BenchmarkInputError) -> None:
    if isinstance(config, BenchmarkInputError):
        st.error(f"Fix the settings before running: {config}")
        st.button("Run benchmark", key=_key("run"), type="primary", disabled=True)
        return
    try:
        per_run = expected_tasks_per_run(config.scenario)
        check_budget(config)
        problem = None
    except BenchmarkInputError as exc:
        per_run, problem = 0.0, str(exc)
    if problem:
        st.error(problem)
    else:
        st.caption(
            f"{config.run_count} runs ({len(config.policy_sets)} policy sets × "
            f"{config.seed_count} seeds {config.seeds[0]}–{config.seeds[-1]}), about "
            f"{per_run:,.0f} tasks per run."
        )
    if not st.button("Run benchmark", key=_key("run"), type="primary", disabled=bool(problem)):
        return
    bar = st.progress(0.0, text="Starting")

    def progress(done: int, total: int, name: str, seed: int) -> None:
        bar.progress(done / total, text=f"Run {done} of {total}: {name}, seed {seed}")

    outcome = execute_benchmark(config, progress=progress)
    bar.empty()
    if isinstance(outcome, BenchmarkFailure):
        _failure(outcome)
        return
    st.session_state[RESULT_KEY] = outcome
    st.success(f"Finished {config.run_count} runs in {outcome.elapsed_s:.1f} s.")


def _failure(failure: BenchmarkFailure) -> None:
    st.error(failure.message)
    if failure.detail:
        with st.expander("Advanced: benchmark error details"):
            st.code(failure.detail, language=None)


# -- results -----------------------------------------------------------------


def _results(outcome: BenchmarkOutcome, current: BenchmarkConfig | BenchmarkInputError) -> None:
    report = outcome.report
    st.subheader("Results")
    if not isinstance(current, BenchmarkConfig) or current != outcome.config:
        st.warning(
            "The settings above have changed since this benchmark ran. The results below "
            "belong to the earlier settings; run again to update them."
        )
    scenario = report["scenario"]
    tasks = report["tasks_per_seed"]
    columns = st.columns(4)
    columns[0].metric("Scenario", scenario["name"])
    columns[1].metric("Runs", outcome.config.run_count)
    columns[2].metric("Matched seeds", len(report["seeds"]))
    columns[3].metric("Tasks per seed", f"{min(tasks):,.0f}–{max(tasks):,.0f}")
    st.caption(scenario["description"])
    st.caption(report["limitations"])
    if (peer := outcome.config.scenario.peer) is not None:
        st.caption(
            f"Peer range {peer.range_m} m and upload rate {peer.mbps} Mbps. "
            "Peer (V2V) counts tasks sent to another vehicle. For peer-if-available, "
            "Local counts fallbacks when no eligible peer was available. "
            "Offloaded includes both V2I and V2V decisions."
        )
    if len(report["seeds"]) < 3:
        st.warning("Fewer than three seeds: differences are shown without intervals or p-values.")

    st.markdown("**Summary** (rates are means of per-seed rates; counts are totals)")
    st.dataframe(
        summary_rows(outcome),
        hide_index=True,
        width="stretch",
        column_config={
            "On-time rate": st.column_config.NumberColumn(format="%.4f"),
            "Drop rate": st.column_config.NumberColumn(format="%.4f"),
            "Offload share": st.column_config.NumberColumn(format="%.4f"),
            "Forward share": st.column_config.NumberColumn(format="%.4f"),
            "Mean latency (ms)": st.column_config.NumberColumn(format="%.1f"),
            "P95 latency (ms)": st.column_config.NumberColumn(format="%.1f"),
            "Unit-seconds": st.column_config.NumberColumn(format="%.0f"),
        },
    )
    with st.expander("What each measure divides by"):
        for key, text in outcome.denominators.items():
            st.markdown(f"- **{key}**: {text}")

    metric = st.selectbox(
        "Compare on",
        list(METRIC_LABELS),
        key=_key("metric"),
        format_func=lambda key: METRIC_LABELS[key],
    )
    st.plotly_chart(paired_difference_figure(outcome, metric), width="stretch")
    st.dataframe(
        comparison_rows(outcome, metric),
        hide_index=True,
        width="stretch",
        column_config={
            name: st.column_config.NumberColumn(format="%+.4f")
            for name in ("Mean difference", "Interval low", "Interval high")
        }
        | {"p-value": st.column_config.NumberColumn(format="%.4f")},
    )
    st.caption(
        f"Differences are each policy set minus `{report['baseline']}` on the same seeds, at "
        f"{report['method']['confidence']:.0%} confidence with "
        f"{report['method']['repetitions']:,} bootstrap repetitions. Not adjusted for "
        "multiple comparisons. A significant difference here describes this simulated "
        "scenario only."
    )
    left, right = st.columns(2)
    left.plotly_chart(metric_by_policy_figure(outcome, metric), width="stretch")
    right.plotly_chart(paired_seed_figure(outcome, metric), width="stretch")

    with st.expander("Every run, with counts"):
        st.dataframe(outcome.per_seed_rows(), hide_index=True, width="stretch")
        reasons = {
            name: sum((sum(row.values()) for row in rows), 0)
            for name, rows in outcome.drop_reasons.items()
        }
        if any(reasons.values()):
            st.caption(
                "Drop reasons: "
                + "; ".join(
                    f"{name}: "
                    + ", ".join(
                        f"{reason} {sum(row.get(reason, 0) for row in rows)}"
                        for reason in sorted({key for row in rows for key in row})
                    )
                    for name, rows in outcome.drop_reasons.items()
                    if reasons[name]
                )
            )

    st.markdown("**Export and reproduce**")
    stem = f"benchmark-{scenario['name']}-{outcome.config.fingerprint()[:12]}"
    downloads = st.columns(3)
    downloads[0].download_button(
        "Download JSON",
        outcome.export_json(),
        file_name=f"{stem}.json",
        mime="application/json",
        key=_key("download_json"),
        help="Full record. Upload it below to re-run and check exact reproduction.",
    )
    downloads[1].download_button(
        "Download CSV",
        outcome.export_csv(),
        file_name=f"{stem}.csv",
        mime="text/csv",
        key=_key("download_csv"),
    )
    downloads[2].download_button(
        "Download Markdown",
        outcome.export_markdown(),
        file_name=f"{stem}.md",
        mime="text/markdown",
        key=_key("download_md"),
    )
    st.code(
        "\n".join(
            [
                f"configuration_sha256: {outcome.config.fingerprint()}",
                f"report_sha256:        {outcome.report_sha256}",
                f"scenario_fingerprint: {scenario['fingerprint']}",
                f"model_version:        {report['model_version']}",
                f"seeds:                {', '.join(str(s) for s in report['seeds'])}",
            ]
        ),
        language=None,
    )
    st.caption(
        "The same configuration gives the same report on the same software version. "
        f"Run time ({outcome.elapsed_s:.1f} s here) is not part of the record."
    )


# -- reproduction ------------------------------------------------------------


def _apply_export_settings() -> None:
    uploaded = st.session_state.get(_key("verify_upload"))
    if uploaded is None:
        st.session_state[VERIFY_KEY] = BenchmarkFailure("Choose an exported JSON file first.")
        return
    try:
        config, _ = load_export(uploaded.getvalue())
    except BenchmarkInputError as exc:
        st.session_state[VERIFY_KEY] = BenchmarkFailure(str(exc))
        return
    if config.confidence not in CONFIDENCE_LEVELS:
        st.session_state[VERIFY_KEY] = BenchmarkFailure(
            "This confidence level cannot be loaded into the form. Use Re-run and compare. "
            "Your current settings were not changed."
        )
        return
    # Check the same scenario and workload limits the Run button uses before touching any
    # widget, so a settings file the page cannot run never replaces the user's choices.
    try:
        check_budget(config)
    except BenchmarkInputError as exc:
        st.session_state[VERIFY_KEY] = BenchmarkFailure(
            "These settings cannot be loaded. "
            f"{str(exc).rstrip('.')}. Your current settings were not changed."
        )
        return
    scenario = config.scenario
    preset = scenario.preset
    state = st.session_state
    state[_key("preset")] = preset
    overrides = {name: getattr(scenario, name) for name in OVERRIDE_FIELDS}
    customised = any(value is not None for value in overrides.values()) or bool(
        scenario.mobility_seed
    )
    state[_key("customise")] = customised
    # An export may record an override equal to the preset value. Keep it as an override,
    # so the form rebuilds the export's exact configuration and fingerprint.
    state[EXPLICIT_KEY] = {
        "preset": preset,
        "fields": sorted(name for name, value in overrides.items() if value is not None),
    }
    defaults = preset_defaults(preset)
    for name, value in overrides.items():
        chosen = value if value is not None else getattr(defaults, name)
        state[_key(name, preset)] = (
            float(chosen) if name == "arrival_rate_per_vehicle_s" else int(chosen)
        )
    state[_key("mobility_seed", preset)] = scenario.mobility_seed
    if scenario.peer is not None:
        state[_key("peer_range_m")] = scenario.peer.range_m
        state[_key("peer_mbps")] = scenario.peer.mbps
    state[_key("policy_count")] = len(config.policy_sets)
    for index, item in enumerate(config.policy_sets):
        state[_key(f"ps_name_{index}")] = item.name
        state[_key(f"ps_vehicle_{index}")] = item.vehicle
        state[_key(f"ps_placement_{index}")] = item.placement
        state[_key(f"ps_scaling_{index}")] = item.scaling
    state[_key("first_seed")] = config.first_seed
    state[_key("seed_count")] = config.seed_count
    state[_key("confidence")] = config.confidence
    state[_key("repetitions")] = config.repetitions
    state[_key("resampling_seed")] = config.resampling_seed
    state[VERIFY_KEY] = "loaded"


def _reproduce() -> None:
    st.subheader("Reproduce an exported benchmark")
    st.caption(
        "Upload a JSON file downloaded from this page. Re-running it repeats every run with "
        "the recorded settings and compares the new report with the exported one, field by "
        "field. Nothing is written to disk."
    )

    def clear_verdict() -> None:
        st.session_state.pop(VERIFY_KEY, None)

    uploaded = st.file_uploader(
        "Exported benchmark JSON", type=["json"], key=_key("verify_upload"), on_change=clear_verdict
    )
    left, right = st.columns(2)
    left.button(
        "Load its settings into the form", key=_key("load"), on_click=_apply_export_settings
    )
    if right.button("Re-run and compare", key=_key("verify")):
        if uploaded is None:
            st.session_state[VERIFY_KEY] = BenchmarkFailure("Choose an exported JSON file first.")
        else:
            bar = st.progress(0.0, text="Re-running")

            def progress(done: int, total: int, name: str, seed: int) -> None:
                bar.progress(done / total, text=f"Run {done} of {total}: {name}, seed {seed}")

            st.session_state[VERIFY_KEY] = verify_export(uploaded.getvalue(), progress=progress)
            bar.empty()
    result = st.session_state.get(VERIFY_KEY)
    if result is None:
        return
    if result == "loaded":
        st.success(
            "Settings loaded. Results have not been verified. "
            "Choose Re-run and compare to check them against the exported report."
        )
        st.session_state[VERIFY_KEY] = None
        return
    if isinstance(result, BenchmarkFailure):
        _failure(result)
        return
    if result.software_note:
        st.info(result.software_note)
    if result.matches:
        st.success(f"Exact match: the re-run report has SHA-256 `{result.actual_sha256}`.")
    else:
        st.warning(
            "The re-run differs from the export. "
            f"Report hashes (exported `{result.expected_sha256[:16]}…`, "
            f"now `{result.actual_sha256[:16]}…`)."
        )
        if result.differences:
            st.code("\n".join(result.differences), language=None)
