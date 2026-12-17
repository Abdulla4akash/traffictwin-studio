"""Command-line entry to the open simulation core."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Annotated

import typer

from traffictwin.env.bench import PolicySet, benchmark_markdown, run_benchmark
from traffictwin.env.mobility import load_fcd
from traffictwin.env.model import EVIDENCE_LABEL, Rsu, Scenario
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES
from traffictwin.env.scenarios import SCENARIOS, scenario_from_mobility
from traffictwin.env.simulator import RunResult

app = typer.Typer(
    no_args_is_help=True,
    help="Compare scheduling policies on the open simulation core (simulated, exploratory).",
)

DEFAULT_POLICY_SETS = (
    "ingress=always-offload/ingress/fixed",
    "least-loaded=always-offload/least-loaded/fixed",
    "reactive=always-offload/least-loaded/reactive",
)


def _fcd_scenario(path: Path, rsus: list[str], duration_s: int | None, rate: float) -> Scenario:
    mobility = load_fcd(path)
    if not rsus:
        raise ValueError("give at least one --rsu x,y position with --fcd")
    units: list[Rsu] = []
    for number, text in enumerate(rsus, start=1):
        x_text, separator, y_text = text.partition(",")
        if not separator:
            raise ValueError(f"cannot read --rsu {text!r}; use x,y in metres")
        units.append(Rsu(rsu_id=f"rsu-{number:02d}", x_m=float(x_text), y_m=float(y_text)))
    last = max(times[-1] for times in mobility.times_us.values()) + mobility.step_us
    return scenario_from_mobility(
        "fcd",
        mobility,
        tuple(units),
        duration_s=duration_s or max(1, last // 1_000_000),
        arrival_rate_per_vehicle_s=rate,
        description=f"Recorded positions from {path.name} with {len(units)} roadside units.",
    )


@app.command("scenarios")
def scenarios() -> None:
    """List the built-in scenarios."""

    for name, factory in SCENARIOS.items():
        typer.echo(f"{name}: {factory().description}")


@app.command("policies")
def policies() -> None:
    """List the baseline policies for each of the three slots."""

    for title, registry in (
        ("Vehicle policies", VEHICLE_POLICIES),
        ("Placement", PLACEMENTS),
        ("Scaling", SCALINGS),
    ):
        typer.echo(f"{title}:")
        for name, factory in registry.items():
            summary = (factory.__doc__ or "").strip().splitlines()[0]
            typer.echo(f"  {name}: {summary}")
    typer.echo("Write a policy set as name=vehicle/placement/scaling.")
    typer.echo("Use module:Class in any slot to run your own policy.")


@app.command("run")
def run(
    output: Annotated[Path, typer.Option("--output", "-o", help="New directory for results.")],
    scenario: Annotated[str, typer.Option(help="Built-in scenario name.")] = "grid-small",
    policy: Annotated[
        list[str] | None,
        typer.Option(help="Policy set as name=vehicle/placement/scaling. First is the baseline."),
    ] = None,
    seeds: Annotated[int, typer.Option(min=1, max=1000, help="Number of matched seeds.")] = 10,
    first_seed: Annotated[int, typer.Option(min=0, help="First seed.")] = 1,
    bundles: Annotated[
        bool, typer.Option(help="Also write every run as a bundle that Studio opens.")
    ] = True,
    fcd: Annotated[
        Path | None, typer.Option(help="SUMO FCD XML file to use instead of a built-in scenario.")
    ] = None,
    rsu: Annotated[
        list[str] | None, typer.Option(help="Roadside unit position x,y in metres (with --fcd).")
    ] = None,
    duration: Annotated[
        int | None, typer.Option(min=1, help="Seconds to simulate (with --fcd).")
    ] = None,
    rate: Annotated[
        float, typer.Option(min=0.001, help="Tasks per vehicle per second (with --fcd).")
    ] = 0.5,
) -> None:
    """Run policy sets on matched seeds and write a paired comparison."""

    # A policy written in the working directory must be importable as module:Class.
    # It goes last on the path so that it cannot shadow an installed module.
    if "" not in sys.path and str(Path.cwd()) not in sys.path:
        sys.path.append(str(Path.cwd()))
    staging: Path | None = None
    try:
        if output.exists() or output.is_symlink():
            raise ValueError(f"{output} already exists. Choose a new directory.")
        if fcd is not None:
            chosen = _fcd_scenario(fcd, rsu or [], duration, rate)
        elif scenario in SCENARIOS:
            chosen = SCENARIOS[scenario]()
        else:
            raise ValueError(f"unknown scenario {scenario!r}. Use one of: {', '.join(SCENARIOS)}")
        policy_sets = [PolicySet.parse(text) for text in (policy or DEFAULT_POLICY_SETS)]
        seed_list = list(range(first_seed, first_seed + seeds))
        # Build beside the destination and publish only a complete result.
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{output.name}-", dir=output.parent))

        def keep(item: PolicySet, seed: int, result: RunResult) -> None:
            from traffictwin.env.bundle import write_run_bundle

            assert staging is not None
            write_run_bundle(result, staging / "runs" / item.name / f"seed-{seed}", label=item.name)

        report = run_benchmark(chosen, policy_sets, seed_list, on_run=keep if bundles else None)
        (staging / "benchmark.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        text = benchmark_markdown(report)
        (staging / "benchmark.md").write_text(text, encoding="utf-8")
        staging.chmod(0o755)
        staging.rename(output)
    except (ValueError, OSError, ImportError, AttributeError, TypeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        # After a successful rename the staging path no longer exists. After any
        # failure, including an error raised inside a user's policy, remove it.
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    typer.echo(text)
    typer.echo(f"{EVIDENCE_LABEL}: wrote {output / 'benchmark.md'} and benchmark.json")
    if bundles:
        typer.echo(f"Open any run in Studio from {output / 'runs'}")
