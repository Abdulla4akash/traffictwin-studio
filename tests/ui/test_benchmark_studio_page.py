"""Benchmarks page rendered on its own through Streamlit AppTest."""

from __future__ import annotations

import json

from streamlit.testing.v1 import AppTest

from traffictwin.ui.benchmark_studio import EXPORT_SCHEMA, SCOPE_STATEMENT

TIMEOUT = 60


def _page() -> None:
    from traffictwin.ui.pages.benchmarks import render

    render()


def _app() -> AppTest:
    app = AppTest.from_function(_page, default_timeout=TIMEOUT).run()
    assert not app.exception
    return app


def _small(app: AppTest, *, seeds: int = 3) -> AppTest:
    app.toggle(key="bench_customise").set_value(True).run()
    app.number_input(key="bench_vehicles__grid-small").set_value(20).run()
    app.number_input(key="bench_duration_s__grid-small").set_value(20).run()
    app.number_input(key="bench_seed_count").set_value(seeds).run()
    app.number_input(key="bench_repetitions").set_value(1000).run()
    assert not app.exception
    return app


def _texts(app: AppTest) -> str:
    parts = [
        getattr(e, "value", "")
        for kind in ("markdown", "caption", "info", "code")
        for e in app.get(kind)
    ]
    return "\n".join(str(part) for part in parts)


def test_page_opens_with_cli_defaults_and_scope_statement() -> None:
    app = _app()
    assert app.title[0].value == "Benchmarks"
    assert any(info.value == SCOPE_STATEMENT for info in app.info)
    assert app.selectbox(key="bench_preset").value == "grid-small"
    assert app.number_input(key="bench_policy_count").value == 3
    names = [app.text_input(key=f"bench_ps_name_{i}").value for i in range(3)]
    assert names == ["ingress", "least-loaded", "reactive"]
    assert app.selectbox(key="bench_ps_scaling_2").value == "reactive"
    assert "30 runs (3 policy sets × 10 seeds 1–10)" in _texts(app)
    assert not app.button(key="bench_run").disabled
    assert not app.get("dataframe")


def test_policy_choices_are_only_packaged_baselines() -> None:
    app = _app()
    assert app.selectbox(key="bench_ps_vehicle_0").options == [
        "always-local",
        "always-offload",
        "local-if-feasible",
        "random-offload",
        "peer-if-available",
    ]
    assert set(app.selectbox(key="bench_ps_placement_0").options) == {
        "ingress",
        "least-loaded",
        "power-of-two",
        "random",
    }
    assert app.selectbox(key="bench_ps_scaling_0").options == [
        "fixed",
        "max",
        "reactive",
        "proactive",
    ]


def test_run_shows_results_counts_charts_and_identity() -> None:
    app = _small(_app())
    app.button(key="bench_run").click().run()
    assert not app.exception
    assert any("Finished 9 runs" in s.value for s in app.success)
    assert app.get("plotly_chart")
    summary = app.dataframe[0].value
    assert list(summary["Policy set"]) == ["ingress", "least-loaded", "reactive"]
    assert (summary["Tasks (all seeds)"] > 0).all()
    assert (
        summary["On time"] + summary["Late"] + summary["Dropped"] + summary["Unfinished"]
        == summary["Tasks (all seeds)"]
    ).all()
    text = _texts(app)
    assert "report_sha256:" in text and "configuration_sha256:" in text
    assert "not adjusted" in text.lower() or "Not adjusted" in text
    assert len(app.get("download_button")) == 3
    app.selectbox(key="bench_metric").set_value("p95_latency_ms").run()
    assert not app.exception and app.get("plotly_chart")
    app.number_input(key="bench_first_seed").set_value(50).run()
    assert any("changed since this benchmark ran" in w.value for w in app.warning)


def test_invalid_names_and_oversized_runs_disable_running() -> None:
    app = _app()
    app.text_input(key="bench_ps_name_1").set_value("INGRESS").run()
    assert any("names must differ" in e.value for e in app.error)
    assert app.button(key="bench_run").disabled
    app.text_input(key="bench_ps_name_1").set_value("least-loaded").run()
    assert not app.error
    app.toggle(key="bench_customise").set_value(True).run()
    app.number_input(key="bench_vehicles__grid-small").set_value(300).run()
    app.number_input(key="bench_duration_s__grid-small").set_value(300).run()
    assert any("page limit" in e.value for e in app.error)
    assert app.button(key="bench_run").disabled
    app.number_input(key="bench_units__grid-small").set_value(9).run()
    assert any("must not exceed the maximum" in e.value for e in app.error)


def test_two_seeds_warn_that_intervals_are_missing() -> None:
    app = _small(_app(), seeds=2)
    app.button(key="bench_run").click().run()
    assert any("Fewer than three seeds" in w.value for w in app.warning)


def test_export_reloads_and_reproduces_exactly() -> None:
    from traffictwin.ui.benchmark_studio import execute_benchmark, parse_config

    outcome = execute_benchmark(
        parse_config(
            {
                "scenario": {"preset": "grid-rush", "vehicles": 20, "duration_s": 15},
                "policy_sets": [
                    {"name": "base", "vehicle": "local-if-feasible"},
                    {"name": "p2", "placement": "power-of-two", "scaling": "max"},
                ],
                "first_seed": 11,
                "seed_count": 3,
                "repetitions": 1000,
                "confidence": 0.9,
            }
        )
    )
    exported = outcome.export_json().encode()  # type: ignore[union-attr]
    assert json.loads(exported)["schema"] == EXPORT_SCHEMA
    app = _app()
    app.file_uploader(key="bench_verify_upload").set_value(
        ("benchmark.json", exported, "application/json")
    ).run()
    app.button(key="bench_verify").click().run()
    assert not app.exception
    assert any("Exact match" in s.value for s in app.success)

    app.button(key="bench_load").click().run()
    assert not app.exception
    assert any("Settings loaded" in s.value for s in app.success)
    assert app.selectbox(key="bench_preset").value == "grid-rush"
    assert app.toggle(key="bench_customise").value
    assert app.number_input(key="bench_vehicles__grid-rush").value == 20
    assert app.number_input(key="bench_policy_count").value == 2
    assert app.text_input(key="bench_ps_name_0").value == "base"
    assert app.selectbox(key="bench_ps_placement_1").value == "power-of-two"
    assert app.number_input(key="bench_first_seed").value == 11
    assert app.selectbox(key="bench_confidence").value == 0.9
    app.button(key="bench_run").click().run()
    assert not app.exception
    assert outcome.report_sha256 in _texts(app)  # type: ignore[union-attr]


def test_bad_upload_fails_gracefully() -> None:
    app = _app()
    app.button(key="bench_verify").click().run()
    assert any("Choose an exported JSON file" in e.value for e in app.error)
    app.file_uploader(key="bench_verify_upload").set_value(
        ("other.json", b'{"schema": "something-else"}', "application/json")
    ).run()
    app.button(key="bench_verify").click().run()
    assert not app.exception
    assert any("not a Benchmarks page export" in e.value for e in app.error)
    app.button(key="bench_load").click().run()
    assert any("not a Benchmarks page export" in e.value for e in app.error)


def _controls(app: AppTest) -> dict[tuple[str, str], object]:
    return {
        (kind, str(widget.key)): widget.value
        for kind in ("selectbox", "toggle", "number_input", "text_input")
        for widget in app.get(kind)
    }


def _resealed(exported: bytes, **scenario: object) -> bytes:
    """Edit the export's scenario and update its configuration hash to match."""

    from traffictwin.ui.benchmark_studio import BenchmarkConfig

    payload = json.loads(exported)
    payload["config"]["scenario"].update(scenario)
    payload["config_sha256"] = BenchmarkConfig.model_validate(payload["config"]).fingerprint()
    return json.dumps(payload).encode()


def test_unrunnable_export_settings_leave_the_form_unchanged() -> None:
    """An export the page could not run is refused before any control is replaced."""

    from traffictwin.ui.benchmark_studio import execute_benchmark, load_export, parse_config
    from traffictwin.ui.pages.benchmarks import EXPLICIT_KEY

    outcome = execute_benchmark(
        parse_config(
            {
                "scenario": {"preset": "grid-rush", "vehicles": 20, "duration_s": 15},
                "policy_sets": [{"name": "base"}, {"name": "p2", "placement": "power-of-two"}],
                "seed_count": 2,
                "repetitions": 1000,
            }
        )
    )
    exported = outcome.export_json().encode()  # type: ignore[union-attr]
    cases = (
        (_resealed(exported, units=9, max_units=2), "must not exceed the maximum units"),
        (_resealed(exported, vehicles=300, duration_s=300), "page limit"),
    )
    for data, reason in cases:
        load_export(data)  # The file itself is intact; only its workload is refused.
        app = _app()
        app.number_input(key="bench_first_seed").set_value(77).run()
        app.text_input(key="bench_ps_name_0").set_value("mine").run()
        app.toggle(key="bench_customise").set_value(True).run()
        app.number_input(key="bench_vehicles__grid-small").set_value(33).run()
        before = _controls(app)
        app.file_uploader(key="bench_verify_upload").set_value(
            ("benchmark.json", data, "application/json")
        ).run()
        app.button(key="bench_load").click().run()
        assert not app.exception
        assert _controls(app) == before
        assert EXPLICIT_KEY not in app.session_state
        assert not app.success
        errors = [e.value for e in app.error]
        assert any(
            reason in e and "cannot be loaded" in e and "were not changed" in e for e in errors
        )
        assert not app.button(key="bench_run").disabled

    # A runnable export still loads, without claiming that its results were checked.
    app.file_uploader(key="bench_verify_upload").set_value(
        ("benchmark.json", exported, "application/json")
    ).run()
    app.button(key="bench_load").click().run()
    assert not app.exception and not app.error
    message = " ".join(s.value for s in app.success)
    assert "Settings loaded" in message and "have not been verified" in message
    assert "repeat" not in message and "match" not in message
    assert app.selectbox(key="bench_preset").value == "grid-rush"
    assert app.number_input(key="bench_first_seed").value == 1
    assert not app.button(key="bench_run").disabled


def _changed(app: AppTest) -> bool:
    return any("changed since this benchmark ran" in w.value for w in app.warning)


def test_loaded_export_with_preset_valued_overrides_keeps_identity_through_edits() -> None:
    """Overrides equal to the preset stay overrides, so the run matches the export."""

    from traffictwin.ui.benchmark_studio import execute_benchmark, parse_config, preset_defaults

    defaults = preset_defaults("grid-rush")
    outcome = execute_benchmark(
        parse_config(
            {
                "scenario": {
                    "preset": "grid-rush",
                    "vehicles": 20,
                    "duration_s": 15,
                    "state_age_ms": defaults.state_age_ms,
                    "arrival_rate_per_vehicle_s": defaults.arrival_rate_per_vehicle_s,
                },
                "policy_sets": [{"name": "base"}, {"name": "p2", "placement": "power-of-two"}],
                "seed_count": 3,
                "repetitions": 1000,
            }
        )
    )
    exported = outcome.export_json().encode()  # type: ignore[union-attr]
    fingerprint = outcome.config.fingerprint()  # type: ignore[union-attr]
    app = _app()
    app.file_uploader(key="bench_verify_upload").set_value(
        ("benchmark.json", exported, "application/json")
    ).run()
    app.button(key="bench_load").click().run()
    app.button(key="bench_run").click().run()
    assert not app.exception
    text = _texts(app)
    assert f"configuration_sha256: {fingerprint}" in text
    assert outcome.report_sha256 in text  # type: ignore[union-attr]
    assert not _changed(app)

    # Later edits change the configuration; restoring the value restores the identity.
    age = app.number_input(key="bench_state_age_ms__grid-rush")
    age.set_value(defaults.state_age_ms + 50).run()
    assert _changed(app)
    app.number_input(key="bench_state_age_ms__grid-rush").set_value(defaults.state_age_ms).run()
    assert not _changed(app)
    app.number_input(key="bench_vehicles__grid-rush").set_value(21).run()
    assert _changed(app)
    app.number_input(key="bench_vehicles__grid-rush").set_value(20).run()
    assert not _changed(app)
    app.toggle(key="bench_customise").set_value(False).run()
    assert _changed(app) and not app.exception


def test_later_export_without_overrides_replaces_the_loaded_record() -> None:
    from traffictwin.ui.benchmark_studio import execute_benchmark, parse_config, preset_defaults

    defaults = preset_defaults("grid-small")
    first = execute_benchmark(
        parse_config(
            {
                "scenario": {"preset": "grid-small", "vehicles": 20, "duration_s": 15},
                "policy_sets": [{"name": "a"}, {"name": "b", "placement": "least-loaded"}],
                "seed_count": 2,
                "repetitions": 1000,
            }
        )
    )
    second = execute_benchmark(
        parse_config(
            {
                "scenario": {"preset": "grid-small", "mobility_seed": 4},
                "policy_sets": [{"name": "a"}, {"name": "b", "placement": "least-loaded"}],
                "seed_count": 2,
                "repetitions": 1000,
            }
        )
    )
    from traffictwin.ui.pages.benchmarks import EXPLICIT_KEY

    app = _app()
    for outcome in (first, second):
        data = outcome.export_json().encode()  # type: ignore[union-attr]
        app.file_uploader(key="bench_verify_upload").set_value(
            ("benchmark.json", data, "application/json")
        ).run()
        app.button(key="bench_load").click().run()
        assert not app.exception
    # The second export recorded no overrides, so the first export's vehicle override
    # must not survive: the form shows preset values that are dropped as before.
    assert app.number_input(key="bench_vehicles__grid-small").value == defaults.vehicles
    assert app.session_state[EXPLICIT_KEY] == {"preset": "grid-small", "fields": []}
    assert app.toggle(key="bench_customise").value
    assert app.number_input(key="bench_mobility_seed__grid-small").value == 4


def test_custom_policy_hint_is_a_complete_cli_command() -> None:
    import shlex

    import typer

    from traffictwin.env.bench import PolicySet
    from traffictwin.env.cli import app as bench_app
    from traffictwin.ui.pages.benchmarks import CUSTOM_POLICY_COMMAND

    page = _app()
    with_hint = [c.value for c in page.code if c.value == CUSTOM_POLICY_COMMAND]
    assert with_hint, "the page shows the command as a copyable code block"
    words = shlex.split(CUSTOM_POLICY_COMMAND.replace("\\\n", " "))
    assert words[:3] == ["traffictwin", "bench", "run"]
    run_command = typer.main.get_command(bench_app).commands["run"]  # type: ignore[attr-defined]
    context = run_command.make_context("run", words[3:])
    params = context.params
    assert str(params["output"]) == "bench-my-policy"
    assert (params["scenario"], params["first_seed"], params["seeds"]) == ("grid-small", 1, 10)
    baseline, mine = (PolicySet.parse(text) for text in params["policy"])
    assert baseline == PolicySet("ingress", "always-offload", "ingress", "fixed")
    assert mine == PolicySet("mine", "always-offload", "my_policy:MyPlacement", "fixed")


def test_peer_fields_counts_and_export_round_trip() -> None:
    from traffictwin.env.model import EXTENDED_LIMITATIONS, LIMITATIONS

    app = _small(_app(), seeds=1)
    assert not any(field.label.startswith("Peer") for field in app.number_input)
    app.selectbox(key="bench_ps_vehicle_1").set_value("peer-if-available").run()
    assert app.number_input(key="bench_peer_range_m").label == "Peer range (m)"
    assert app.number_input(key="bench_peer_mbps").label == "Peer upload rate (Mbps)"
    app.number_input(key="bench_peer_range_m").set_value(125.5)
    app.number_input(key="bench_peer_mbps").set_value(17)
    app.button(key="bench_run").click().run()
    assert not app.exception
    text = _texts(app)
    assert EXTENDED_LIMITATIONS in text and LIMITATIONS not in text
    assert "Local counts fallbacks" in text
    row = app.dataframe[0].value.iloc[1]
    assert row["Peer (V2V)"] > 0 and row["Local"] > 0
    assert row["Peer (V2V)"] + row["Local"] == row["Tasks (all seeds)"]
    exported = app.session_state["bench_outcome"].export_json().encode()
    assert json.loads(exported)["config"]["scenario"]["peer"] == {"range_m": 125.5, "mbps": 17}

    app.selectbox(key="bench_ps_vehicle_1").set_value("always-local").run()
    assert _changed(app) and not any(field.label.startswith("Peer") for field in app.number_input)
    assert EXTENDED_LIMITATIONS in _texts(app)
    app.button(key="bench_run").click().run()
    assert "Peer (V2V)" not in app.dataframe[0].value
    assert app.session_state["bench_outcome"].config.scenario.peer is None

    app.file_uploader(key="bench_verify_upload").set_value(
        ("peer.json", exported, "application/json")
    ).run()
    app.button(key="bench_load").click().run()
    assert app.number_input(key="bench_peer_range_m").value == 125.5
    assert app.number_input(key="bench_peer_mbps").value == 17
    app.button(key="bench_run").click().run()
    assert not app.exception and not _changed(app)
    assert app.session_state["bench_outcome"].export_json().encode() == exported
