"""Study commands: ``bench plan freeze``, ``bench run --protocol`` and ``bench sweep``.

The study services (``traffictwin.env.study_plan`` and ``traffictwin.env.study``)
do all of the work. This module only reads inputs, calls the services and
publishes the results. Plan settings and protocols are strict JSON data: they never
name a file to read or code to import. Traces, placement tables and training
manifests are given on the command line, in order.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import secrets
import shlex
import signal
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from traffictwin.env.mobility import load_fcd
from traffictwin.env.model import EVIDENCE_LABEL, MobilityTrace

if TYPE_CHECKING:
    from traffictwin.env.cli import _SignalGuard
    from traffictwin.env.holdout import TrainingManifest
    from traffictwin.env.study_plan import FrozenStudy, StudyPlan

MAX_INPUT_BYTES = 16 * 1024 * 1024
"""Largest settings, protocol, manifest or placement-table file that is read."""

MAX_FCD_SAMPLES = 5_000_000
"""Vehicle samples read from all ``--fcd`` traces together (``load_fcd``'s per-file limit)."""

STUDY_FILES = ("study.json", "study.md", "protocol.json", "runs.csv")

RUN_COLUMNS = (
    "trace",
    "seed",
    "variant",
    "outage",
    "age_ms",
    "policy",
    "offered",
    "on_time",
    "dropped",
    "on_time_rate",
    "T1_offered",
    "T1_on_time",
    "T2_offered",
    "T2_on_time",
    "T3_offered",
    "T3_on_time",
    "window_offered",
    "window_on_time",
    "outage_drops",
    "recovery_offered",
    "recovery_on_time",
    "macro_on_time_rate",
    "status",
    "scenario_sha256",
    "tasks_sha256",
)
"""Columns of ``runs.csv``: one flat row per simulated run."""

_INPUT_OPTIONS = frozenset({"output", "fcd", "policy_artifact", "policy_manifest"})
# Options that may accompany --protocol on ``bench run``. The protocol fixes everything else.
PROTOCOL_RUN_OPTIONS = _INPUT_OPTIONS | {"protocol"}
# Options that may accompany --config on ``bench sweep``. The other flags write a plan instead.
SWEEP_CONFIG_OPTIONS = _INPUT_OPTIONS | {"config"}

_AXES = {"state_age_ms": "ages_ms"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "|")

FcdOption = Annotated[
    list[Path] | None,
    typer.Option(help="SUMO FCD XML trace. Repeat for independent traces, in the same order."),
]
ArtifactOption = Annotated[
    Path | None,
    typer.Option(help="Placement table (traffictwin.placement.v1 JSON) for the learned rule."),
]
ManifestOption = Annotated[
    Path | None, typer.Option(help="Training manifest JSON for --policy-artifact.")
]


def register(app: typer.Typer) -> None:
    """Add ``sweep`` and ``plan freeze`` to the benchmark command group."""

    plan_app = typer.Typer(
        no_args_is_help=True,
        help="Freeze a study protocol before running it (simulated, exploratory).",
    )
    plan_app.command("freeze")(freeze)
    app.command("sweep")(sweep)
    app.add_typer(plan_app, name="plan")


def freeze(
    config: Annotated[Path, typer.Option(help="Plan settings JSON.")],
    output: Annotated[Path, typer.Option("--output", "-o", help="New protocol file.")],
    parent: Annotated[
        Path | None, typer.Option(help="Earlier protocol that this one amends.")
    ] = None,
    amendment: Annotated[
        str | None, typer.Option(help="Why the earlier protocol changed (with --parent).")
    ] = None,
    fcd: FcdOption = None,
    policy_artifact: ArtifactOption = None,
    policy_manifest: ManifestOption = None,
) -> None:
    """Check plan settings and inputs, then write a frozen protocol for bench run --protocol."""

    def work(guard: _SignalGuard) -> str:
        if (parent is None) != (amendment is None):
            raise ValueError("give --parent and --amendment together to amend a protocol")
        _check_new(output)
        from traffictwin.env.study_plan import FrozenStudy, StudyPlan, freeze_study, read_record

        plan = read_record(StudyPlan, _read(config, "plan settings"))
        prior = None if parent is None else read_record(FrozenStudy, _read(parent, "protocol"))
        traces = _traces(fcd or ())
        artifact, manifest = _policy_inputs(policy_artifact, policy_manifest)
        frozen = freeze_study(
            plan,
            traces=traces,
            artifact=artifact,
            manifest=manifest,
            parent=prior,
            amendment=amendment,
        )
        _write_new_file(output, guard, frozen.model_dump_json(indent=2) + "\n")
        inputs = "".join(f" --fcd {shlex.quote(str(path))}" for path in fcd or ())
        if policy_artifact is not None:
            inputs += f" --policy-artifact {shlex.quote(str(policy_artifact))}"
        if policy_manifest is not None:
            inputs += f" --policy-manifest {shlex.quote(str(policy_manifest))}"
        return (
            f"{EVIDENCE_LABEL}: froze protocol {frozen.protocol_sha256} in {output}\n"
            f"Run it with: traffictwin bench run --protocol {shlex.quote(str(output))}{inputs}"
            " --output study-results"
        )

    _execute(work)


def run_protocol(
    ctx: typer.Context,
    *,
    protocol: Path,
    output: Path,
    fcd: Sequence[Path],
    policy_artifact: Path | None,
    policy_manifest: Path | None,
) -> None:
    """``bench run --protocol``: run a frozen protocol into a new directory."""

    def work(guard: _SignalGuard) -> str:
        _reject_explicit(ctx, PROTOCOL_RUN_OPTIONS, "--protocol, which fixes every study setting")
        _check_new(output)
        from traffictwin.env.study_plan import FrozenStudy, read_record

        frozen = read_record(FrozenStudy, _read(protocol, "protocol"))
        traces = _traces(fcd)
        artifact, manifest = _policy_inputs(policy_artifact, policy_manifest)
        return _publish_study(output, guard, frozen, traces, artifact, manifest)

    _execute(work, footer=_wrote(output))


def sweep(
    ctx: typer.Context,
    output: Annotated[Path, typer.Option("--output", "-o", help="New directory for the study.")],
    config: Annotated[
        Path | None,
        typer.Option(help="Plan settings JSON, as for bench plan freeze, instead of the flags."),
    ] = None,
    mobility_seeds: Annotated[
        int | None,
        typer.Option(min=1, max=40, help="Generated grid traces (default 3). Not with --fcd."),
    ] = None,
    seeds: Annotated[int | None, typer.Option(help="Task seeds per trace (default 2).")] = None,
    first_seed: Annotated[int | None, typer.Option(help="First task seed (default 1).")] = None,
    axis: Annotated[
        list[str] | None,
        typer.Option(help="Swept values, such as state_age_ms=0,50,200 (the default)."),
    ] = None,
    variant: Annotated[
        list[str] | None,
        typer.Option(
            help="independent, shared, fixed-rate or fixed-shared. Repeat for several "
            "(default independent)."
        ),
    ] = None,
    placement: Annotated[
        list[str] | None,
        typer.Option(
            help="ingress, least-loaded, power-of-two, random or learned. Repeat, baseline first "
            "(default ingress and least-loaded)."
        ),
    ] = None,
    duration: Annotated[int | None, typer.Option(help="Seconds per run (default 30).")] = None,
    rate: Annotated[
        float | None, typer.Option(help="Tasks per vehicle per second (default 0.5).")
    ] = None,
    vehicles: Annotated[
        int | None,
        typer.Option(help="Vehicles on each generated grid (default 24). Not with --fcd."),
    ] = None,
    rsu: Annotated[
        list[str] | None,
        typer.Option(help="Roadside unit position x,y in metres (with --fcd). Repeat for each."),
    ] = None,
    fcd: FcdOption = None,
    policy_artifact: ArtifactOption = None,
    policy_manifest: ManifestOption = None,
) -> None:
    """Freeze and run a study in one step: placement rules across state ages and traces."""

    def work(guard: _SignalGuard) -> str:
        if config is not None:
            _reject_explicit(ctx, SWEEP_CONFIG_OPTIONS, "--config; put those settings in the file")
        _check_new(output)
        from traffictwin.env.study_plan import StudyPlan, freeze_study, read_record

        traces = _traces(fcd or ())
        if config is not None:
            # Recorded ``sites`` in the file already mean "no generated grid".
            plan = read_record(StudyPlan, _read(config, "plan settings"))
        else:
            plan = _flag_plan(
                external=bool(traces),
                mobility_seeds=mobility_seeds,
                seeds=seeds,
                first_seed=first_seed,
                axis=axis or [],
                variant=variant or [],
                placement=placement or [],
                duration=duration,
                rate=rate,
                vehicles=vehicles,
                rsu=rsu or [],
            )
        artifact, manifest = _policy_inputs(policy_artifact, policy_manifest)
        frozen = freeze_study(plan, traces=traces, artifact=artifact, manifest=manifest)
        return _publish_study(output, guard, frozen, traces, artifact, manifest)

    _execute(work, footer=_wrote(output))


def runs_csv(report: Mapping[str, Any]) -> str:
    """Return ``report["runs"]`` as CSV with ``RUN_COLUMNS``.

    Every cell is a flat value. Text that a spreadsheet would read as a formula is
    prefixed with ``'``. A missing window is an empty cell.
    """

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(RUN_COLUMNS)
    try:
        for row in report["runs"]:
            values: list[object] = [row[name] for name in RUN_COLUMNS[:10]]
            for name in ("T1", "T2", "T3"):
                values += _pair(row["classes"][name])
            values += [*_pair(row["window"]), row["outage_drops"], *_pair(row["recovery"])]
            values += [row[name] for name in RUN_COLUMNS[-4:]]
            writer.writerow([_cell(value) for value in values])
    except (KeyError, TypeError) as exc:
        raise ValueError(f"the study report has an incomplete run row ({exc!r})") from None
    return buffer.getvalue()


def _pair(counts: Mapping[str, object] | None) -> list[object]:
    """``offered`` and ``on_time`` of a count block; a missing block is two empty cells."""

    return [None, None] if counts is None else [counts["offered"], counts["on_time"]]


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value
    if isinstance(value, bool | int | float):
        return json.dumps(value, allow_nan=False)
    raise ValueError(f"runs.csv holds flat values only, not {type(value).__name__}")


def _execute(work: Callable[[_SignalGuard], str], footer: str = "") -> None:
    """Run ``work`` under the benchmark's stop-signal guard and report like ``bench run``."""

    from traffictwin.env import cli as bench

    guard = bench._SignalGuard()
    text: str | None = None
    error: Exception | None = None
    try:
        try:
            guard.install()
            text = work(guard)
        except (ValueError, OSError) as exc:
            error = exc
        except bench._Interrupted:
            pass
    finally:
        bench._settle(guard, guard.restore)
    if guard.pending is not None:
        name = signal.Signals(guard.pending).name
        state = "before it finished; nothing was written" if text is None else "after writing"
        typer.echo(f"Stopped by {name} {state}.", err=True)
        guard.deliver()
        raise typer.Exit(code=128 + guard.pending)
    if error is not None:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from error
    assert text is not None
    typer.echo(text)
    if footer:
        typer.echo(footer)


def _wrote(output: Path) -> str:
    return f"{EVIDENCE_LABEL}: wrote {', '.join(STUDY_FILES)} in {output}"


def _reject_explicit(ctx: typer.Context, allowed: Collection[str], reason: str) -> None:
    """Refuse every option given on the command line or environment that is not ``allowed``."""

    given = []
    for param in ctx.command.params:
        if param.name is None or param.name in allowed:
            continue
        source = ctx.get_parameter_source(param.name)
        if source is not None and source.name not in {"DEFAULT", "DEFAULT_MAP"}:
            given.append("/".join([param.opts[0], *getattr(param, "secondary_opts", [])]))
    if given:
        raise ValueError(f"{', '.join(given)} cannot be combined with {reason}")


def _check_new(output: Path) -> None:
    if output.exists() or output.is_symlink():
        raise ValueError(f"{output} already exists. Choose a new name.")


def _read(path: Path, what: str) -> bytes:
    """Read a small regular file, refusing anything over ``MAX_INPUT_BYTES``."""

    if not path.is_file():
        raise ValueError(f"{what} {path} is not a file")
    with path.open("rb") as handle:
        raw = handle.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError(f"{what} {path} is larger than {MAX_INPUT_BYTES} bytes")
    return raw


def _traces(paths: Sequence[Path]) -> tuple[MobilityTrace, ...]:
    """Load FCD traces in order. The same content twice is not an independent trace.

    At most ``MAX_TRACES`` traces, checked before any is read, holding at most
    ``MAX_FCD_SAMPLES`` vehicle samples together.
    """

    from traffictwin.env.study_plan import MAX_TRACES

    if len(paths) > MAX_TRACES:
        raise ValueError(f"give at most {MAX_TRACES} --fcd traces, not {len(paths)}")
    seen: dict[str, Path] = {}
    traces = []
    used = 0
    for path in paths:
        if not path.is_file():
            raise ValueError(f"--fcd {path} is not a file")
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if digest in seen:
            raise ValueError(f"--fcd {path} repeats {seen[digest]}; give each trace once")
        seen[digest] = path
        try:
            trace = load_fcd(path, max_samples=MAX_FCD_SAMPLES - used)
        except ValueError as exc:
            if not used:
                raise
            raise ValueError(
                f"{exc} (the --fcd traces share {MAX_FCD_SAMPLES:,} vehicle samples "
                f"and earlier traces hold {used:,})"
            ) from exc
        used += sum(len(times) for times in trace.times_us.values())
        traces.append(trace)
    return tuple(traces)


def _policy_inputs(
    artifact: Path | None, manifest: Path | None
) -> tuple[bytes | None, TrainingManifest | None]:
    if manifest is not None and artifact is None:
        raise ValueError("--policy-manifest describes a --policy-artifact; give both")
    from traffictwin.env.holdout import TrainingManifest
    from traffictwin.env.study_plan import read_record

    data = None if artifact is None else _read(artifact, "policy artifact")
    record = None
    if manifest is not None:
        record = read_record(TrainingManifest, _read(manifest, "policy manifest"))
    return data, record


def _flag_plan(
    *,
    external: bool,
    mobility_seeds: int | None,
    seeds: int | None,
    first_seed: int | None,
    axis: Sequence[str],
    variant: Sequence[str],
    placement: Sequence[str],
    duration: int | None,
    rate: float | None,
    vehicles: int | None,
    rsu: Sequence[str],
) -> StudyPlan:
    """Build plan settings from the sweep flags. Unset flags keep the plan's defaults."""

    from traffictwin.env.study_plan import StudyPlan

    settings: dict[str, Any] = {}
    if external:
        if mobility_seeds is not None:
            raise ValueError("--mobility-seeds generates grid traces; leave it out with --fcd")
        if vehicles is not None:
            raise ValueError("--vehicles sizes generated grids; leave it out with --fcd")
        if not rsu:
            raise ValueError("give at least one --rsu x,y position with --fcd")
        settings["mobility_seeds"] = []
        sites = [_site(text) for text in rsu]
        _check_unique(sites, "--rsu")
        settings["sites"] = sites
    elif rsu:
        raise ValueError("--rsu places roadside units on --fcd traces; the grid has its own")
    elif mobility_seeds is not None:
        settings["mobility_seeds"] = list(range(mobility_seeds))
    if rate is not None and not math.isfinite(rate):
        raise ValueError("--rate must be a finite number")
    for key, value in (
        ("seeds_per_trace", seeds),
        ("first_seed", first_seed),
        ("duration_s", duration),
        ("rate", rate),
        ("vehicles", vehicles),
    ):
        if value is not None:
            settings[key] = value
    if variant:
        _check_unique(variant, "--variant")
        settings["variants"] = list(variant)
    if placement:
        _check_unique(placement, "--placement")
        settings["policies"] = list(placement)
    settings.update(_axes(axis))
    return StudyPlan.model_validate_json(json.dumps(settings))


def _axes(texts: Sequence[str]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for text in texts:
        name, separator, values = text.partition("=")
        field = _AXES.get(name.strip())
        if not separator or field is None:
            raise ValueError(f"cannot read --axis {text!r}; use {', '.join(_AXES)}=0,50,200")
        if field in found:
            raise ValueError(f"--axis {name.strip()} is given twice")
        try:
            found[field] = [int(value) for value in values.split(",")]
        except ValueError:
            raise ValueError(f"--axis {text!r} needs whole milliseconds such as 0,50,200") from None
    return found


def _site(text: str) -> tuple[float, float]:
    x_text, separator, y_text = text.partition(",")
    try:
        site = (float(x_text), float(y_text))
    except ValueError:
        site = (math.nan, math.nan)
    if not separator or not all(math.isfinite(value) for value in site):
        raise ValueError(f"cannot read --rsu {text!r}; use x,y in metres as finite numbers")
    return site


def _check_unique(values: Sequence[object], flag: str) -> None:
    repeated = sorted({str(value) for value in values if values.count(value) > 1})
    if repeated:
        raise ValueError(f"{flag} repeats {', '.join(repeated)}")


def _write_new_file(path: Path, guard: _SignalGuard, text: str) -> None:
    """Write ``text`` beside ``path`` and link it into place, never replacing a file."""

    _check_new(path)
    if not path.parent.is_dir():
        raise ValueError(f"folder {path.parent} does not exist")
    temporary = path.with_name(f".{path.name}-{secrets.token_hex(8)}")
    # Create the temporary file before the cleanup below owns it: if the name is
    # already taken, that file belongs to someone else and must stay.
    handle = temporary.open("x", encoding="utf-8", newline="\n")
    try:
        with handle:
            handle.write(text)
        if guard.pending is not None:
            from traffictwin.env.cli import _Interrupted

            raise _Interrupted(guard.pending)
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise ValueError(f"{path} already exists. Choose a new name.") from None
        guard.disarm()
    finally:
        temporary.unlink(missing_ok=True)


def _publish_study(
    output: Path,
    guard: _SignalGuard,
    frozen: FrozenStudy,
    traces: Sequence[MobilityTrace],
    artifact: bytes | None,
    manifest: TrainingManifest | None,
) -> str:
    """Run the study into a new directory and return the Markdown report.

    Uses the same claim, staging and publication as ``bench run``: on any failure or
    stop signal, everything this run created is removed.
    """

    from traffictwin.env import cli as bench
    from traffictwin.env.study import run_study, study_markdown

    target = bench._Output(output)
    published = False
    try:
        staging = target.claim()
        report = run_study(frozen, traces=traces, artifact=artifact, manifest=manifest)
        text = study_markdown(report)
        files = {
            "study.json": json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
            "study.md": text,
            "protocol.json": frozen.model_dump_json(indent=2) + "\n",
            "runs.csv": runs_csv(report),
        }
        for name, content in files.items():
            (staging / name).write_text(content, encoding="utf-8", newline="\n")
        if guard.pending is not None:
            raise bench._Interrupted(guard.pending)
        target.publish()
        published = True
        return text
    finally:
        if not published:
            bench._settle(guard, lambda: bench._discard(target))
