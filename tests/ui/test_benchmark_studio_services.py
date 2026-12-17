"""Benchmarks page services: bounds, denominators, determinism, exports and reproduction."""

from __future__ import annotations

import copy
import csv
import dataclasses
import io
import json
from collections.abc import Callable
from typing import Any

import pytest

from traffictwin.env import SCENARIOS, PolicySet, run_benchmark
from traffictwin.ui import benchmark_studio as studio
from traffictwin.ui.benchmark_charts import (
    metric_by_policy_figure,
    paired_difference_figure,
    paired_seed_figure,
)
from traffictwin.ui.benchmark_studio import (
    EXPORT_SCHEMA,
    METRIC_LABELS,
    SCOPE_STATEMENT,
    BenchmarkFailure,
    BenchmarkInputError,
    BenchmarkOutcome,
    build_scenario,
    check_budget,
    comparison_rows,
    execute_benchmark,
    load_export,
    parse_config,
    scenario_overrides,
    summary_rows,
    verify_export,
)

SMALL_SCENARIO = {"preset": "grid-rush", "vehicles": 24, "duration_s": 20, "waiting_spaces": 1}
POLICY_SETS = [
    {"name": "local", "vehicle": "always-local"},
    {"name": "ingress", "vehicle": "always-offload", "placement": "ingress"},
    {
        "name": "reactive",
        "vehicle": "always-offload",
        "placement": "least-loaded",
        "scaling": "reactive",
    },
]


def small_config(**changes: Any) -> studio.BenchmarkConfig:  # noqa: ANN401
    payload: dict[str, Any] = {
        "scenario": SMALL_SCENARIO,
        "policy_sets": POLICY_SETS,
        "first_seed": 3,
        "seed_count": 4,
        "repetitions": 1000,
    }
    payload.update(changes)
    return parse_config(payload)


@pytest.fixture(scope="module")
def outcome() -> BenchmarkOutcome:
    result = execute_benchmark(small_config())
    assert isinstance(result, BenchmarkOutcome), result
    return result


def test_untouched_preset_is_exactly_the_packaged_scenario() -> None:
    for name, factory in SCENARIOS.items():
        defaults = studio.preset_defaults(name)
        values = {key: getattr(defaults, key) for key in ("vehicles", "duration_s", "units")}
        payload = scenario_overrides(name, values)
        assert payload == {"preset": name, "mobility_seed": 0}
        config = studio.ScenarioConfig.model_validate(payload)
        assert build_scenario(config).fingerprint() == factory().fingerprint()


def test_custom_grid_reuses_preset_geometry_and_applies_every_override() -> None:
    preset = SCENARIOS["grid-small"]()
    scenario = build_scenario(
        studio.ScenarioConfig(
            preset="grid-small",
            waiting_spaces=2,
            units=2,
            max_units=5,
            state_age_ms=250,
            scaling_delay_s=3,
            arrival_rate_per_vehicle_s=0.25,
        )
    )
    assert scenario.mobility.fingerprint() == preset.mobility.fingerprint()
    assert [(r.x_m, r.y_m, r.coverage_m) for r in scenario.rsus] == [
        (r.x_m, r.y_m, r.coverage_m) for r in preset.rsus
    ]
    assert {(r.units, r.max_units, r.waiting_spaces) for r in scenario.rsus} == {(2, 5, 2)}
    assert (scenario.state_age_ms, scenario.scaling_delay_s) == (250, 3)
    assert scenario.workload is not None and preset.workload is not None
    assert scenario.workload.arrival_rate_per_vehicle_s == 0.25
    assert scenario.workload.classes == preset.workload.classes
    assert scenario.name == "grid-small-custom" and scenario.fingerprint() != preset.fingerprint()
    moved = build_scenario(studio.ScenarioConfig(preset="grid-small", mobility_seed=7))
    assert moved.mobility.fingerprint() != preset.mobility.fingerprint()


def test_counts_are_the_exact_numerators_and_denominators(outcome: BenchmarkOutcome) -> None:
    report = outcome.report
    assert report["seeds"] == [3, 4, 5, 6]
    for item in report["policy_sets"]:
        for summary, counts in zip(item["per_seed"], outcome.counts[item["name"]], strict=True):
            tasks = counts["tasks"]
            assert tasks == summary["tasks"] > 0
            assert (
                counts["on_time"]
                + counts["completed_late"]
                + counts["dropped"]
                + counts["unfinished"]
                == tasks
            )
            assert counts["completed"] == counts["on_time"] + counts["completed_late"]
            assert counts["local"] + counts["offloaded"] == tasks
            assert counts["on_time"] / tasks == summary["on_time_rate"]
            assert counts["dropped"] / tasks == summary["drop_rate"]
            assert counts["offloaded"] / tasks == summary["offload_share"]
            expected_forward = (
                counts["forwarded"] / counts["offloaded"] if counts["offloaded"] else 0
            )
            assert expected_forward == summary["forward_share"]
    # The workload is paired: every policy set saw the same task count on each seed.
    assert len({tuple(r["tasks"] for r in rows) for rows in outcome.counts.values()}) == 1
    # One waiting space on an overloaded grid must actually drop tasks for fixed ingress.
    assert sum(row["dropped"] for row in outcome.counts["ingress"]) > 0
    assert sum(row["queue_full"] for row in outcome.drop_reasons["ingress"] if row) == sum(
        row["dropped"] for row in outcome.counts["ingress"]
    )
    totals = outcome.totals()
    assert totals["local"]["offloaded"] == 0 and totals["local"]["forwarded"] == 0
    rows = summary_rows(outcome)
    assert [row["Baseline"] for row in rows] == [True, False, False]
    assert rows[1]["Dropped"] == totals["ingress"]["dropped"]


def test_report_is_the_core_report_and_is_deterministic(outcome: BenchmarkOutcome) -> None:
    config = outcome.config
    direct = run_benchmark(
        build_scenario(config.scenario),
        [PolicySet(p.name, p.vehicle, p.placement, p.scaling) for p in config.policy_sets],
        config.seeds,
        confidence=config.confidence,
        repetitions=config.repetitions,
        resampling_seed=config.resampling_seed,
    )
    assert json.loads(json.dumps(direct)) == outcome.report
    again = execute_benchmark(config)
    assert isinstance(again, BenchmarkOutcome)
    assert again.report_sha256 == outcome.report_sha256
    assert again.export_json() == outcome.export_json()
    assert again.export_csv() == outcome.export_csv()
    assert again.export_markdown() == outcome.export_markdown()


def test_json_export_is_self_describing_and_carries_no_timing(outcome: BenchmarkOutcome) -> None:
    payload = json.loads(outcome.export_json())
    assert payload["schema"] == EXPORT_SCHEMA
    assert payload["evidence"] == "SIMULATED_EXPLORATORY"
    assert payload["scope"] == SCOPE_STATEMENT
    assert "not a reproduction" in SCOPE_STATEMENT and "no claim of equivalence" in SCOPE_STATEMENT
    assert payload["config_sha256"] == outcome.config.fingerprint()
    assert payload["report_sha256"] == outcome.report_sha256
    assert set(payload["denominators"]) >= set(METRIC_LABELS)
    assert "elapsed" not in outcome.export_json()
    assert payload["counts"]["ingress"][0]["tasks"] == outcome.report["tasks_per_seed"][0]


def test_csv_holds_every_run_at_full_precision(outcome: BenchmarkOutcome) -> None:
    rows = list(csv.DictReader(io.StringIO(outcome.export_csv())))
    assert len(rows) == outcome.config.run_count
    assert tuple(rows[0]) == studio.CSV_COLUMNS
    by_key = {(row["policy_set"], int(row["seed"])): row for row in rows}
    for item in outcome.report["policy_sets"]:
        for seed, summary in zip(outcome.report["seeds"], item["per_seed"], strict=True):
            row = by_key[(item["name"], seed)]
            assert int(row["tasks"]) == summary["tasks"]
            for metric in ("on_time_rate", "mean_latency_ms", "unit_seconds"):
                value = summary[metric]
                assert (row[metric] == "") if value is None else float(row[metric]) == value


def test_markdown_states_scope_counts_and_identity(outcome: BenchmarkOutcome) -> None:
    text = outcome.export_markdown()
    assert SCOPE_STATEMENT in text
    assert "## Counts behind the rates" in text
    assert outcome.report_sha256 in text and outcome.config.fingerprint() in text
    assert "SIMULATED_EXPLORATORY" in text


def test_comparison_rows_read_intervals_in_the_metric_direction(outcome: BenchmarkOutcome) -> None:
    for metric in METRIC_LABELS:
        rows = comparison_rows(outcome, metric)
        assert [row["Policy set"] for row in rows] == ["ingress", "reactive"]
        for row in rows:
            assert row["Pairs"] == 4
            low, high = row["Interval low"], row["Interval high"]
            if row["Status"] != "available":
                continue
            assert low <= row["Mean difference"] <= high
            if low > 0 or high < 0:
                better = (low > 0) == studio.HIGHER_IS_BETTER[metric]
                assert row["Reading"] == ("better" if better else "worse") + " than baseline"
            else:
                assert row["Reading"] == "interval includes zero"
    on_time = {row["Policy set"]: row for row in comparison_rows(outcome, "on_time_rate")}
    assert on_time["reactive"]["Reading"] == "better than baseline"


def test_figures_build_for_every_metric(outcome: BenchmarkOutcome) -> None:
    for metric in METRIC_LABELS:
        bars = metric_by_policy_figure(outcome, metric)
        assert list(bars.data[0].x) == ["local", "ingress", "reactive"]
        assert len(paired_difference_figure(outcome, metric).data[0].y) == 2
        lines = paired_seed_figure(outcome, metric)
        assert [trace.name for trace in lines.data] == ["local", "ingress", "reactive"]
        assert list(lines.data[0].x) == ["3", "4", "5", "6"]


def test_seed_points_skip_missing_values_in_x_y_and_seed_together(
    outcome: BenchmarkOutcome,
) -> None:
    report = copy.deepcopy(dict(outcome.report))
    target = report["policy_sets"][1]
    target["per_seed"][1]["mean_latency_ms"] = None
    gapped = dataclasses.replace(outcome, report=report)
    points = metric_by_policy_figure(gapped, "mean_latency_ms").data[2]
    assert points.name == "One seed"
    assert list(points.x) == ["ingress"] * 3
    assert len(points.y) == 3
    assert list(points.customdata) == [3, 5, 6]
    expected = [target["per_seed"][i]["mean_latency_ms"] for i in (0, 2, 3)]
    assert list(points.y) == expected


def test_explicit_overrides_equal_to_the_preset_are_kept() -> None:
    defaults = studio.preset_defaults("grid-small")
    values = {"vehicles": defaults.vehicles, "state_age_ms": defaults.state_age_ms, "units": 2}
    assert scenario_overrides("grid-small", values) == {
        "preset": "grid-small",
        "mobility_seed": 0,
        "units": 2,
    }
    kept = scenario_overrides("grid-small", values, explicit=("vehicles",))
    assert kept == {
        "preset": "grid-small",
        "mobility_seed": 0,
        "vehicles": defaults.vehicles,
        "units": 2,
    }
    # A field named explicit but not shown in the form is not invented.
    assert "duration_s" not in scenario_overrides("grid-small", values, explicit=("duration_s",))


def test_two_seeds_give_differences_without_intervals() -> None:
    result = execute_benchmark(small_config(seed_count=2))
    assert isinstance(result, BenchmarkOutcome)
    row = comparison_rows(result, "on_time_rate")[0]
    assert row["Status"] == "too_few_seeds" and row["Interval low"] is None
    assert row["Mean difference"] is not None and "at least 3 seeds" in row["Reading"]
    assert paired_difference_figure(result, "on_time_rate").data


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"seed_count": studio.MAX_SEEDS + 1}, "seed_count"),
        ({"seed_count": 0}, "seed_count"),
        ({"policy_sets": POLICY_SETS[:1]}, "choose 2 to 6 policy sets"),
        ({"policy_sets": POLICY_SETS * 3}, "choose 2 to 6 policy sets"),
        (
            {"policy_sets": [POLICY_SETS[0], {**POLICY_SETS[1], "name": "LOCAL"}]},
            "names must differ",
        ),
        ({"policy_sets": [POLICY_SETS[0], {"name": "x", "vehicle": "os:getcwd"}]}, "baselines"),
        ({"policy_sets": [POLICY_SETS[0], {"name": "bad name!"}]}, "policy set name"),
        ({"confidence": 0.5}, "confidence"),
        ({"repetitions": 10}, "repetitions"),
        ({"scenario": {"preset": "nowhere"}}, "unknown scenario"),
        ({"scenario": {"preset": "grid-small", "vehicles": 10_000}}, "vehicles"),
        ({"scenario": {"preset": "grid-small", "arrival_rate_per_vehicle_s": 0.0}}, "arrival"),
        ({"unexpected": 1}, "unexpected"),
    ],
)
def test_invalid_settings_are_refused_with_a_message(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(BenchmarkInputError, match=message):
        small_config(**changes)


def test_custom_policy_code_is_never_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    imported: list[str] = []
    monkeypatch.setattr("importlib.import_module", lambda name, *a: imported.append(name))
    with pytest.raises(BenchmarkInputError):
        small_config(policy_sets=[POLICY_SETS[0], {"name": "x", "placement": "evil:Thing"}])
    assert imported == []


def test_workload_budget_is_enforced_before_any_run(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[object] = []
    monkeypatch.setattr(studio, "run_benchmark", lambda *a, **k: called.append(a))
    heavy = small_config(
        scenario={
            "preset": "grid-small",
            "vehicles": 300,
            "duration_s": 300,
            "arrival_rate_per_vehicle_s": 1.0,
        }
    )
    with pytest.raises(BenchmarkInputError, match="tasks"):
        check_budget(heavy)
    failure = execute_benchmark(heavy)
    assert isinstance(failure, BenchmarkFailure) and "page limit" in failure.message
    many = small_config(
        scenario={"preset": "grid-rush", "duration_s": 240},
        seed_count=40,
        policy_sets=[{"name": f"p{i}"} for i in range(6)],
    )
    failure = execute_benchmark(many)
    assert isinstance(failure, BenchmarkFailure) and "traffictwin bench run" in failure.message
    assert called == []


def test_units_above_maximum_fail_gracefully() -> None:
    config = small_config(scenario={"preset": "grid-small", "units": 5, "max_units": 2})
    failure = execute_benchmark(config)
    assert isinstance(failure, BenchmarkFailure)
    assert "must not exceed the maximum" in failure.message


def test_simulation_errors_become_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_tasks(*args: object, **kwargs: object) -> None:
        raise ValueError("the run produced no tasks")

    monkeypatch.setattr(studio, "run_benchmark", no_tasks)
    failure = execute_benchmark(small_config())
    assert isinstance(failure, BenchmarkFailure)
    assert "duration or arrival rate" in failure.message and failure.detail

    def unpaired(*args: object, **kwargs: object) -> None:
        raise RuntimeError("policy sets did not see identical workloads")

    monkeypatch.setattr(studio, "run_benchmark", unpaired)
    failure = execute_benchmark(small_config())
    assert isinstance(failure, BenchmarkFailure) and "identical workloads" in failure.message


def test_progress_reports_every_run_in_order() -> None:
    seen: list[tuple[int, int, str, int]] = []
    result = execute_benchmark(
        small_config(seed_count=2), progress=lambda *event: seen.append(event)
    )
    assert isinstance(result, BenchmarkOutcome)
    assert [event[0] for event in seen] == list(range(1, 7))
    assert {event[1] for event in seen} == {6}
    assert seen[0][2:] == ("local", 3) and seen[-1][2:] == ("reactive", 4)


def test_export_reproduces_exactly(outcome: BenchmarkOutcome) -> None:
    result = verify_export(outcome.export_json().encode())
    assert not isinstance(result, BenchmarkFailure)
    assert result.matches and result.differences == () and result.software_note is None
    assert result.actual_sha256 == outcome.report_sha256


def test_reproduction_names_the_fields_that_differ(outcome: BenchmarkOutcome) -> None:
    payload = json.loads(outcome.export_json())
    payload["report"]["policy_sets"][1]["mean"]["on_time_rate"] = 0.123
    payload["report_sha256"] = studio._digest(payload["report"])
    payload["software"]["traffictwin"] = "0.0.1"
    result = verify_export(json.dumps(payload).encode())
    assert not isinstance(result, BenchmarkFailure)
    assert not result.matches
    assert any("policy_sets[1].mean.on_time_rate" in line for line in result.differences)
    assert result.software_note is not None and "0.0.1" in result.software_note


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p.update(schema="other"), "not a Benchmarks page export"),
        (lambda p: p["config"].update(first_seed=99), "was edited"),
        (lambda p: p["report"].update(baseline="x"), "report does not match"),
        (lambda p: p.pop("config"), "no configuration"),
        (lambda p: p["config"].update(seed_count=500), "seed_count"),
    ],
)
def test_tampered_or_foreign_exports_are_refused(
    outcome: BenchmarkOutcome,
    mutate: Callable[[dict[str, Any]], object],
    message: str,
) -> None:
    payload = json.loads(outcome.export_json())
    mutate(payload)
    result = verify_export(json.dumps(payload).encode())
    assert isinstance(result, BenchmarkFailure) and message in result.message


def test_unreadable_exports_are_refused() -> None:
    for data in (b"\xff\xfe", b"{not json", b"[]", b"x" * (studio.MAX_EXPORT_BYTES + 1)):
        with pytest.raises(BenchmarkInputError):
            load_export(data)


def _repeat_member(text: str, anchor: str, extra: str) -> bytes:
    """Insert ``extra`` (an earlier member with the same name) before ``anchor``."""

    assert anchor in text
    return text.replace(anchor, extra + anchor, 1).encode()


@pytest.mark.parametrize(
    ("anchor", "extra"),
    [
        ('\n  "report": {', '\n  "report": {"forged": true},'),
        ('\n  "report": {', '\n  "repor\\u0074": {"forged": true},'),
        ('\n  "report_sha256": ', '\n  "report_sha256": "0",'),
        ('"seed_count": 4', '"seed_\\u0063ount": 99, '),
        ('"preset": "grid-rush"', '"\\u0070reset": "other", '),
        ('"per_seed": [', '"per_see\\u0064": [], '),
        ('"tasks": ', '"t\\u0061sks": 0, '),
        ('"traffictwin": ', '"traffictwin": "0.0.1", '),
    ],
)
def test_exports_with_repeated_member_names_are_refused(
    outcome: BenchmarkOutcome, anchor: str, extra: str
) -> None:
    # json.loads keeps the last value, so each file verified while a first-wins reader
    # would see the forged value. Escaped names collide after unescaping.
    data = _repeat_member(outcome.export_json(), anchor, extra)
    with pytest.raises(BenchmarkInputError, match="repeats the member name"):
        load_export(data)
    result = verify_export(data)
    assert isinstance(result, BenchmarkFailure) and "repeats the member name" in result.message


def test_repeated_member_message_is_bounded_and_escaped() -> None:
    name = "‮<script>\x1b[31m" + "x" * 500
    data = json.dumps({"a": {name: 1}}).replace("}}", ", " + json.dumps(name) + ": 2}}")
    result = verify_export(data.encode())
    assert isinstance(result, BenchmarkFailure)
    assert "‮" not in result.message and "\x1b" not in result.message
    assert "x" * 33 not in result.message and len(result.message) < 200
    assert "\\u202e<script>\\x1b[31m" in result.message


def test_unique_object_helper() -> None:
    from traffictwin.benchmark_json import DuplicateKeyError, unique_object

    assert unique_object([("b", 1), ("a", [])]) == {"b": 1, "a": []}
    assert list(unique_object([("b", 1), ("a", 2)])) == ["b", "a"]
    with pytest.raises(DuplicateKeyError, match=r"'k'$") as info:
        json.loads('{"k": 1, "\\u006b": 2}', object_pairs_hook=unique_object)
    assert isinstance(info.value, ValueError)
    with pytest.raises(DuplicateKeyError, match=r"\(truncated\)$"):
        unique_object([("y" * 40, 1), ("y" * 40, 2)])


def test_verification_covers_studio_counts_and_malformed_metadata(
    outcome: BenchmarkOutcome,
) -> None:
    payload = json.loads(outcome.export_json())
    payload["counts"] = {}
    result = verify_export(json.dumps(payload).encode())
    assert not isinstance(result, BenchmarkFailure)
    assert not result.matches and any("counts" in line for line in result.differences)
    payload["software"] = "unexpected"
    assert isinstance(verify_export(json.dumps(payload).encode()), BenchmarkFailure)
    for data in (b"[" * 2000, b'{"value":NaN}', b'{"value":"\\ud800"}'):
        assert isinstance(verify_export(data), BenchmarkFailure)


def test_non_peer_export_keeps_original_config_identity(outcome: BenchmarkOutcome) -> None:
    payload = outcome.export_payload()
    assert payload["config_sha256"] == (
        "b215cf8f9618d375717c9a14a0714b085d50b6d1d77b3381e70cb4a6c77d01aa"
    )
    assert "peer" not in payload["config"]["scenario"]
    assert payload["denominators"] == studio.METRIC_DENOMINATORS
    assert not {"v2i", "v2v"}.intersection(outcome.counts["local"][0])


def test_peer_decisions_and_local_fallback_survive_exports() -> None:
    link = {"range_m": 150.5, "mbps": 20}
    config = small_config(
        scenario={**SMALL_SCENARIO, "peer": link},
        policy_sets=[{"name": "peer", "vehicle": "peer-if-available"}, POLICY_SETS[1]],
        seed_count=1,
    )
    scenario = build_scenario(config.scenario)
    assert scenario.peer is not None and scenario.peer.model_dump() == link
    result = execute_benchmark(config)
    assert isinstance(result, BenchmarkOutcome)
    counts = result.counts["peer"][0]
    assert 0 < counts["v2v"] == counts["offloaded"] < counts["tasks"]
    assert counts["v2i"] == 0 and counts["local"] == counts["tasks"] - counts["v2v"]
    assert result.counts["ingress"][0]["v2i"] == counts["tasks"]
    summary = result.report["policy_sets"][0]["per_seed"][0]
    assert summary["offload_share"] == counts["v2v"] / counts["tasks"]
    assert summary["forward_share"] == 0
    payload = json.loads(result.export_json())
    assert payload["config"]["scenario"]["peer"] == link
    assert payload["limitations"] == scenario.limitations != SCENARIOS["grid-rush"]().limitations
    assert "forwarded / v2i" in payload["denominators"]["forward_share"]
    assert payload["counts"]["peer"] == [counts]
    row = next(csv.DictReader(io.StringIO(result.export_csv())))
    assert int(row["v2v"]) == counts["v2v"] and int(row["local"]) == counts["local"]
    assert "| Local | V2I | V2V |" in result.export_markdown()
    replay = verify_export(result.export_json().encode())
    assert isinstance(replay, studio.VerificationResult) and replay.matches


@pytest.mark.parametrize(
    "link",
    [
        None,
        {"range_m": 10},
        {"range_m": True, "mbps": 10},
        {"range_m": 0, "mbps": 10},
        {"range_m": studio.MAX_PEER_RANGE_M + 1, "mbps": 10},
        {"range_m": 20, "mbps": 1.5},
        {"range_m": 20, "mbps": studio.MAX_PEER_MBPS + 1},
        {"range_m": 20, "mbps": 10, "extra": 1},
    ],
)
def test_invalid_peer_import_is_rejected_even_with_matching_hash(
    outcome: BenchmarkOutcome, link: dict[str, object] | None
) -> None:
    payload = outcome.export_payload()
    config = payload["config"]
    config["policy_sets"][0]["vehicle"] = "peer-if-available"
    if link is not None:
        config["scenario"]["peer"] = link
    payload["config_sha256"] = studio._digest(config)
    with pytest.raises(BenchmarkInputError, match="peer"):
        load_export(json.dumps(payload).encode())


def test_peer_settings_require_a_peer_policy_and_override_a_plain_preset() -> None:
    scenario = {"peer": {"range_m": 100.0, "mbps": 10}}
    with pytest.raises(BenchmarkInputError, match="peer"):
        small_config(scenario=scenario)
    configured = build_scenario(studio.ScenarioConfig.model_validate(scenario))
    assert configured.peer is not None
    assert configured.fingerprint() != SCENARIOS["grid-small"]().fingerprint()


def test_single_vehicle_reports_only_local_fallbacks() -> None:
    result = execute_benchmark(
        small_config(
            scenario={"vehicles": 1, "duration_s": 20, "peer": {"range_m": 100, "mbps": 10}},
            policy_sets=[POLICY_SETS[0], {"name": "peer", "vehicle": "peer-if-available"}],
            seed_count=1,
        )
    )
    assert isinstance(result, BenchmarkOutcome)
    row = summary_rows(result)[1]
    assert row["Local"] == row["Tasks (all seeds)"] > 0
    assert row["Peer (V2V)"] == row["Offloaded"] == row["Offload share"] == 0
