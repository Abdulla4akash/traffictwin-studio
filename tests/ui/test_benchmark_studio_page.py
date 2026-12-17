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
    assert set(app.selectbox(key="bench_ps_vehicle_0").options) == {
        "always-local",
        "always-offload",
        "local-if-feasible",
        "random-offload",
    }
    assert set(app.selectbox(key="bench_ps_placement_0").options) == {
        "ingress",
        "least-loaded",
        "power-of-two",
        "random",
    }
    assert set(app.selectbox(key="bench_ps_scaling_0").options) == {"fixed", "max", "reactive"}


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
