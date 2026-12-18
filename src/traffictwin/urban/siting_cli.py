"""Urban siting v2 commands: ``mobility window``, ``study audit`` and ``siting ...``.

``mobility window`` cuts one local mobility file into private per-window traces.
``siting`` freezes, runs, exports and verifies a comparison of two to four named
roadside unit site plans on those traces. ``study audit`` checks a verified
single-study package from ``study export``.

The services do all of the work and are imported only when a command runs. This
module reads bounded local files, calls the services and publishes new files with
the helpers of ``traffictwin.urban.cli``: it never overwrites or deletes an existing
path, never follows a symbolic link inside a ``--windows-dir`` and never echoes raw
input contents. All siting results are simulated and exploratory.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Final

import typer

from traffictwin.urban import cli as base

MIN_PLANS: Final = 2
"""Fewest ``--sites NAME=FILE`` plans; the first is the reference."""

MAX_PLANS: Final = 4
"""Most ``--sites NAME=FILE`` plans."""

MAX_FOLDER_ENTRIES: Final = 1_000
"""Most entries a ``--windows-dir`` may hold."""

CONTEXTS: Final = "contexts.json"
AUDIT: Final = "window-audit.json"
FREEZE_FILES: Final = ("protocol.json", "support.csv", "resolution.json")

WINDOW_WARNING: Final = (
    "PRIVATE: the trace-NN.json files hold individual vehicle movements and the folder "
    "describes your local windows. Keep it on this machine; do not share, upload or "
    "publish it."
)

_NUMBERED: Final = re.compile(r"(trace|qa)-([0-9]{1,3})\.json")
_FLAT: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}\.[a-z]{2,8}")

OptionalTraces = Annotated[
    list[Path] | None,
    typer.Option(
        "--trace",
        help="Private window trace JSON. Repeat for each trace, in order. "
        "Use this or --windows-dir.",
    ),
]
WindowsDir = Annotated[
    Path | None,
    typer.Option(
        "--windows-dir",
        help="Private folder from 'mobility window'. Reads trace-01.json, trace-02.json, "
        "... in number order. Use this or --trace.",
    ),
]


def register_siting(app: typer.Typer, *, mobility: typer.Typer, study: typer.Typer) -> None:
    """Add ``mobility window``, ``study audit`` and the ``siting`` group, once each.

    ``traffictwin.urban.cli.register`` calls this with its own command groups.
    """

    mobility.command("window")(window_command)
    study.command("audit")(audit_command)
    siting = typer.Typer(
        no_args_is_help=True,
        help="Compare two to four roadside unit site plans on private window traces "
        "(simulated, exploratory).",
    )
    siting.command("example")(example_command)
    siting.command("freeze")(freeze_command)
    siting.command("run")(run_command)
    siting.command("export")(export_command)
    siting.command("verify")(verify_command)
    siting.command("audit")(siting_audit_command)
    app.add_typer(siting, name="siting")


def window_command(
    input_path: Annotated[
        Path, typer.Option("--input", help="Local raw mobility file (.csv or .parquet).")
    ],
    manifest: Annotated[Path, typer.Option("--manifest", help="Trace manifest JSON.")],
    windows: Annotated[
        Path,
        typer.Option(
            "--windows",
            help="windows.csv: window_id,start_local,duration_s,day_type,period,block_id.",
        ),
    ],
    time_zone: Annotated[
        str, typer.Option("--time-zone", help="IANA time zone of start_local, e.g. Europe/London.")
    ],
    output: Annotated[
        Path, typer.Option("--output", help="New private folder for the window traces.")
    ],
) -> None:
    """Cut a local mobility file into private traces, one per declared local time window."""

    def work() -> str:
        base._check_new(output)
        suffix = input_path.suffix.lower()
        if suffix not in {".csv", ".parquet"}:
            raise ValueError(f"--input {input_path} must be a .csv or .parquet file")
        if not time_zone.strip():
            raise ValueError("--time-zone must name a time zone such as Europe/London")
        raw = base._read(input_path, "--input", base.MAX_RAW_BYTES)
        manifest_raw = base._read(manifest, "--manifest", base.MAX_SMALL_BYTES)
        windows_raw = base._read(windows, "--windows", base.MAX_SMALL_BYTES)
        from traffictwin.urban import windows as cutter

        files = cutter.cut_windows(
            raw, manifest_raw, windows_raw, time_zone=time_zone, parquet=suffix == ".parquet"
        )
        traces = _check_window_files(files)
        base._publish_directory(output, files)
        return "\n".join(
            [
                f"Wrote {len(traces)} private window traces, their QA summaries, "
                f"{CONTEXTS} and {AUDIT} in {output}",
                *_counts(
                    files[AUDIT],
                    ("input_rows", "outside_rows", "window_rows", "edge_truncated_spans"),
                ),
            ]
        )

    base._execute(work, warning=WINDOW_WARNING)


def example_command(
    output: Annotated[
        Path, typer.Option("--output", help="New folder for the synthetic siting inputs.")
    ],
) -> None:
    """Write the synthetic siting example inputs without running a simulation."""

    def work() -> str:
        base._check_new(output)
        from traffictwin.urban import siting_example

        files = siting_example.siting_files()
        _check_flat(files, (), "the example")
        base._publish_directory(output, files)
        return (
            f"Wrote synthetic siting inputs to {output}. All positions and counts are illustrative."
        )

    base._execute(work)


def freeze_command(
    settings: Annotated[
        Path, typer.Option("--settings", help="Urban study settings JSON (v1 or v2).")
    ],
    sites: Annotated[
        list[str],
        typer.Option(
            "--sites",
            help="Site plan as NAME=FILE (v1 sites table). Give 2 to 4, in order; "
            "the first is the reference.",
        ),
    ],
    output: Annotated[
        Path, typer.Option("--output", help="New folder for the frozen siting protocol.")
    ],
    trace: OptionalTraces = None,
    windows_dir: WindowsDir = None,
    classes: Annotated[
        Path | None, typer.Option("--classes", help="Optional task class table.")
    ] = None,
    zones: Annotated[
        Path | None, typer.Option("--zones", help="Optional zone polygons GeoJSON.")
    ] = None,
    groups: Annotated[
        Path | None,
        typer.Option("--groups", help="Optional zone groups CSV: zone_id,group_set,group."),
    ] = None,
    pairwise: Annotated[
        bool,
        typer.Option(
            "--pairwise",
            help="Compare each later plan with all earlier plans. By default only the first "
            "is the reference.",
        ),
    ] = False,
    min_spans: Annotated[
        int | None,
        typer.Option("--min-spans", help="Spans a cell needs to count as supported (default 5)."),
    ] = None,
    contexts: Annotated[
        Path | None,
        typer.Option(
            "--contexts",
            help="contexts.json from 'mobility window' to merge into the settings. "
            "Read from --windows-dir automatically.",
        ),
    ] = None,
) -> None:
    """Check settings, traces and site plans, then write a frozen siting protocol folder."""

    def work() -> str:
        base._check_new(output)
        settings_raw = base._read(settings, "--settings", base.MAX_SMALL_BYTES)
        plans = _parse_sites(sites)
        traces, found = _load_traces(trace, windows_dir, want_contexts=True)
        given = _optional(contexts, "--contexts")
        tables = [
            (name, base._read(path, f"--sites {name}", base.MAX_SMALL_BYTES))
            for name, path in plans
        ]
        classes_raw = _optional(classes, "--classes")
        zones_raw = _optional(zones, "--zones")
        groups_raw = _optional(groups, "--groups")
        if given is not None and found is not None and _differ(given, found):
            raise ValueError(f"--contexts differs from {CONTEXTS} in --windows-dir; give only one")
        chosen = given if given is not None else found
        from traffictwin.urban import siting

        if chosen is not None:
            settings_raw = siting.combine_settings(settings_raw, chosen)
            if not isinstance(settings_raw, bytes) or not settings_raw:
                raise ValueError("combining the settings and contexts returned nothing")
        protocol = siting.freeze_siting(
            settings_raw,
            traces,
            tables,
            classes=classes_raw,
            zones=zones_raw,
            groups=groups_raw,
            min_spans=min_spans,
            pairwise=pairwise,
        )
        if not isinstance(protocol, Mapping):
            raise ValueError("the siting protocol is not a JSON object")
        from traffictwin.urban import siting_package

        files = siting_package.freeze_files(dict(protocol))
        _check_flat(files, FREEZE_FILES, "the protocol files")
        if len(files["protocol.json"]) > base.MAX_SMALL_BYTES:
            raise ValueError(f"the protocol is larger than {base.MAX_SMALL_BYTES} bytes")
        base._publish_directory(output, files)
        return "\n".join(
            [
                f"Froze siting protocol in {output} "
                f"(protocol.json sha256 {base._sha256(files['protocol.json'])})",
                *base._labels(protocol, ("protocol_sha256", "evidence", "reference")),
                f"plans: {len(plans)}",
                *_support(protocol.get("support")),
            ]
        )

    base._execute(work)


def run_command(
    protocol: Annotated[
        Path, typer.Option("--protocol", help="protocol.json from 'siting freeze'.")
    ],
    output: Annotated[Path, typer.Option("--output", help="New report JSON file.")],
    trace: OptionalTraces = None,
    windows_dir: WindowsDir = None,
) -> None:
    """Run a frozen siting protocol on its traces and write the aggregate report."""

    def work() -> str:
        base._check_new_json(output)
        protocol_raw = base._read(protocol, "--protocol", base.MAX_SMALL_BYTES)
        traces, _ = _load_traces(trace, windows_dir, want_contexts=False)
        from traffictwin.urban import siting

        report = siting.run_siting(protocol_raw, traces)
        if not isinstance(report, Mapping):
            raise ValueError("the siting report is not a JSON object")
        siting.validate_siting_report(dict(report))
        text = base._json_text(report, "report", indent=False)
        if len(text) > base.MAX_REPORT_BYTES:
            raise ValueError(f"the report is larger than {base.MAX_REPORT_BYTES} bytes")
        base._publish_file(output, text)
        return "\n".join(
            [
                f"Wrote siting report {output} (file sha256 {base._sha256(text)})",
                *base._labels(report, ("report_sha256", "evidence")),
                *base._labels(base._mapping(report.get("protocol")), ("protocol_sha256",)),
            ]
        )

    base._execute(work)


def export_command(
    report: Annotated[Path, typer.Option("--report", help="Report JSON from 'siting run'.")],
    output: Annotated[Path, typer.Option("--output", help="New package .zip file.")],
) -> None:
    """Package a siting report as a verifiable .zip file of aggregate results."""

    def work() -> str:
        base._check_new(output)
        if output.suffix.lower() != ".zip":
            raise ValueError(f"--output {output} must end in .zip")
        from traffictwin.urban import api

        raw = base._read(report, "--report", base.MAX_REPORT_BYTES)
        data = api.read_json(raw, limit=base.MAX_REPORT_BYTES)
        from traffictwin.urban import siting_package

        package = siting_package.export_siting(data)
        if not isinstance(package, bytes) or not package:
            raise ValueError("the exporter returned no package")
        if len(package) > base.MAX_PACKAGE_BYTES:
            raise ValueError(f"the package is larger than {base.MAX_PACKAGE_BYTES} bytes")
        base._publish_file(output, package)
        return "\n".join(
            [
                f"Wrote siting package {output} (sha256 {base._sha256(package)})",
                *base._labels(data, ("report_sha256", "evidence")),
            ]
        )

    base._execute(work)


def verify_command(
    package: Annotated[Path, typer.Argument(help="Package .zip from 'siting export'.")],
) -> None:
    """Check a siting package against its recorded digests.

    Packages from 'study export' hold one study: check those with 'study verify'.
    """

    def work() -> str:
        raw = base._read(package, "package", base.MAX_PACKAGE_BYTES)
        from traffictwin.urban import siting_package

        result = siting_package.verify_siting(raw)
        if not isinstance(result, Mapping) or result.get("valid") is not True:
            raise ValueError(f"siting package {package} did not verify")
        keys = ("format", "report_sha256", "protocol_sha256", "evidence")
        return "\n".join(
            [
                f"Verified siting package {package} (sha256 {base._sha256(raw)})",
                *base._labels(result, keys),
                *_whole_numbers(result, ("plans", "runs")),
            ]
        )

    base._execute(work)


def siting_audit_command(
    package: Annotated[Path, typer.Argument(help="Package ZIP from 'siting export'.")],
    output: Annotated[Path, typer.Option("--output", help="New disclosure review JSON file.")],
    min_offers: Annotated[
        int,
        typer.Option("--min-offers", min=2, max=1000, help="Flag smaller positive counts."),
    ] = 5,
) -> None:
    """Verify a site comparison and screen small counts in each plan before sharing."""

    def work() -> str:
        base._check_new_json(output)
        raw = base._read(package, "package", base.MAX_PACKAGE_BYTES)
        from traffictwin.urban.disclosure import siting_disclosure
        from traffictwin.urban.siting_package import load_verified_siting

        review = siting_disclosure(load_verified_siting(raw), min_offers=min_offers)
        text = base._json_text(review, "disclosure review", indent=True)
        base._publish_file(output, text)
        return f"Wrote siting disclosure review {output} (sha256 {base._sha256(text)})"

    base._execute(work)


def audit_command(
    package: Annotated[Path, typer.Argument(help="Single-study package .zip from 'study export'.")],
    output: Annotated[Path, typer.Option("--output", help="New audit JSON file.")],
    min_offers: Annotated[
        int | None,
        typer.Option("--min-offers", help="Fewest offered tasks a shown cell needs."),
    ] = None,
) -> None:
    """Verify a study package, then write its audit and disclosure review.

    Accepts packages from 'study export' only, not siting packages.
    """

    def work() -> str:
        base._check_new_json(output)
        raw = base._read(package, "package", base.MAX_PACKAGE_BYTES)
        from traffictwin.urban import audit, disclosure
        from traffictwin.urban import package as study_package

        report = study_package.load_verified_report(raw)
        if min_offers is None:
            review = disclosure.disclosure_review(report)
        else:
            review = disclosure.disclosure_review(report, min_offers=min_offers)
        result = {"audit": audit.audit_report(report), "disclosure": review}
        text = base._json_text(result, "audit", indent=True)
        base._publish_file(output, text)
        return f"Wrote study audit {output} (sha256 {base._sha256(text)})"

    base._execute(work)


def _optional(path: Path | None, what: str) -> bytes | None:
    return None if path is None else base._read(path, what, base.MAX_SMALL_BYTES)


def _differ(first: bytes, second: bytes) -> bool:
    """Whether two JSON objects differ in content, ignoring layout."""

    from traffictwin.urban import api

    return api.read_json(first) != api.read_json(second)


def _parse_sites(values: Sequence[str]) -> list[tuple[str, Path]]:
    """``NAME=FILE`` pairs in order, with distinct names."""

    if not MIN_PLANS <= len(values) <= MAX_PLANS:
        raise ValueError(
            f"give {MIN_PLANS} to {MAX_PLANS} --sites NAME=FILE options, not {len(values)}"
        )
    plans: list[tuple[str, Path]] = []
    for number, value in enumerate(values, 1):
        name, equals, path = value.partition("=")
        if not equals or not name or not path:
            raise ValueError(f"--sites {number} must look like NAME=FILE")
        if any(name == seen for seen, _ in plans):
            raise ValueError(f"--sites {number} repeats a plan name; give each name once")
        plans.append((name, Path(path)))
    return plans


def _load_traces(
    traces: Sequence[Path] | None, folder: Path | None, *, want_contexts: bool
) -> tuple[list[bytes], bytes | None]:
    """Traces in order from ``--trace`` or ``--windows-dir``, plus the folder's contexts."""

    if traces and folder is not None:
        raise ValueError("give --trace files or --windows-dir, not both")
    if folder is None:
        if not traces:
            raise ValueError("give --trace files in order or --windows-dir")
        return base._read_traces(traces), None
    return _read_folder(folder, want_contexts=want_contexts)


def _read_folder(folder: Path, *, want_contexts: bool) -> tuple[list[bytes], bytes | None]:
    """Read ``trace-1..n`` (and ``contexts.json``) from a folder without following links."""

    what = f"--windows-dir {folder}"
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        raise ValueError(f"{what} does not exist") from None
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"{what} is a symbolic link; give the folder itself")
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{what} is not a folder")
    names = os.listdir(folder)
    if len(names) > MAX_FOLDER_ENTRIES:
        raise ValueError(f"{what} holds more than {MAX_FOLDER_ENTRIES} entries")
    ordered = _numbered(names, "trace", what)
    if len(ordered) > base.MAX_TRACES:
        raise ValueError(f"{what} holds more than {base.MAX_TRACES} traces")
    traces: list[bytes] = []
    seen: dict[str, str] = {}
    used = 0
    for name in ordered:
        raw = _read_entry(folder / name, f"{what}: {name}", base.MAX_TRACE_BYTES - used)
        used += len(raw)
        digest = base._sha256(raw)
        if digest in seen:
            raise ValueError(f"{what}: {name} repeats {seen[digest]}; give each trace once")
        seen[digest] = name
        traces.append(raw)
    contexts = None
    if want_contexts:
        if CONTEXTS not in names:
            raise ValueError(f"{what} has no {CONTEXTS}")
        contexts = _read_entry(folder / CONTEXTS, f"{what}: {CONTEXTS}", base.MAX_SMALL_BYTES)
    if AUDIT in names:
        raw_audit = _read_entry(folder / AUDIT, AUDIT, base.MAX_SMALL_BYTES)
        _check_window_order(raw_audit, list(seen), contexts)
    return traces, contexts


def _check_window_order(raw: bytes, hashes: list[str], contexts: bytes | None) -> None:
    """Catch an accidental reorder or mix of private files before freezing the pairing."""
    from traffictwin.urban.protocol import read_json
    from traffictwin.urban.windows import AUDIT_FORMAT

    audit = read_json(raw)
    rows = audit.get("windows")
    if (
        audit.get("format") != AUDIT_FORMAT
        or not isinstance(rows, list)
        or len(rows) != len(hashes)
        or not all(isinstance(row, dict) for row in rows)
    ):
        raise ValueError("Invalid window audit or number of traces. Cut the windows again.")
    for index, (row, file_hash) in enumerate(zip(rows, hashes, strict=True), 1):
        if row.get("index") != index or row.get("trace_file_sha256") != file_hash:
            raise ValueError(f"Trace {index} does not match its window audit. Check file order.")
    if contexts is not None:
        expected = {
            "time_zone": audit.get("time_zone"),
            "duration_s": audit.get("duration_s"),
            "contexts": [row.get("context") for row in rows],
        }
        if read_json(contexts) != expected:
            raise ValueError("The contexts do not match the window audit. Check file order.")


def _read_entry(path: Path, what: str, limit: int) -> bytes:
    """Read one regular file of at most ``limit`` bytes, refusing symbolic links."""

    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise ValueError(f"{what} does not exist") from None
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"{what} is a symbolic link; give the file itself")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{what} is not a regular file")
    if info.st_size > limit:
        raise ValueError(f"{what} would exceed {limit} bytes")
    flags = os.O_RDONLY
    for extra in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY"):
        flags |= getattr(os, extra, 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise ValueError(f"{what} could not be opened as a regular file") from None
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError(f"{what} is not a regular file")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{what} would exceed {limit} bytes")
    if not raw:
        raise ValueError(f"{what} is empty")
    return raw


def _numbered(names: Iterable[str], kind: str, where: str) -> list[str]:
    """Names ``kind-N.json`` ordered by ``N``, which must run 1, 2, ... without gaps."""

    found: dict[int, str] = {}
    for name in names:
        match = _NUMBERED.fullmatch(name)
        if match is None or match.group(1) != kind:
            continue
        number = int(match.group(2))
        if number in found:
            raise ValueError(f"{where} numbers two {kind} files {number}")
        found[number] = name
    if not found:
        raise ValueError(f"{where} holds no {kind}-01.json")
    if sorted(found) != list(range(1, len(found) + 1)):
        raise ValueError(f"{where} must number its {kind} files 1, 2, ... without gaps")
    return [found[number] for number in sorted(found)]


def _check_flat(files: object, required: Sequence[str], what: str) -> Mapping[str, bytes]:
    """``files`` maps plain file names to non-empty bytes and holds ``required``."""

    if not isinstance(files, Mapping) or not files:
        raise ValueError(f"{what} returned no files")
    for name, data in files.items():
        if not isinstance(name, str) or _FLAT.fullmatch(name) is None:
            raise ValueError(f"{what} returned an unsafe file name")
        if not isinstance(data, bytes) or not data:
            raise ValueError(f"{what} returned an empty file")
    missing = [name for name in required if name not in files]
    if missing:
        raise ValueError(f"{what}: missing {', '.join(missing)}")
    return files


def _check_window_files(files: object) -> list[str]:
    """Check the cutter's files and return the trace names in order."""

    what = "the window cutter"
    files = _check_flat(files, (CONTEXTS, AUDIT), what)
    for name in files:
        if name not in {CONTEXTS, AUDIT} and _NUMBERED.fullmatch(name) is None:
            raise ValueError(f"{what} returned an unexpected file")
    traces = _numbered(files, "trace", what)
    if len(_numbered(files, "qa", what)) != len(traces):
        raise ValueError(f"{what} returned a different number of traces and QA summaries")
    if len(traces) > base.MAX_TRACES:
        raise ValueError(f"{what} returned more than {base.MAX_TRACES} traces")
    if sum(len(files[name]) for name in traces) > base.MAX_TRACE_BYTES:
        raise ValueError(f"the window traces are larger than {base.MAX_TRACE_BYTES} bytes together")
    return traces


def _counts(raw: bytes, keys: Sequence[str]) -> list[str]:
    """``key: N`` lines for the whole-number counts an aggregate JSON file holds."""

    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    return _whole_numbers(base._mapping(data).get("counts", data), keys)


def _whole_numbers(data: object, keys: Sequence[str]) -> list[str]:
    found = base._mapping(data)
    return [
        f"{key}: {found[key]}"
        for key in keys
        if isinstance(found.get(key), int) and not isinstance(found.get(key), bool)
    ]


def _support(rows: object) -> list[str]:
    """How many support cells fall below the declared minimum number of spans."""

    if not isinstance(rows, list) or not rows:
        return []
    low = sum(1 for row in rows if base._mapping(row).get("low_support") is True)
    return [f"Across plans, support cells below min_spans: {low} of {len(rows)}"]
