"""The open simulation core: determinism, conservation and queueing-theory checks."""

from __future__ import annotations

import math
import random
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from traffictwin import env
from traffictwin.cli import app
from traffictwin.env.bench import bootstrap_interval, sign_flip_p_value
from traffictwin.env.bundle import write_run_bundle
from traffictwin.env.model import MICROSECONDS
from traffictwin.env.policies import (
    AlwaysOffload,
    Ingress,
    LeastLoaded,
    MaxUnits,
    ReactiveUnits,
)
from traffictwin.env.simulator import PlacementRequest, uplink_mbps
from traffictwin.experiments.statistical_study import (
    PairedStudyConfig,
    _bootstrap_interval,
    _randomisation_test,
)
from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.metrics.engine import compute_metrics_for_bundle
from traffictwin.synthetic.queue_lab import Offer, Plan, QueueSettings, run_queue

ROOT = Path(__file__).resolve().parents[2]
SMALL = env.SCENARIOS["grid-small"]()


class ExplodingPlacement(Ingress):
    """A user policy with a bug, for the clean-up test."""

    name = "exploding"

    def place(self, request: PlacementRequest) -> str:
        raise RuntimeError("bug in a user policy")


def _parked(duration_s: int) -> env.MobilityTrace:
    """One vehicle that stays at the origin for the whole run."""

    return env.MobilityTrace(
        source="test",
        step_us=duration_s * MICROSECONDS,
        times_us={"v": (0,)},
        xs_m={"v": (0.0,)},
        ys_m={"v": (0.0,)},
    )


def _queue(
    *,
    arrival_rate_s: float,
    service_ms: int,
    distribution: str,
    units: int = 1,
    waiting_spaces: int = 100_000,
    duration_s: int = 1500,
) -> env.RunResult:
    """One arrival stream into one roadside unit, with no network delay."""

    scenario = env.Scenario(
        name="queue",
        description="Single queue for a theory check.",
        duration_s=duration_s,
        mobility=_parked(duration_s),
        rsus=(
            env.Rsu(
                rsu_id="r",
                x_m=0,
                y_m=0,
                units=units,
                max_units=units,
                unit_speed_mcycles_s=1000,
                waiting_spaces=waiting_spaces,
            ),
        ),
        workload=env.Workload(
            arrival_rate_per_vehicle_s=arrival_rate_s,
            classes=(
                env.TaskClass(
                    name="T1",
                    weight=1,
                    cycles=service_ms * 1_000_000,
                    size_bytes=0,
                    deadline_ms=60_000,
                    cycles_distribution=distribution,
                ),
            ),
        ),
        link=env.Link(model="fixed", return_ms=0, backhaul_ms=0),
    )
    return env.simulate(scenario, seed=7, vehicle_policy=AlwaysOffload(), placement=Ingress())


def _mean_wait_ms(result: env.RunResult) -> float:
    """Time before service, including immediate starts, for the lossless theory checks."""
    total_us = 0
    for outcome in result.outcomes:
        assert outcome.admitted_us is not None and outcome.started_us is not None
        total_us += outcome.started_us - outcome.admitted_us
    return total_us / len(result.outcomes) / 1000


def test_mm1_mean_sojourn_time_matches_theory() -> None:
    result = _queue(arrival_rate_s=50, service_ms=10, distribution="exponential")
    assert (result.summary["tasks"] or 0) > 70_000
    assert _mean_wait_ms(result) == pytest.approx(1000 / (100 - 50) - 10, rel=0.05)
    assert result.summary["mean_latency_ms"] == pytest.approx(1000 / (100 - 50), rel=0.05)


def test_md1_mean_sojourn_time_matches_pollaczek_khinchine() -> None:
    result = _queue(arrival_rate_s=50, service_ms=10, distribution="fixed")
    rho = 0.5
    wait_ms = 1000 * rho / (2 * 100 * (1 - rho))
    assert _mean_wait_ms(result) == pytest.approx(wait_ms, rel=0.05)
    expected_ms = 10 + wait_ms
    assert result.summary["mean_latency_ms"] == pytest.approx(expected_ms, rel=0.03)


def test_mmc_mean_sojourn_time_matches_erlang_c() -> None:
    lam, mu, servers = 150.0, 100.0, 2
    result = _queue(arrival_rate_s=lam, service_ms=10, distribution="exponential", units=servers)
    offered = lam / mu
    rho = offered / servers
    tail = offered**servers / (math.factorial(servers) * (1 - rho))
    wait = tail / (sum(offered**k / math.factorial(k) for k in range(servers)) + tail)
    wait_ms = 1000 * wait / (servers * mu - lam)
    assert _mean_wait_ms(result) == pytest.approx(wait_ms, rel=0.05)
    expected_ms = wait_ms + 1000 / mu
    assert result.summary["mean_latency_ms"] == pytest.approx(expected_ms, rel=0.05)


def test_mm1k_loss_matches_theory() -> None:
    result = _queue(arrival_rate_s=80, service_ms=10, distribution="exponential", waiting_spaces=2)
    rho, capacity = 0.8, 3
    expected = (1 - rho) * rho**capacity / (1 - rho ** (capacity + 1))
    assert result.summary["drop_rate"] == pytest.approx(expected, rel=0.05)


def test_matches_the_studio_queue_model_task_by_task() -> None:
    rng = random.Random(11)  # noqa: S311 - test data
    cfg = QueueSettings(pace=1, server_mcycles_s=12, uplink_mbps=20, return_ms=10, waiting_spaces=2)
    clock = 0
    offers: list[Offer] = []
    for number in range(400):
        clock += rng.randrange(0, 150)
        offers.append(
            Offer(
                task=f"t{number}",
                vehicle=f"v{number % 7}",
                target=f"rsu-{rng.randrange(3)}",
                arrival_s=clock / 1000,
                deadline_ms=float(rng.choice((200, 400, 900))),
                cycles=rng.randrange(200_000, 3_000_000),
                size_bytes=rng.randrange(1_000, 400_000),
            )
        )
    offers[0] = Offer("t0", "v0", "rsu-0", 0.0, 200.0, 1_000_000, 100_000)
    reference = run_queue(tuple(offers), 0, cfg, Plan(), 0)
    scenario = env.Scenario(
        name="replay",
        description="Explicit tasks for the regression against the Studio queue model.",
        duration_s=clock // 1000 + 1,
        mobility=_parked(1),
        rsus=tuple(
            env.Rsu(
                rsu_id=f"rsu-{index}",
                x_m=0,
                y_m=0,
                units=1,
                max_units=1,
                unit_speed_mcycles_s=cfg.server_mcycles_s,
                waiting_spaces=cfg.waiting_spaces,
            )
            for index in range(3)
        ),
        explicit_tasks=tuple(
            env.ExplicitTask(
                task_id=offer.task,
                vehicle_id=offer.vehicle,
                arrival_us=round(offer.arrival_s * MICROSECONDS),
                deadline_us=round(offer.deadline_ms * 1000),
                cycles=offer.cycles,
                size_bytes=offer.size_bytes,
                ingress=offer.target,
            )
            for offer in offers
        ),
        link=env.Link(
            model="fixed",
            fixed_uplink_mbps=cfg.uplink_mbps,
            return_ms=cfg.return_ms,
            backhaul_ms=0,
        ),
    )
    result = env.simulate(scenario, seed=0, vehicle_policy=AlwaysOffload(), placement=Ingress())
    assert len(result.outcomes) == len(reference)
    assert any(not item.admitted for item in reference)
    for mine, theirs in zip(result.outcomes, reference, strict=True):
        assert mine.task.task_id == theirs.task
        assert mine.uploaded_us == theirs.uploaded_us
        assert (mine.drop_reason is None) == theirs.admitted
        assert mine.started_us == theirs.started_us
        assert mine.finished_us == theirs.computed_us
        assert mine.completion_us == theirs.available_us
        assert mine.on_time == theirs.on_time


def test_runs_are_deterministic_and_the_workload_ignores_the_policy() -> None:
    first = env.run_policy_set(SMALL, env.PolicySet("a", placement="power-of-two"), 3)
    again = env.run_policy_set(SMALL, env.PolicySet("a", placement="power-of-two"), 3)
    other = env.run_policy_set(SMALL, env.PolicySet("b", "local-if-feasible", "random", "max"), 3)
    assert first.outcomes == again.outcomes and first.infra == again.infra
    assert [item.task for item in first.outcomes] == [item.task for item in other.outcomes]
    assert env.run_policy_set(SMALL, env.PolicySet("a"), 4).outcomes[0].task != (
        first.outcomes[0].task
    )
    assert SMALL.fingerprint() == env.SCENARIOS["grid-small"]().fingerprint()


@pytest.mark.parametrize("scaling", ["fixed", "max", "reactive"])
def test_every_task_ends_exactly_once_and_capacity_is_respected(scaling: str) -> None:
    rush = env.SCENARIOS["grid-rush"]()
    result = env.run_policy_set(rush, env.PolicySet("x", "random-offload", "ingress", scaling), 1)
    assert any(item.drop_reason for item in result.outcomes) or scaling != "fixed"
    limits = {rsu.rsu_id: rsu for rsu in rush.rsus}
    for item in result.outcomes:
        assert item.completed != (item.drop_reason is not None)
        if item.decision == "local":
            assert item.target is None and item.started_us >= item.task.arrival_us  # type: ignore[operator]
        elif item.completed:
            assert item.task.arrival_us <= item.uploaded_us <= item.admitted_us  # type: ignore[operator]
            assert item.admitted_us <= item.started_us < item.finished_us  # type: ignore[operator]
            assert item.finished_us <= item.completion_us  # type: ignore[operator]
    for sample in result.infra:
        assert sample.queued <= limits[sample.rsu_id].waiting_spaces
        assert 1 <= sample.units <= limits[sample.rsu_id].max_units
    if scaling == "fixed":
        assert all(sample.busy <= sample.units for sample in result.infra)
        assert result.unit_seconds == sum(rsu.units for rsu in rush.rsus) * rush.duration_s
    if scaling == "max":
        assert result.unit_seconds == sum(rsu.max_units for rsu in rush.rsus) * rush.duration_s


def test_scaling_delay_and_invalid_requests() -> None:
    delayed = SMALL.model_copy(update={"scaling_delay_s": 30})
    result = env.simulate(
        delayed, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress(), scaling=MaxUnits()
    )
    assert {s.units for s in result.infra if s.time_us < 30 * MICROSECONDS} == {1}
    assert {s.units for s in result.infra if s.time_us > 30 * MICROSECONDS} == {3}
    assert result.unit_seconds == 4 * (30 * 1 + 90 * 3)

    class TooMany(MaxUnits):
        def units(self, time_us: int, state: tuple[env.RsuState, ...]) -> dict[str, int]:
            return {state[0].rsu_id: 99}

    with pytest.raises(ValueError, match="invalid unit count"):
        env.simulate(
            SMALL, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress(), scaling=TooMany()
        )
    reactive = env.simulate(
        env.SCENARIOS["grid-rush"](),
        seed=1,
        vehicle_policy=AlwaysOffload(),
        placement=LeastLoaded(),
        scaling=ReactiveUnits(),
    )
    assert 480 < reactive.unit_seconds < 1440


def test_stale_state_hides_the_current_load() -> None:
    seen: list[PlacementRequest] = []

    class Spy(Ingress):
        def place(self, request: PlacementRequest) -> str:
            seen.append(request)
            return request.ingress

    stale = SMALL.model_copy(update={"state_age_ms": 10_000_000})
    env.simulate(stale, seed=1, vehicle_policy=AlwaysOffload(), placement=Spy())
    assert seen and all(state.busy == 0 for request in seen for state in request.state)
    seen.clear()
    env.simulate(SMALL, seed=1, vehicle_policy=AlwaysOffload(), placement=Spy())
    assert any(state.busy for request in seen for state in request.state)


def test_uplink_rate_falls_with_distance() -> None:
    link = env.Link()
    rates = [uplink_mbps(link, distance) for distance in (1, 50, 150, 300, 1000, 100_000)]
    assert rates == sorted(rates, reverse=True) and rates[0] == 74 and rates[-1] == 1
    assert uplink_mbps(env.Link(model="fixed", fixed_uplink_mbps=20), 5000) == 20


def test_policy_set_parsing_and_custom_policies() -> None:
    assert env.PolicySet.parse("a=always-local") == env.PolicySet("a", "always-local")
    assert env.PolicySet.parse("b=random-offload/random/max").scaling == "max"
    assert env.PolicySet.parse("always-local") == env.PolicySet("always-local", "always-local")
    for bad in ("", "a=", "a=x/y/z/w", "=x", "always-offload/least-loaded", "my policy=x"):
        with pytest.raises(ValueError, match="cannot read policy set"):
            env.PolicySet.parse(bad)
    for name in ("../escape", "a/b", "", "-a", "a" * 65):
        with pytest.raises(ValueError, match="cannot read policy set name"):
            env.PolicySet(name)
    with pytest.raises(ValueError, match="unknown placement"):
        env.run_policy_set(SMALL, env.PolicySet("a", placement="nope"), 1)
    builtin = env.run_policy_set(SMALL, env.PolicySet("builtin", placement="least-loaded"), 1)
    for spec in ("traffictwin.env.policies:LeastLoaded", LeastLoaded):
        custom = env.PolicySet("mine", placement=spec)
        assert custom.labels()[1] in ("traffictwin.env.policies:LeastLoaded", "least-loaded")
        assert env.run_policy_set(SMALL, custom, 1).summary == builtin.summary
    with pytest.raises(ValueError, match="string attribute called name"):
        env.run_policy_set(SMALL, env.PolicySet("bad", placement=object), 1)


def test_the_first_policy_example_runs(capsys: pytest.CaptureFixture[str]) -> None:
    runpy.run_path(str(ROOT / "examples/my_first_policy.py"), run_name="__main__")
    output = capsys.readouterr().out
    assert "| `mine` | always-offload / shortest-queue / fixed |" in output
    assert "SIMULATED_EXPLORATORY" in output


def test_benchmark_pairs_seeds_and_uses_the_studio_statistics() -> None:
    sets = [env.PolicySet("ingress"), env.PolicySet("balanced", placement="least-loaded")]
    report = env.run_benchmark(SMALL, sets, [1, 2, 3, 4], repetitions=1000)
    assert report["evidence"] == "SIMULATED_EXPLORATORY" and report["baseline"] == "ingress"
    assert report["policy_sets"][0]["versus_baseline"] is None
    paired = report["policy_sets"][1]["versus_baseline"]["on_time_rate"]
    runs = [row["per_seed"] for row in report["policy_sets"]]
    differences = [b["on_time_rate"] - a["on_time_rate"] for a, b in zip(*runs, strict=True)]
    assert paired["mean_difference"] == pytest.approx(sum(differences) / 4)
    assert paired["interval"][0] <= paired["mean_difference"] <= paired["interval"][1]
    assert "SIMULATED_EXPLORATORY" in env.benchmark_markdown(report)
    few = env.run_benchmark(SMALL, sets, [1, 2])
    assert few["policy_sets"][1]["versus_baseline"]["on_time_rate"]["status"] == "too_few_seeds"
    for clash in (sets[0], env.PolicySet("INGRESS")):
        with pytest.raises(ValueError, match="different name"):
            env.run_benchmark(SMALL, [sets[0], clash], [1])
    kept: list[tuple[str, int, float | None]] = []
    env.run_benchmark(
        SMALL, sets, [1, 2], on_run=lambda item, seed, run: kept.append((item.name, seed, None))
    )
    assert [entry[:2] for entry in kept] == [
        ("ingress", 1),
        ("ingress", 2),
        ("balanced", 1),
        ("balanced", 2),
    ]

    for values in ([0.1, -0.2, 0.3, 0.05, 0.4], [0.01 * k - 0.07 for k in range(20)]):
        config = PairedStudyConfig(
            experiment_id="e",
            baseline_seed_id="a",
            variation_seed_id="b",
            algorithm="x",
            metric_key="m",
            bootstrap_repetitions=1000,
            randomisation_repetitions=1000,
        )
        expected = _bootstrap_interval(values, config)
        assert bootstrap_interval(
            values, confidence=0.95, repetitions=1000, seed=config.resampling_seed
        ) == (expected.lower, expected.upper)
        assert sign_flip_p_value(values, repetitions=1000, seed=config.resampling_seed) == (
            _randomisation_test(values, config).p_value
        )


def test_run_bundle_is_valid_and_studio_metrics_agree(tmp_path: Path) -> None:
    result = env.run_policy_set(
        env.SCENARIOS["grid-rush"](), env.PolicySet("x", placement="least-loaded"), 1
    )
    path = write_run_bundle(result, tmp_path / "run", label="x")
    with pytest.raises(FileExistsError):
        write_run_bundle(result, path, label="x")
    with pytest.raises(ValueError, match="bundle label"):
        write_run_bundle(result, tmp_path / "other", label="../x")
    assert not (tmp_path / "other").exists()
    bundle = validate_bundle(path)
    assert bundle.report.may_import
    assert bundle.manifest is not None and bundle.manifest.run.execution_mode.value == "synthetic"
    assert result.scenario.fingerprint()[:8] in bundle.manifest.bundle.bundle_id
    assert "SIMULATED_EXPLORATORY" in (bundle.manifest.provenance.notes or "")
    metrics = compute_metrics_for_bundle(bundle).by_key()
    summary = result.summary
    assert metrics["task.generated.count"].value == summary["tasks"]
    assert metrics["task.incomplete.rate"].value == pytest.approx(summary["drop_rate"])
    assert metrics["task.latency.mean_ms"].value == pytest.approx(summary["mean_latency_ms"])
    assert metrics["task.latency.p95_ms"].value == pytest.approx(summary["p95_latency_ms"])


def test_fcd_positions_load_and_drive_a_run(tmp_path: Path) -> None:
    trace = env.load_fcd(ROOT / "tests/fixtures/sumo/synthetic_micro.xml")
    assert trace.vehicles and trace.step_us == MICROSECONDS
    assert min(times[0] for times in trace.times_us.values()) == 0
    vehicle = trace.vehicles[0]
    first, end = trace.presence_us(vehicle)
    assert trace.position(vehicle, first) is not None and trace.position(vehicle, end) is None
    x, y = trace.position(vehicle, first)  # type: ignore[misc]
    scenario = env.scenario_from_mobility(
        "fcd", trace, (env.Rsu(rsu_id="r1", x_m=x, y_m=y, coverage_m=10_000),), duration_s=60
    )
    result = env.simulate(scenario, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress())
    assert result.summary["offload_share"] == 1.0
    uneven = tmp_path / "uneven.xml"
    uneven.write_text(
        '<fcd-export><timestep time="0"><vehicle id="a" x="0" y="0"/></timestep>'
        '<timestep time="1"/><timestep time="3"/></fcd-export>',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="evenly spaced"):
        env.load_fcd(uneven)


def test_scenario_validation() -> None:
    fields = {name: getattr(SMALL, name) for name in type(SMALL).model_fields}
    with pytest.raises(ValueError, match="unique"):
        env.Scenario(**{**fields, "rsus": (SMALL.rsus[0], SMALL.rsus[0])})
    late = env.ExplicitTask(
        task_id="t", vehicle_id="v", arrival_us=10**12, deadline_us=1, cycles=1, size_bytes=0
    )
    with pytest.raises(ValueError, match="after the end"):
        env.Scenario(**{**fields, "workload": None, "explicit_tasks": (late,)})
    with pytest.raises(ValueError, match="units must not exceed"):
        env.Rsu(rsu_id="r", x_m=0, y_m=0, units=4, max_units=3)
    with pytest.raises(ValueError, match="do not advance"):
        env.MobilityTrace("t", 1, {"v": (0, 0)}, {"v": (0.0, 0.0)}, {"v": (0.0, 0.0)})
    with pytest.raises(ValueError, match="spacing_m"):
        env.grid_mobility(vehicles=1, blocks=2, spacing_m=205, speed_m_s=10, duration_s=5)


def test_core_does_not_import_the_application() -> None:
    code = (
        "import sys, traffictwin.env as e; "
        "e.run_benchmark(e.SCENARIOS['grid-small'](), [e.PolicySet('a')], [1]); "
        "heavy = {'streamlit', 'pyarrow', 'numpy', 'yaml', 'plotly', 'gymnasium', 'typer'}; "
        "allowed = ('pydantic', 'pydantic_core', 'defusedxml', 'typing_extensions', "
        "'annotated_types', 'typing_inspection', 'traffictwin'); "
        "std = sys.stdlib_module_names; "
        "extra = sorted({m.split('.')[0] for m in sys.modules} - set(std) - set(allowed)); "
        "extra = [m for m in extra if not m.startswith('_')]; "
        "loaded = heavy & set(sys.modules); "
        "bad = [m for m in sys.modules if m.startswith('traffictwin.') "
        "and not m.startswith('traffictwin.env')]; "
        "print(sorted(loaded), bad, extra); raise SystemExit(bool(loaded or bad or extra))"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_gymnasium_environment_follows_the_api() -> None:
    pytest.importorskip("gymnasium")
    from gymnasium.utils.env_checker import check_env

    from traffictwin.env.gymnasium_env import PlacementEnv

    with pytest.warns(UserWarning, match="infinity"):
        check_env(PlacementEnv(), skip_render_check=True)
    environment = PlacementEnv()
    observation, info = environment.reset(seed=5)
    assert observation.shape == (19,) and info == {"workload_seed": 5}
    total, ended = 0.0, False
    summary: dict[str, float | None] = {}
    home = [index * 4 + 3 for index in range(4)]
    while not ended:
        action = max(range(4), key=lambda index: observation[home[index]])
        observation, reward, ended, _, info = environment.step(action)
        total += reward
        summary = info.get("summary", summary)
    reference = env.run_policy_set(SMALL, env.PolicySet("ingress"), 5)
    assert summary == reference.summary
    on_time = sum(item.on_time for item in reference.outcomes)
    assert total == on_time - (len(reference.outcomes) - on_time)
    _, info = environment.reset()
    assert info == {"workload_seed": 6}
    with pytest.raises(ValueError, match="not a roadside unit index"):
        environment.step(-1)


def test_bench_command_writes_a_report_and_bundles(tmp_path: Path) -> None:
    runner = CliRunner()
    output = tmp_path / "out"
    done = runner.invoke(
        app,
        ["bench", "run", "-o", str(output), "--seeds", "3", "--policy", "a=always-offload"]
        + ["--policy", "b=always-offload/least-loaded/reactive"],
    )
    assert done.exit_code == 0, done.output
    assert "SIMULATED_EXPLORATORY" in done.output
    assert (output / "benchmark.json").is_file() and (output / "benchmark.md").is_file()
    assert validate_bundle(output / "runs/b/seed-3").report.may_import
    again = runner.invoke(app, ["bench", "run", "-o", str(output)])
    assert again.exit_code == 1 and "already exists" in again.output
    unknown = runner.invoke(app, ["bench", "run", "-o", str(tmp_path / "x"), "--scenario", "no"])
    assert unknown.exit_code == 1 and not (tmp_path / "x").exists()
    for bad in (
        ["--policy", "always-offload/least-loaded"],
        ["--policy", "../../escape=always-offload"],
        ["--policy", "my policy=always-offload"],
        ["--policy", "A=always-offload", "--policy", "a=always-offload/least-loaded"],
        ["--policy", "a=always-offload/nope"],
        ["--fcd", str(ROOT / "README.md"), "--rsu", "0,0"],
    ):
        failed = runner.invoke(
            app, ["bench", "run", "-o", str(tmp_path / "bad"), "--seeds", "1"] + bad
        )
        assert failed.exit_code == 1 and failed.output.startswith("Error:"), failed.output
    crashed = runner.invoke(
        app,
        ["bench", "run", "-o", str(tmp_path / "bad"), "--seeds", "1"]
        + ["--policy", f"boom=always-offload/{__name__}:ExplodingPlacement"],
    )
    assert crashed.exit_code == 1 and isinstance(crashed.exception, RuntimeError)
    assert sorted(item.name for item in tmp_path.iterdir()) == ["out"]
    assert not (tmp_path.parent / "escape").exists()
    listed = runner.invoke(app, ["bench", "scenarios"])
    assert "grid-small" in listed.output and "grid-rush" in listed.output
    assert "least-loaded" in runner.invoke(app, ["bench", "policies"]).output
