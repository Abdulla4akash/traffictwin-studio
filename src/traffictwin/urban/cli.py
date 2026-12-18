"""Urban trace study commands: ``traffictwin mobility ...`` and ``traffictwin study ...``.

The services in ``traffictwin.urban.api`` do all of the work. This module only reads
bounded local files, calls the services and publishes new files atomically with
user-private permissions. It never overwrites or deletes an existing path, never
uses the network and never echoes raw input contents: errors name the option and
the path the user gave, not the data.

``mobility import`` writes ``trace.json``, which holds individual vehicle movements.
It is private: keep it on this machine and never share or publish it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import secrets
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Final

import typer

MAX_SMALL_BYTES: Final = 16_000_000
"""Largest settings, manifest, sites, classes, zones or protocol file that is read."""

MAX_OBSERVATION_BYTES: Final = 20_000_000
"""Largest detector observations file that is read."""

MAX_RAW_BYTES: Final = 64_000_000
"""Largest raw local mobility file (.csv or .parquet) that ``mobility import`` reads."""

MAX_TRACE_BYTES: Final = 128_000_000
"""Largest total size of all ``--trace`` files given to one command."""

MAX_TRACES: Final = 40
"""Most ``--trace`` files given to one command (``traffictwin.env.study_plan.MAX_TRACES``)."""

MAX_REPORT_BYTES: Final = 160_000_000
"""Largest study report file that ``study export`` reads."""

MAX_PACKAGE_BYTES: Final = 220_000_000
"""Largest package file that ``study verify`` reads."""

MAX_ERROR_CHARS: Final = 400

PRIVACY_WARNING: Final = (
    "PRIVATE: trace.json holds individual vehicle movements. Keep it on this machine; "
    "do not share, upload or publish it. qa.json holds aggregate checks only."
)

_FILE_MODE: Final = 0o600
_DIR_MODE: Final = 0o700

TraceOption = Annotated[
    list[Path],
    typer.Option(
        "--trace",
        help="Private trace.json from 'mobility import'. Repeat for each trace, in order.",
    ),
]


def register(app: typer.Typer) -> None:
    """Add the ``mobility`` and ``study`` command groups to ``app``."""

    mobility = typer.Typer(
        no_args_is_help=True,
        help="Import local mobility traces privately and check them against detector counts.",
    )
    mobility.command("import")(import_command)
    mobility.command("check")(check_command)
    study = typer.Typer(
        no_args_is_help=True,
        help="Freeze, run, export and verify urban trace studies (simulated, exploratory).",
    )
    study.command("example")(example_command)
    study.command("freeze")(freeze_command)
    study.command("run")(run_command)
    study.command("export")(export_command)
    study.command("verify")(verify_command)
    from traffictwin.urban.siting_cli import register_siting

    register_siting(app, mobility=mobility, study=study)
    app.add_typer(mobility, name="mobility")
    app.add_typer(study, name="study")


def example_command(
    output: Annotated[
        Path, typer.Option("--output", help="New directory for six input templates.")
    ],
) -> None:
    """Write the synthetic corridor example without running a simulation."""

    def work() -> str:
        _check_new(output)
        from traffictwin.urban import api

        _publish_directory(output, api.example_files())
        return f"Wrote synthetic inputs to {output}. All positions and counts are illustrative."

    _execute(work)


def import_command(
    input_path: Annotated[
        Path, typer.Option("--input", help="Local raw mobility file (.csv or .parquet).")
    ],
    manifest: Annotated[Path, typer.Option("--manifest", help="Trace manifest JSON.")],
    output: Annotated[
        Path, typer.Option("--output", help="New directory for trace.json and qa.json.")
    ],
) -> None:
    """Import a local mobility file into a private trace and an aggregate QA summary."""

    def work() -> str:
        _check_new(output)
        suffix = input_path.suffix.lower()
        if suffix not in {".csv", ".parquet"}:
            raise ValueError(f"--input {input_path} must be a .csv or .parquet file")
        raw = _read(input_path, "--input", MAX_RAW_BYTES)
        manifest_raw = _read(manifest, "--manifest", MAX_SMALL_BYTES)
        from traffictwin.urban import api

        trace, qa = api.import_local(raw, manifest_raw, parquet=suffix == ".parquet")
        if not isinstance(trace, bytes) or not trace:
            raise ValueError("the importer returned no trace")
        if len(trace) > MAX_TRACE_BYTES:
            raise ValueError(f"the imported trace is larger than {MAX_TRACE_BYTES} bytes")
        qa_text = _json_text(qa, "QA summary", indent=True)
        _publish_directory(output, {"trace.json": trace, "qa.json": qa_text})
        lines = [
            f"Wrote trace.json and qa.json in {output}",
            f"trace.json sha256 {_sha256(trace)}",
            f"qa.json sha256 {_sha256(qa_text)}",
            *_labels(qa, ("evidence",)),
        ]
        return "\n".join(lines)

    _execute(work, warning=PRIVACY_WARNING)


def check_command(
    trace: Annotated[Path, typer.Option("--trace", help="Private trace.json.")],
    observations: Annotated[
        Path, typer.Option("--observations", help="Local detector observations file.")
    ],
    duration: Annotated[
        int, typer.Option("--duration", help="Compared window in whole seconds (positive).")
    ],
    gate_width_m: Annotated[
        float, typer.Option("--gate-width-m", help="Detector gate width in metres (positive).")
    ],
    output: Annotated[Path, typer.Option("--output", help="New JSON file for the check.")],
) -> None:
    """Compare a private trace with local detector counts and write aggregate results."""

    def work() -> str:
        _check_new_json(output)
        if duration <= 0:
            raise ValueError("--duration must be a positive number of seconds")
        if not math.isfinite(gate_width_m) or gate_width_m <= 0:
            raise ValueError("--gate-width-m must be a positive finite number of metres")
        traces = _read_traces([trace])
        observed = _read(observations, "--observations", MAX_OBSERVATION_BYTES)
        from traffictwin.urban import api

        result = api.check_mobility(
            traces[0], observed, duration_s=duration, gate_width_m=gate_width_m
        )
        text = _json_text(result, "mobility check", indent=True)
        _publish_file(output, text)
        return "\n".join(
            [
                f"Wrote mobility check {output} (sha256 {_sha256(text)})",
                *_labels(result, ("evidence",)),
            ]
        )

    _execute(work)


def freeze_command(
    settings: Annotated[Path, typer.Option("--settings", help="Urban study settings JSON.")],
    trace: TraceOption,
    sites: Annotated[Path, typer.Option("--sites", help="Roadside unit sites table.")],
    output: Annotated[Path, typer.Option("--output", help="New protocol JSON file.")],
    classes: Annotated[
        Path | None, typer.Option("--classes", help="Optional task class table.")
    ] = None,
    zones: Annotated[
        Path | None, typer.Option("--zones", help="Optional zone polygons GeoJSON.")
    ] = None,
) -> None:
    """Check settings and inputs, then write a frozen urban study protocol."""

    def work() -> str:
        _check_new_json(output)
        settings_raw = _read(settings, "--settings", MAX_SMALL_BYTES)
        traces = _read_traces(trace)
        sites_raw = _read(sites, "--sites", MAX_SMALL_BYTES)
        classes_raw = None if classes is None else _read(classes, "--classes", MAX_SMALL_BYTES)
        zones_raw = None if zones is None else _read(zones, "--zones", MAX_SMALL_BYTES)
        from traffictwin.urban import api

        protocol = api.freeze_urban(
            settings_raw, traces, sites_raw, classes=classes_raw, zones=zones_raw
        )
        text = _json_text(protocol, "protocol", indent=False)
        if len(text) > MAX_SMALL_BYTES:
            raise ValueError(f"the protocol is larger than {MAX_SMALL_BYTES} bytes")
        _publish_file(output, text)
        return "\n".join(
            [
                f"Froze protocol {output} (file sha256 {_sha256(text)})",
                *_labels(protocol, ("protocol_sha256", "evidence")),
            ]
        )

    _execute(work)


def run_command(
    protocol: Annotated[Path, typer.Option("--protocol", help="Frozen protocol JSON.")],
    trace: TraceOption,
    output: Annotated[Path, typer.Option("--output", help="New report JSON file.")],
) -> None:
    """Run a frozen urban study protocol on its traces and write the report."""

    def work() -> str:
        _check_new_json(output)
        protocol_raw = _read(protocol, "--protocol", MAX_SMALL_BYTES)
        traces = _read_traces(trace)
        from traffictwin.urban import api

        report = api.run_urban(protocol_raw, traces)
        text = _json_text(report, "report", indent=False)
        if len(text) > MAX_REPORT_BYTES:
            raise ValueError(f"the report is larger than {MAX_REPORT_BYTES} bytes")
        _publish_file(output, text)
        return "\n".join(
            [
                f"Wrote report {output} (file sha256 {_sha256(text)})",
                *_labels(report, ("report_sha256", "evidence")),
                *_labels(_mapping(report.get("protocol")), ("protocol_sha256",)),
            ]
        )

    _execute(work)


def export_command(
    report: Annotated[Path, typer.Option("--report", help="Report JSON from 'study run'.")],
    output: Annotated[Path, typer.Option("--output", help="New package .zip file.")],
    parquet: Annotated[
        bool, typer.Option("--parquet", help="Also include Parquet tables in the package.")
    ] = False,
    publication_date: Annotated[
        str | None,
        typer.Option(
            "--publication-date",
            help="Add RO-Crate metadata dated YYYY-MM-DD. Supply --license too.",
        ),
    ] = None,
    license_text: Annotated[
        str | None,
        typer.Option(
            "--license", help="Public usage terms or licence identifier for the RO-Crate."
        ),
    ] = None,
) -> None:
    """Package a study report as a verifiable .zip file of aggregate results."""

    def work() -> str:
        _check_new(output)
        if output.suffix.lower() != ".zip":
            raise ValueError(f"--output {output} must end in .zip")
        from traffictwin.urban import api

        data = api.read_json(_read(report, "--report", MAX_REPORT_BYTES), limit=MAX_REPORT_BYTES)
        package = api.export_package(
            data, parquet=parquet, publication_date=publication_date, license_text=license_text
        )
        if not isinstance(package, bytes) or not package:
            raise ValueError("the exporter returned no package")
        if len(package) > MAX_PACKAGE_BYTES:
            raise ValueError(f"the package is larger than {MAX_PACKAGE_BYTES} bytes")
        _publish_file(output, package)
        return "\n".join(
            [
                f"Wrote package {output} (sha256 {_sha256(package)})",
                *_labels(data, ("report_sha256", "evidence")),
            ]
        )

    _execute(work)


def verify_command(
    package: Annotated[Path, typer.Argument(help="Package .zip from 'study export'.")],
) -> None:
    """Check a study package's contents against its recorded digests."""

    def work() -> str:
        raw = _read(package, "package", MAX_PACKAGE_BYTES)
        from traffictwin.urban import api

        result = api.verify_package(raw)
        if not isinstance(result, Mapping) or result.get("valid") is not True:
            raise ValueError(f"package {package} did not verify")
        return "\n".join(
            [
                f"Verified package {package} (sha256 {_sha256(raw)})",
                *_labels(result, ("report_sha256", "protocol_sha256", "evidence")),
            ]
        )

    _execute(work)


def _execute(work: Callable[[], str], *, warning: str = "") -> None:
    """Run ``work`` and print its summary, or a one-line error without a traceback."""

    if warning:
        typer.echo(warning, err=True)
    try:
        text = work()
    except (ValueError, OSError) as exc:
        typer.echo(f"Error: {_describe(exc)}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(text)


def _describe(exc: BaseException) -> str:
    """Summarise an error in one bounded line without echoing rejected input values."""

    errors = getattr(exc, "errors", None)
    if callable(errors) and type(exc).__name__ == "ValidationError":
        # pydantic includes the rejected input values in str(exc); report places only.
        try:
            items = [
                f"{'.'.join(str(part) for part in item.get('loc', ())) or 'input'}: "
                f"{item.get('msg', 'invalid')}"
                for item in errors(include_input=False, include_url=False)
            ]
        except Exception:
            items = []
        text = "; ".join(items) or "invalid input"
    elif isinstance(exc, OSError) and exc.strerror:
        text = exc.strerror
    else:
        text = str(exc) or type(exc).__name__
    text = "".join(char if char.isprintable() else " " for char in text)
    if len(text) > MAX_ERROR_CHARS:
        text = text[: MAX_ERROR_CHARS - 3] + "..."
    return text


def _labels(data: object, keys: Sequence[str]) -> list[str]:
    """``key: value`` lines for the plain text ``keys`` that ``data`` really holds."""

    found = _mapping(data)
    return [f"{key}: {found[key]}" for key in keys if isinstance(found.get(key), str)]


def _mapping(data: object) -> Mapping[str, Any]:
    return data if isinstance(data, Mapping) else {}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_text(data: object, what: str, *, indent: bool) -> bytes:
    if not isinstance(data, Mapping):
        raise ValueError(f"the {what} is not a JSON object")
    try:
        if indent:
            text = json.dumps(data, indent=2, sort_keys=True, allow_nan=False)
        else:
            text = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError(f"the {what} holds values that are not finite JSON") from None
    return (text + "\n").encode("utf-8")


def _check_new(output: Path) -> None:
    if output.exists() or output.is_symlink():
        raise ValueError(f"{output} already exists. Choose a new name.")
    if not output.parent.is_dir():
        raise ValueError(f"folder {output.parent} does not exist")


def _check_new_json(output: Path) -> None:
    _check_new(output)
    if output.suffix.lower() != ".json":
        raise ValueError(f"--output {output} must end in .json")


def _read(path: Path, what: str, limit: int) -> bytes:
    """Read one regular local file of at most ``limit`` bytes."""

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise ValueError(f"{what} {path} does not exist") from None
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError(f"{what} {path} is not a regular file")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{what} {path} is larger than {limit} bytes")
    if not raw:
        raise ValueError(f"{what} {path} is empty")
    return raw


def _read_traces(paths: Sequence[Path]) -> list[bytes]:
    """Read traces in order: at most ``MAX_TRACES``, ``MAX_TRACE_BYTES`` together, no repeats."""

    if not paths:
        raise ValueError("give at least one --trace")
    if len(paths) > MAX_TRACES:
        raise ValueError(f"give at most {MAX_TRACES} --trace files, not {len(paths)}")
    for number, path in enumerate(paths, 1):
        if not path.is_file():
            raise ValueError(f"--trace {number} {path} is not a regular file")
    if sum(path.stat().st_size for path in paths) > MAX_TRACE_BYTES:
        raise ValueError(f"the --trace files are larger than {MAX_TRACE_BYTES} bytes together")
    traces: list[bytes] = []
    seen: dict[str, int] = {}
    used = 0
    for number, path in enumerate(paths, 1):
        # Bounded again while reading, in case a file grew after the size check.
        raw = _read(path, f"--trace {number}", MAX_TRACE_BYTES - used)
        used += len(raw)
        digest = _sha256(raw)
        if digest in seen:
            raise ValueError(
                f"--trace {number} repeats --trace {seen[digest]}; give each trace once"
            )
        seen[digest] = number
        traces.append(raw)
    return traces


def _write_private(path: Path, data: bytes) -> None:
    """Create ``path`` with owner-only permissions; fail if anything is already there."""

    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), _FILE_MODE
    )
    # Clean up only after our own O_EXCL succeeded. A collision must never
    # remove someone else's file, even when the failure happens mid-write.
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, _FILE_MODE)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _publish_file(path: Path, data: bytes) -> None:
    """Write ``data`` beside ``path``, then link it into place without replacing anything."""

    _check_new(path)
    temporary = path.with_name(f".{path.name}-{secrets.token_hex(8)}")
    _write_private(temporary, data)  # Fails, and so owns nothing, if the name is taken.
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise ValueError(f"{path} already exists. Choose a new name.") from None
    finally:
        temporary.unlink(missing_ok=True)


def _publish_directory(output: Path, files: Mapping[str, bytes]) -> None:
    """Claim ``output`` empty, build beside it, then rename the complete directory over it.

    On failure only what this call created is removed: the staging directory and the
    claim, the latter only while it is still empty.
    """

    _check_new(output)
    try:
        output.mkdir(mode=_DIR_MODE)
    except FileExistsError:
        raise ValueError(f"{output} already exists. Choose a new name.") from None
    claimed = True
    staging: Path | None = None
    try:
        os.chmod(output, _DIR_MODE)
        staging = Path(tempfile.mkdtemp(prefix=f".{output.name}-", dir=output.parent))
        os.chmod(staging, _DIR_MODE)
        for name, data in files.items():
            _write_private(staging / name, data)
        if os.name == "nt":
            output.rmdir()  # Windows cannot rename onto a directory.
            claimed = False
        # POSIX replaces only an empty directory, so this fails if the claim was filled.
        staging.rename(output)
        staging = None
        claimed = False
    finally:
        if staging is not None:
            with contextlib.suppress(OSError):
                for name in files:
                    (staging / name).unlink(missing_ok=True)
                staging.rmdir()
        if claimed:
            with contextlib.suppress(OSError):
                output.rmdir()
