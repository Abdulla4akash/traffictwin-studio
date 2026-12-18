"""Command-line entry to the open simulation core."""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Annotated, Any

import typer

from traffictwin.env.analysis import AnalysisOptions
from traffictwin.env.bench import PolicySet, benchmark_markdown, run_benchmark
from traffictwin.env.mobility import load_fcd
from traffictwin.env.model import EVIDENCE_LABEL, Rsu, Scenario
from traffictwin.env.options import configure_scenario
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES
from traffictwin.env.scenarios import SCENARIOS, scenario_from_mobility
from traffictwin.env.simulator import RunResult
from traffictwin.env.study_cli import ArtifactOption, ManifestOption, register, run_protocol
from traffictwin.env.sumo_inputs import configure_cli

app = typer.Typer(
    no_args_is_help=True,
    help="Compare scheduling policies on the open simulation core (simulated, exploratory).",
)

configure_cli(app)

DEFAULT_POLICY_SETS = (
    "ingress=always-offload/ingress/fixed",
    "least-loaded=always-offload/least-loaded/fixed",
    "reactive=always-offload/least-loaded/reactive",
)


# Signals that end a run. Each one is turned into an exception while a run is in
# progress, so that the partial output can be removed before the signal takes its
# usual effect. SIGKILL cannot be caught by any process.
_STOP_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)
)


class _Interrupted(BaseException):
    """A stop signal arrived. ``except Exception`` in a user policy does not catch it."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


class _SignalGuard:
    """Hold stop signals while a run builds its output, then hand them to the previous handlers.

    The first stop signal raises ``_Interrupted`` once. Later ones are only recorded,
    so that cleanup can finish. After ``restore`` the previous handlers are back and
    ``deliver`` sends the recorded signal to them. Only the main thread can set
    signal handlers. Elsewhere, and for any signal that is ignored or has a handler
    not set from Python, nothing is changed.
    """

    def __init__(self) -> None:
        self.previous: dict[int, Any] = {}
        self.pending: int | None = None
        self.armed = False

    def install(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        self.armed = True
        for signum in _STOP_SIGNALS:
            try:
                current = signal.getsignal(signum)
            except (OSError, ValueError):
                continue
            if current is None or current == signal.SIG_IGN:
                continue
            # Record first, so that a signal arriving right after the swap is still undone.
            self.previous[signum] = current
            try:
                signal.signal(signum, self._handle)
            except (OSError, ValueError):
                del self.previous[signum]

    def _handle(self, signum: int, frame: FrameType | None) -> None:
        if self.pending is None:
            self.pending = signum
        if self.armed:
            self.armed = False
            raise _Interrupted(signum)

    def disarm(self) -> None:
        self.armed = False

    def restore(self) -> None:
        self.armed = False
        while self.previous:
            signum, handler = self.previous.popitem()
            signal.signal(signum, handler)

    def deliver(self) -> None:
        """Send the recorded signal again, now that the previous handler is back in place."""

        if self.pending is not None:
            signal.raise_signal(self.pending)


def _settle(guard: _SignalGuard, action: Callable[[], None]) -> None:
    """Run a cleanup step to the end even if the first stop signal lands inside it.

    The guard raises at most once, and every cleanup step can be repeated safely.
    """

    while True:
        try:
            guard.disarm()
            action()
            return
        except _Interrupted:
            continue


def _already_exists(output: Path) -> ValueError:
    message = f"{output} already exists. Choose a new directory."
    try:
        empty = output.is_dir() and not output.is_symlink() and not any(output.iterdir())
        prefix = f".{output.name}-"
        staged = empty and any(
            item.name.startswith(prefix) for item in output.parent.iterdir() if item.is_dir()
        )
    except OSError:
        staged = False
    if staged:
        message += (
            f" It is empty and a hidden {prefix}* directory sits beside it, which a run that "
            "was killed (for example with SIGKILL) leaves behind. If no run is still using "
            "them, delete both yourself and run again."
        )
    return ValueError(message)


class _Output:
    """Own the result directory: claim it first, build beside it, publish complete results only.

    The result directory is created empty at the start, which claims the name: a
    second run, or another program, cannot take it. Results are built in a hidden
    staging directory beside it and renamed over the empty claim at the end. After a
    failure only what this run created is removed, and directories only while empty.
    """

    def __init__(self, output: Path) -> None:
        self.output = output
        self.parents: list[Path] = []
        self.claimed = False
        self.staging: Path | None = None

    def claim(self) -> Path:
        missing: list[Path] = []
        parent = self.output.parent
        while not (parent.exists() or parent.is_symlink()):
            missing.append(parent)
            parent = parent.parent
        for directory in reversed(missing):
            try:
                directory.mkdir()
            except FileExistsError:
                if not directory.is_dir():
                    raise NotADirectoryError(f"{directory} is not a directory") from None
                continue  # Created by someone else at the same time: not ours to remove.
            self.parents.append(directory)
        try:
            self.output.mkdir()
        except FileExistsError:
            raise _already_exists(self.output) from None
        self.claimed = True
        self.staging = Path(
            tempfile.mkdtemp(prefix=f".{self.output.name}-", dir=self.output.parent)
        )
        return self.staging

    def publish(self) -> None:
        assert self.staging is not None
        if os.name == "posix":
            # The claim was made with the user's umask. Publishing must never
            # open a private experiment to more users than that original claim.
            self.staging.chmod(self.output.stat().st_mode & 0o777)
        if os.name == "nt":
            # Windows cannot rename onto a directory. Removing the claim fails unless it
            # is still empty, and the rename below never replaces anything there.
            self.output.rmdir()
            self.claimed = False
        # POSIX replaces only an empty directory, so this fails if anything was put in
        # the claimed directory meanwhile.
        self.staging.rename(self.output)
        self.staging = None
        self.claimed = False
        self.parents.clear()

    def discard(self) -> list[Path]:
        """Remove what this run created and return any of it that could not be removed."""

        left: list[Path] = []
        if self.staging is not None:
            shutil.rmtree(self.staging, ignore_errors=True)
            if os.path.lexists(self.staging):
                left.append(self.staging)
            self.staging = None
        if self.claimed:
            try:
                self.output.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                left.append(self.output)
            self.claimed = False
        for directory in reversed(self.parents):
            try:
                directory.rmdir()
            except OSError:
                break  # Not empty, so it now holds something that is not ours.
        self.parents.clear()
        return left


def _fcd_scenario(path: Path, rsus: list[str], duration_s: int | None, rate: float) -> Scenario:
    mobility = load_fcd(path)
    if not rsus:
        raise ValueError("give at least one --rsu x,y position with --fcd")
    if not math.isfinite(rate):
        raise ValueError("--rate must be a finite number")
    units: list[Rsu] = []
    for number, text in enumerate(rsus, start=1):
        x_text, separator, y_text = text.partition(",")
        try:
            x_m, y_m = float(x_text), float(y_text)
        except ValueError:
            separator = ""
        if not separator or not (math.isfinite(x_m) and math.isfinite(y_m)):
            raise ValueError(f"cannot read --rsu {text!r}; use x,y in metres as finite numbers")
        units.append(Rsu(rsu_id=f"rsu-{number:02d}", x_m=x_m, y_m=y_m))
    last = max(times[-1] for times in mobility.times_us.values()) + mobility.step_us
    if duration_s is None:
        duration_s = max(1, (last + 999_999) // 1_000_000)
        # Even two finite XML times can imply a practically unbounded workload.
        # Large spans require an explicit horizon. Explicit runs stay uncapped.
        if duration_s > 5_000_000:
            raise ValueError("FCD implies over 5,000,000 seconds. Choose --duration explicitly.")
    return scenario_from_mobility(
        "fcd",
        mobility,
        tuple(units),
        duration_s=duration_s,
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
    typer.echo("Use module:Class or module:function in any slot to run your own policy.")


@app.command("run")
def run(
    ctx: typer.Context,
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
        list[Path] | None,
        typer.Option(
            help="SUMO FCD XML file to use instead of a built-in scenario. "
            "With --protocol, repeat for each trace in the frozen order."
        ),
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
    model_config: Annotated[
        Path | None, typer.Option(help="JSON with model options, link inputs and observation age.")
    ] = None,
    rank_metric: Annotated[
        str | None,
        typer.Option(
            help="Rank by on_time_rate, drop_rate, mean_latency_ms, p95_latency_ms or unit_seconds."
        ),
    ] = None,
    equivalence_margin: Annotated[
        float | None, typer.Option(help="Symmetric margin in the ranked metric's units.")
    ] = None,
    power_effect: Annotated[
        float | None, typer.Option(help="Minimum effect for matched-seed sample planning.")
    ] = None,
    target_power: Annotated[
        float, typer.Option(min=0.5, max=0.999, help="Desired power for --power-effect.")
    ] = 0.8,
    protocol: Annotated[
        Path | None,
        typer.Option(help="Frozen study protocol from bench plan freeze. Fixes every setting."),
    ] = None,
    policy_artifact: ArtifactOption = None,
    policy_manifest: ManifestOption = None,
) -> None:
    """Run policy sets on matched seeds and write a paired comparison.

    With --protocol, run a frozen study instead (see bench plan freeze).
    """

    if protocol is not None:
        run_protocol(
            ctx,
            protocol=protocol,
            output=output,
            fcd=fcd or [],
            policy_artifact=policy_artifact,
            policy_manifest=policy_manifest,
        )
        return
    # A policy written in the working directory must be importable as module:Class.
    # It goes last on the path so that it cannot shadow an installed module.
    if "" not in sys.path and str(Path.cwd()) not in sys.path:
        sys.path.append(str(Path.cwd()))
    guard = _SignalGuard()
    text: str | None = None
    error: Exception | None = None
    try:
        try:
            guard.install()
            if output.exists() or output.is_symlink():
                raise _already_exists(output)
            if policy_artifact is not None or policy_manifest is not None:
                raise ValueError("--policy-artifact and --policy-manifest need --protocol")
            if fcd and len(fcd) > 1:
                raise ValueError("give one --fcd without --protocol, or use bench sweep")
            if fcd:
                chosen = _fcd_scenario(fcd[0], rsu or [], duration, rate)
            elif scenario in SCENARIOS:
                chosen = SCENARIOS[scenario]()
            else:
                raise ValueError(
                    f"unknown scenario {scenario!r}. Use one of: {', '.join(SCENARIOS)}"
                )
            if model_config is not None:
                chosen = configure_scenario(chosen, model_config)
            analysis = AnalysisOptions(rank_metric, equivalence_margin, power_effect, target_power)
            policy_sets = [PolicySet.parse(item) for item in (policy or DEFAULT_POLICY_SETS)]
            seed_list = list(range(first_seed, first_seed + seeds))
            text = _write(
                output,
                guard,
                chosen,
                policy_sets,
                seed_list,
                bundles=bundles,
                analysis=analysis,
                include_mobility_digest=bool(fcd),
            )
        except (ValueError, OSError, ImportError, AttributeError, TypeError) as exc:
            error = exc
        except _Interrupted:
            pass
    finally:
        # Any other error, such as one raised inside a user's policy, keeps its traceback.
        _settle(guard, guard.restore)
    if guard.pending is not None:
        name = signal.Signals(guard.pending).name
        if text is None:
            typer.echo(f"Stopped by {name} before the run finished; nothing was written.", err=True)
        else:
            typer.echo(f"Stopped by {name} after writing {output}.", err=True)
        # The previous handler now decides: by default the process ends by this signal.
        guard.deliver()
        raise typer.Exit(code=128 + guard.pending)
    if error is not None:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from error
    assert text is not None
    typer.echo(text)
    typer.echo(f"{EVIDENCE_LABEL}: wrote {output / 'benchmark.md'} and benchmark.json")
    if bundles:
        typer.echo(f"Open any run in Studio from {output / 'runs'}")


def _write(
    output: Path,
    guard: _SignalGuard,
    scenario: Scenario,
    policy_sets: list[PolicySet],
    seeds: list[int],
    *,
    bundles: bool,
    analysis: AnalysisOptions,
    include_mobility_digest: bool = False,
) -> str:
    """Run the benchmark into a new directory and return the Markdown report.

    On any failure, including an error raised inside a user's policy or a stop
    signal, remove everything this run created and report what could not be removed.
    """

    target = _Output(output)
    published = False
    try:
        staging = target.claim()

        def keep(item: PolicySet, seed: int, result: RunResult) -> None:
            from traffictwin.env.bundle import write_run_bundle

            write_run_bundle(result, staging / "runs" / item.name / f"seed-{seed}", label=item.name)

        report = run_benchmark(
            scenario,
            policy_sets,
            seeds,
            on_run=keep if bundles else None,
            rank_metric=analysis.metric,
            equivalence_margin=analysis.equivalence_margin,
            power_effect=analysis.power_effect,
            target_power=analysis.target_power,
            include_mobility_digest=include_mobility_digest,
        )
        if "result_card" in report:
            (staging / "result-card.json").write_text(
                json.dumps(report["result_card"], indent=2, sort_keys=True, allow_nan=False) + "\n",
                encoding="utf-8",
            )
        (staging / "benchmark.json").write_text(
            json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
        )
        text = benchmark_markdown(report)
        (staging / "benchmark.md").write_text(text, encoding="utf-8")
        if guard.pending is not None:
            # A signal arrived but was swallowed by user code. Do not publish.
            raise _Interrupted(guard.pending)
        target.publish()
        published = True
        return text
    finally:
        if not published:
            _settle(guard, lambda: _discard(target))


def _discard(target: _Output) -> None:
    for path in target.discard():
        typer.echo(f"Could not remove {path}; check it and remove it yourself.", err=True)


register(app)
