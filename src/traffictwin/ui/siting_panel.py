"""Site plans view: compare 2 to 4 roadside site plans on the same local mobility windows.

The view orchestrates the urban siting modules and presents what they return. It cuts a
recording into declared local time windows, freezes the ordered site plans against those
windows, runs them on explicit request and offers a verified aggregate package. Every
statistic is read from a module result; the view only selects, renames and sums counts.

Privacy: uploaded files are processed by the local Studio server. Window traces hold
individual movements, so they are offered only as a private download and never shown.
Messages and tables show aggregate values. Results live in this browser session and are
bound to the exact inputs and choices that produced them. Changing an input, a choice or
the mode clears every dependent result, including hidden private window files.

The siting modules are imported lazily, only when an action needs them.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import re
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import ModuleType
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import streamlit as st

Row = dict[str, Any]
T = TypeVar("T")

PREFIX = "siting_"
RESULT = f"{PREFIX}saved_"
SEEN = f"{PREFIX}seen_results"
EXAMPLE = "Built-in synthetic example"
LOCAL = "My data"
MODES = (EXAMPLE, LOCAL)
CUT_RAW = "Cut windows from a recording"
USE_PROCESSED = "Use processed trace files"
TRACE_SOURCES = (CUT_RAW, USE_PROCESSED)
EXAMPLE_TIME_ZONE = "Europe/London"
DEFAULT_TIME_ZONE = "Europe/London"
TEMPLATE_KEYS = (
    "mobility.csv",
    "manifest.json",
    "windows.csv",
    "settings.json",
    "baseline.csv",
    "upgrade.csv",
    "extension.csv",
    "classes.csv",
    "zone_groups.csv",
)
EXAMPLE_PLANS = (
    ("baseline", "baseline.csv"),
    ("upgrade", "upgrade.csv"),
    ("extension", "extension.csv"),
)
DEFAULT_LABELS = ("baseline", "upgrade", "extension", "alternative")
PLAN_COUNTS = (2, 3, 4)
DEFAULT_MIN_SPANS = 5
MAX_MIN_SPANS = 1_000_000
MINIMUM_BLOCKS = 3  # Matches traffictwin.urban.inference.MINIMUM_BLOCKS.
UI_MAX_RUNS = 400
UI_MAX_TASKS = 200_000
SHOWN_ROWS = 200
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
TRACE_FILE = re.compile(r"trace-(\d{2,4})\.json")
QA_FILE = "qa-{index}.json"
QA_KEYS = (
    ("input_samples", "Input samples"),
    ("kept_samples", "Kept samples"),
    ("dropped_samples", "Dropped samples"),
    ("speed_flags", "Speed flags"),
    ("gaps", "Gaps"),
    ("output_samples", "Output samples"),
)
AUDIT_KEYS = (
    ("input_rows", "Input rows"),
    ("outside_rows", "Rows outside windows"),
    ("window_rows", "Rows in windows"),
    ("edge_truncated_spans", "Truncated spans"),
)
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
PRIVACY = (
    "Use a trusted local Studio server for sensitive data. The server receives uploaded "
    "files. Window traces contain individual movements: keep them private and never share "
    "the private download. Review site locations, study dates, labels and small counts "
    "before sharing aggregate results."
)
EXPORT_WARNING = (
    "The aggregate package still contains exact site coordinates, plan and zone labels, "
    "study dates, local time windows and counts that can be small or rare. Low support "
    "flags thin coverage; it is not an anonymity guarantee. Check these and your data-use "
    "terms before sharing."
)
CLI_NOTE = (
    f"Studies above {UI_MAX_RUNS} runs or {UI_MAX_TASKS:,} expected tasks run outside the "
    "browser. Download protocol.json, keep the private trace files in study order and run "
    "the frozen protocol from a local Python session. Check the resulting ZIP with Verify a "
    "package below."
)
_MARKDOWN = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~$:])")


# -- small helpers -----------------------------------------------------------------------


def _key(name: str) -> str:
    return f"{PREFIX}{name}"


def plain(text: object) -> str:
    """Escape Markdown so module or file text is shown literally, never as markup."""

    return _MARKDOWN.sub(r"\\\1", str(text)).replace("\n", " ").replace("\r", " ")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def token(*parts: object) -> str:
    """Identity of the inputs and choices that produced a result."""

    return sha256(json.dumps([str(part) for part in parts]).encode())


def json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def _module(name: str) -> ModuleType:
    """Import a TrafficTwin module only when an action needs it."""

    return importlib.import_module(f"traffictwin.{name}")


def fresh(name: str, identity: str, kind: type[T]) -> T | None:
    """Return the stored result ``name`` only if it was made from ``identity``."""

    seen = st.session_state.setdefault(SEEN, set())
    seen.add(name)
    saved = st.session_state.get(RESULT + name)
    if saved is None:
        return None
    if saved[0] != identity or not isinstance(saved[1], kind):
        del st.session_state[RESULT + name]
        st.info("Inputs changed, so the earlier result was cleared.", icon=":material/refresh:")
        return None
    value: T = saved[1]
    return value


def keep(name: str, identity: str, value: object) -> None:
    st.session_state[RESULT + name] = (identity, value)


def _sweep() -> None:
    """Delete every stored result that this page run did not ask for."""

    if RESULT + "report" not in st.session_state:
        st.session_state.pop(_key("disclosure"), None)
    seen = st.session_state.get(SEEN, set())
    for key in list(st.session_state.keys()):
        name = str(key)
        if name.startswith(RESULT) and name[len(RESULT) :] not in seen:
            del st.session_state[name]
    st.session_state[SEEN] = set()


def attempt(action: Callable[[], T]) -> T | None:
    """Run one module call and report a refusal as short plain text."""

    try:
        return action()
    except ModuleNotFoundError as error:
        if not str(error.name or "").startswith("traffictwin"):
            raise
        st.error(
            "This Studio build does not include the site plan engine.", icon=":material/block:"
        )
        return None
    except ValueError as error:
        from pydantic import ValidationError

        if isinstance(error, ValidationError):
            problem = error.errors(include_input=False, include_url=False)[0]
            message = str(problem["msg"])
        else:
            message = str(error)
        st.error(f"Refused: {plain(message[:400])}", icon=":material/block:")
        return None


def _download(label: str, data: bytes, file_name: str, name: str, mime: str) -> None:
    st.download_button(label, data, file_name=file_name, mime=mime, key=_key(name))


def _upload_named(
    label: str, types: Sequence[str], name: str, helptext: str
) -> tuple[str, bytes] | None:
    item = st.file_uploader(label, type=list(types), key=_key(name), help=helptext)
    return None if item is None else (item.name, item.getvalue())


def _upload(label: str, types: Sequence[str], name: str, helptext: str) -> bytes | None:
    item = _upload_named(label, types, name, helptext)
    return None if item is None else item[1]


def _digest(data: bytes | None) -> str:
    return "-" if data is None else sha256(data)


def _mime(name: str) -> str:
    return "application/json" if name.endswith(".json") else "text/csv"


# -- pure helpers ------------------------------------------------------------------------


def valid_time_zone(name: str) -> bool:
    """True for a known IANA time zone name or UTC."""

    if not name or len(name) > 100 or name != name.strip():
        return False
    try:
        ZoneInfo(name)
    except (ValueError, OSError, ZoneInfoNotFoundError):
        return False
    return True


def plan_problem(labels: Sequence[str]) -> str | None:
    """Plain reason why the ordered plan labels cannot be used, or None."""

    if not PLAN_COUNTS[0] <= len(labels) <= PLAN_COUNTS[-1]:
        return f"Use {PLAN_COUNTS[0]} to {PLAN_COUNTS[-1]} site plans."
    for index, label in enumerate(labels, 1):
        if not LABEL.fullmatch(label):
            return (
                f"Name plan {index} with 1 to 64 letters, digits, dots, hyphens or "
                "underscores, starting with a letter or digit."
            )
    if len({label.casefold() for label in labels}) != len(labels):
        return "Give every site plan a different name."
    return None


@dataclass(frozen=True)
class Windows:
    """Private window traces in study order and their aggregate review rows."""

    traces: tuple[bytes, ...]
    contexts: bytes
    time_zone: str
    duration_s: int | None
    audit: Row
    rows: tuple[Row, ...]
    private_zip: bytes


def _json_object(raw: bytes, what: str) -> Row:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError(f"The {what} is not a JSON object") from None
    if not isinstance(value, dict):
        raise ValueError(f"The {what} is not a JSON object")
    return value


def local_start(trace: bytes, time_zone: str) -> str:
    """Local start time of a private trace from its manifest, for review only."""

    try:
        start = _json_object(trace, "trace")["manifest"]["wall_clock_start_utc"]
        instant = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        if instant.tzinfo is None:
            return "—"
        return instant.astimezone(ZoneInfo(time_zone)).strftime("%Y-%m-%d %H:%M:%S")
    except (KeyError, TypeError, ValueError, OverflowError, OSError, ZoneInfoNotFoundError):
        return "—"


def flags(qa: Mapping[str, Any]) -> str:
    """Short quality flags of one window from aggregate QA counts."""

    found = []
    if int(qa.get("output_samples", 0) or 0) == 0:
        found.append("no positions")
    for name, text in (("dropped_samples", "dropped"), ("speed_flags", "speed"), ("gaps", "gaps")):
        count = int(qa.get(name, 0) or 0)
        if count:
            found.append(f"{text} {count}")
    return "; ".join(found) or "none"


def window_rows(
    contexts: Sequence[Mapping[str, Any]],
    qa: Sequence[Mapping[str, Any]],
    starts: Sequence[str],
) -> list[Row]:
    """Review table: context, local start and aggregate counts per window, in study order."""

    rows = []
    for index, (context, counts, start) in enumerate(zip(contexts, qa, starts, strict=True), 1):
        row: Row = {
            "Trace": index,
            "Local date": context.get("recorded_date", "—"),
            "Local start": start,
            "Day type": context.get("day_type", "—"),
            "Period": context.get("period", "—"),
            "Block": context.get("block_id", "—"),
        }
        row.update({label: counts.get(name) for name, label in QA_KEYS})
        row["Flags"] = flags(counts)
        rows.append(row)
    return rows


def private_zip(files: Mapping[str, bytes]) -> bytes:
    """Deterministic in-memory ZIP of private window files (sorted, fixed timestamps)."""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, files[name])
    return buffer.getvalue()


def read_windows(files: Mapping[str, bytes], time_zone: str) -> Windows:
    """Order cut window files by trace number and check that they describe each other."""

    numbered: dict[int, str] = {}
    for name in files:
        match = TRACE_FILE.fullmatch(name)
        if match:
            numbered[int(match.group(1))] = match.group(1)
    if not numbered or sorted(numbered) != list(range(1, len(numbered) + 1)):
        raise ValueError("The window output has no consecutively numbered traces")
    traces, qa = [], []
    for number in sorted(numbered):
        digits = numbered[number]
        qa_name = QA_FILE.format(index=digits)
        if qa_name not in files:
            raise ValueError("The window output lacks a quality report for a trace")
        traces.append(files[f"trace-{digits}.json"])
        qa.append(_json_object(files[qa_name], "quality report"))
    if "contexts.json" not in files or "window-audit.json" not in files:
        raise ValueError("The window output lacks contexts.json or window-audit.json")
    header = _json_object(files["contexts.json"], "contexts file")
    contexts = header.get("contexts")
    if not isinstance(contexts, list) or not all(isinstance(item, dict) for item in contexts):
        raise ValueError("The contexts file has no list of contexts")
    if len(contexts) != len(traces):
        raise ValueError("The number of contexts differs from the number of window traces")
    zone = str(header.get("time_zone") or time_zone)
    duration = header.get("duration_s")
    starts = [local_start(trace, zone) for trace in traces]
    audit = _json_object(files["window-audit.json"], "window audit")
    counts = audit.get("counts", audit)
    rows = window_rows(contexts, qa, starts)
    details = audit.get("windows")
    if isinstance(details, list):
        for row, detail in zip(rows, details, strict=True):
            row["Truncated spans"] = detail["edge_truncated_spans"]
    return Windows(
        traces=tuple(traces),
        contexts=files["contexts.json"],
        time_zone=zone,
        duration_s=duration if isinstance(duration, int) else None,
        audit={name: counts[name] for name, _ in AUDIT_KEYS if name in counts},
        rows=tuple(rows),
        private_zip=private_zip(files),
    )


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def plan_names(protocol: Mapping[str, Any]) -> list[str]:
    return [str(item.get("plan", "")) for item in protocol.get("plans", [])]


def plan_summary(protocol: Mapping[str, Any]) -> list[Row]:
    """Exposure, coverage and support per plan from the frozen support rows."""

    names = plan_names(protocol)
    totals: dict[str, list[float]] = {name: [0.0] * 7 for name in names}
    for row in protocol.get("support", []):
        entry = totals.get(str(row.get("plan", "")))
        if entry is None:
            continue
        span, covered = _number(row.get("span_s")), _number(row.get("covered_s"))
        entry[0] += 1
        entry[1] += span
        entry[2] += covered
        entry[3] += _number(row.get("spans"))
        entry[4] += _number(row.get("expected_tasks"))
        entry[5] += row.get("low_support") is True
        entry[6] += span > 0 and covered == 0
    rows = []
    for index, name in enumerate(names):
        cells, span, covered, spans, tasks, low, zero = totals[name]
        rows.append(
            {
                "Plan": name,
                "Role": "reference" if index == 0 else "candidate",
                "Zone-time cells": int(cells),
                "Exposure (span s)": span,
                "Covered (s)": covered,
                "Coverage": covered / span if span else None,
                "Span appearances": int(spans),
                "Expected tasks": tasks,
                "Low-support cells": int(low),
                "Zero-coverage cells": int(zero),
            }
        )
    return rows


def zero_coverage(protocol: Mapping[str, Any]) -> list[Row]:
    """Origin zones with exposure but no site coverage at all, per plan."""

    found: dict[tuple[str, str], list[float]] = {}
    for row in protocol.get("support", []):
        key = (str(row.get("plan", "")), str(row.get("zone_id", "")))
        entry = found.setdefault(key, [0.0, 0.0])
        entry[0] += _number(row.get("span_s"))
        entry[1] += _number(row.get("covered_s"))
    order = {name: index for index, name in enumerate(plan_names(protocol))}
    return [
        {"Plan": plan, "Zone": zone, "Exposure (span s)": span}
        for (plan, zone), (span, covered) in sorted(
            found.items(), key=lambda item: (order.get(item[0][0], len(order)), item[0][1])
        )
        if span > 0 and covered == 0
    ]


def study_shape(protocol: Mapping[str, Any]) -> Row:
    resolution = protocol.get("resolution", {})
    plans = protocol.get("plans", [])
    first = plans[0].get("protocol", {}) if plans else {}
    return {
        "plans": len(plans),
        "traces": len(first.get("traces", [])),
        "runs": int(protocol.get("run_count", 0)),
        "tasks": int(protocol.get("expected_tasks", 0)),
        "blocks": int(resolution.get("n_blocks", 0)),
        "min_spans": protocol.get("min_spans"),
    }


def within_budget(shape: Mapping[str, Any]) -> bool:
    return bool(shape["runs"] <= UI_MAX_RUNS and shape["tasks"] <= UI_MAX_TASKS)


def resolution_notes(resolution: Mapping[str, Any]) -> list[str]:
    """Plain warnings about what inference the frozen design can support."""

    notes = []
    blocks = int(resolution.get("n_blocks", 0))
    if blocks < MINIMUM_BLOCKS:
        notes.append(
            f"Only {blocks} independent block(s). Intervals and p-values need at least "
            f"{MINIMUM_BLOCKS}; expect point estimates only."
        )
    if resolution.get("complete_blocks") is not True:
        notes.append(
            "Not every block covers every stratum. Weighted rows give a point estimate only."
        )
    min_p = resolution.get("min_p")
    if min_p is None:
        notes.append("No p-value is available for the weighted comparison.")
    elif resolution.get("method") == "Monte Carlo sign flips":
        notes.append(f"The Monte Carlo p-value floor is {float(min_p):.4g} at this draw count.")
    else:
        notes.append(
            f"The smallest attainable p-value is {float(min_p):.4g}. A small sample cannot "
            "show a smaller one, however large the difference."
        )
    return notes


def cli_snippet(n_traces: int) -> str:
    count = max(1, int(n_traces))
    return (
        "from pathlib import Path\n"
        "from traffictwin.urban.siting import run_siting\n"
        "from traffictwin.urban.siting_package import export_siting\n\n"
        'protocol = Path("protocol.json").read_bytes()\n'
        f'traces = [Path(f"trace-{{i:02}}.json").read_bytes() for i in range(1, {count + 1})]\n'
        "report = run_siting(protocol, traces)\n"
        'Path("siting_package.zip").write_bytes(export_siting(report))\n'
    )


def _cell(value: object) -> object:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return json.dumps(value, sort_keys=True, default=str)[:200]


def flat_rows(rows: Iterable[Mapping[str, Any]]) -> list[Row]:
    """Rows with nested values shown as short JSON text."""

    return [{str(k): _cell(v) for k, v in row.items()} for row in rows]


# -- inputs ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Traces:
    """Window traces in study order, optional window contexts and their identity."""

    items: tuple[bytes, ...]
    contexts: bytes | None
    identity: str


def _example_files() -> dict[str, bytes] | None:
    files = attempt(lambda: _module("urban.siting_example").siting_files())
    if files is None:
        return None
    return {name: files[name] for name in TEMPLATE_KEYS}


def _templates() -> None:
    with st.expander("Templates (synthetic example files)"):
        st.caption(
            "Column and field templates for your own recording, windows, settings, site plans, "
            "task classes and zone groups. All values are synthetic."
        )
        files = _example_files()
        if files is None:
            return
        columns = st.columns(3)
        for index, (name, data) in enumerate(files.items()):
            with columns[index % 3]:
                _download(name, data, name, f"template_{name.split('.')[0]}", _mime(name))


def _review_windows(windows: Windows, identity: str) -> bool:
    st.markdown("**Window review (aggregate counts)**")
    columns = st.columns(len(AUDIT_KEYS) + 1)
    for column, (name, label) in zip(columns, AUDIT_KEYS, strict=False):
        column.metric(label, windows.audit.get(name, "—"))
    columns[-1].metric("Windows", len(windows.traces))
    st.caption(
        f"Local times in {plain(windows.time_zone)}"
        + (f", {windows.duration_s} s per window." if windows.duration_s else ".")
        + " Each window includes its start and excludes its end. The importer ignores "
        "rows outside every window. Truncated spans end or start at a window boundary "
        "without borrowing positions from across it."
    )
    st.dataframe(list(windows.rows), hide_index=True, key=_key("window_table"))
    if any(row["Flags"] != "none" for row in windows.rows):
        st.warning("Some windows have quality flags. Check them before freezing.")
    _download(
        "Download PRIVATE window traces (ZIP)",
        windows.private_zip,
        "siting_private_windows.zip",
        "windows_download",
        "application/zip",
    )
    st.caption(
        "The ZIP holds trace and quality files plus contexts.json. Traces contain movements: "
        "keep them in controlled storage."
    )
    return bool(
        st.checkbox(
            "I have reviewed these windows",
            key=_key(f"reviewed_{identity[:12]}"),
            help="Freezing is enabled after you confirm the window table.",
        )
    )


def _cut_windows(mode: str, examples: dict[str, bytes] | None) -> Traces | None:
    if examples is not None:
        st.caption(
            f"Uses the example mobility.csv, manifest.json and windows.csv in "
            f"{EXAMPLE_TIME_ZONE} local time."
        )
        raw: bytes | None = examples["mobility.csv"]
        manifest: bytes | None = examples["manifest.json"]
        windows_csv: bytes | None = examples["windows.csv"]
        parquet = False
        time_zone = EXAMPLE_TIME_ZONE
    else:
        left, right = st.columns(2)
        with left:
            table = _upload_named(
                "Recording (CSV or Parquet)",
                ("csv", "parquet"),
                "raw",
                "One row per vehicle position, columns as in the mobility.csv template.",
            )
            manifest = _upload(
                "Manifest (JSON)",
                ("json",),
                "manifest",
                "Source class, projected CRS, start instant, step and quality limits.",
            )
        with right:
            windows_csv = _upload(
                "Windows (CSV)",
                ("csv",),
                "windows",
                "window_id,start_local,duration_s,day_type,period,block_id. Local times "
                "without an offset; windows share one duration and do not overlap.",
            )
            time_zone = st.text_input(
                "Time zone (IANA)",
                DEFAULT_TIME_ZONE,
                key=_key("time_zone"),
                help="The zone of start_local, for example Europe/London or UTC.",
            )
        raw = None if table is None else table[1]
        parquet = table is not None and table[0].lower().endswith(".parquet")
        if not valid_time_zone(time_zone):
            st.warning("Enter a known IANA time zone such as Europe/London or UTC.")
    ready = (
        raw is not None
        and manifest is not None
        and windows_csv is not None
        and valid_time_zone(time_zone)
    )
    identity = token(
        mode, "windows", _digest(raw), _digest(manifest), _digest(windows_csv), time_zone, parquet
    )
    if st.button("Prepare windows", key=_key("prepare"), disabled=not ready, type="primary"):
        assert raw is not None and manifest is not None and windows_csv is not None

        def cut() -> Windows:
            files = _module("urban.windows").cut_windows(
                raw, manifest, windows_csv, time_zone=time_zone, parquet=parquet
            )
            return read_windows(files, time_zone)

        with st.spinner("Cutting the recording into windows"):
            result = attempt(cut)
        if result is not None:
            keep("windows", identity, result)
    windows = fresh("windows", identity, Windows)
    if windows is None:
        return None
    if not _review_windows(windows, identity):
        st.caption("Confirm the review to continue.")
        return None
    return Traces(
        windows.traces,
        windows.contexts,
        token(identity, "reviewed", *(sha256(item) for item in windows.traces)),
    )


def _processed(mode: str) -> Traces | None:
    files = st.file_uploader(
        "Processed trace files (JSON)",
        type=["json"],
        accept_multiple_files=True,
        key=_key("processed"),
        help="Private trace-NN.json files from Prepare windows or the command line.",
    )
    contexts = _upload(
        "Window contexts (contexts.json, optional)",
        ("json",),
        "contexts",
        "Merged into the settings; any disagreement is refused.",
    )
    if not files:
        return None
    named = sorted((item.name, item.getvalue()) for item in files)
    labelled = [(f"{index}. {name}", data) for index, (name, data) in enumerate(named, 1)]
    labels = [label for label, _ in labelled]
    order = st.multiselect(
        "Study order (trace 1 first)",
        labels,
        default=labels,
        key=_key(f"order_{token(*labels)[:10]}"),
        help="Trace k matches the k-th context. Remove and re-add files to move them.",
    )
    if not order:
        st.warning("Choose at least one trace for the study order.")
        return None
    data = dict(labelled)
    st.dataframe(
        [
            {"Trace": index, "Upload": label, "SHA-256 prefix": sha256(data[label])[:12]}
            for index, label in enumerate(order, 1)
        ],
        hide_index=True,
        key=_key("order_table"),
    )
    items = tuple(data[label] for label in order)
    return Traces(items, contexts, token(mode, "processed", _digest(contexts), *map(sha256, items)))


def _traces(mode: str, examples: dict[str, bytes] | None) -> Traces | None:
    st.subheader("1. Time windows")
    if examples is not None:
        return _cut_windows(mode, examples)
    source = st.radio("Trace source", TRACE_SOURCES, key=_key("trace_source"), horizontal=True)
    if source == CUT_RAW:
        return _cut_windows(f"{mode}/{source}", None)
    return _processed(f"{mode}/{source}")


# -- design ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Design:
    settings: bytes | None
    plans: tuple[tuple[str, bytes | None], ...]
    classes: bytes | None
    zones: bytes | None
    groups: bytes | None
    min_spans: int | None
    problem: str | None
    pairwise: bool = False


def _example_design(examples: dict[str, bytes]) -> Design:
    st.caption(
        "Uses the example settings.json, three site plans, classes.csv and zone_groups.csv. "
        "The first plan is the reference."
    )
    plans = tuple((label, examples[name]) for label, name in EXAMPLE_PLANS)
    st.dataframe(
        [
            {"Order": index, "Plan": label, "Role": "reference" if index == 1 else "candidate"}
            for index, (label, _) in enumerate(plans, 1)
        ],
        hide_index=True,
        key=_key("example_plans"),
    )
    return Design(
        examples["settings.json"],
        plans,
        examples["classes.csv"],
        None,
        examples["zone_groups.csv"],
        None,
        None,
    )


def _local_design() -> Design:
    settings = _upload(
        "Settings (JSON, v1 or v2)",
        ("json",),
        "settings",
        "Weights, horizon, bins, rules and seeds. Window contexts are merged in.",
    )
    count = int(
        st.radio(
            "Number of site plans",
            PLAN_COUNTS,
            key=_key("plan_count"),
            horizontal=True,
            help="Plan 1 is the reference. Each other plan is compared with it.",
        )
        or PLAN_COUNTS[0]
    )
    plans = []
    for index in range(count):
        left, right = st.columns([1, 2])
        with left:
            label = st.text_input(
                f"Plan {index + 1} name" + (" (reference)" if index == 0 else ""),
                DEFAULT_LABELS[index],
                key=_key(f"plan_label_{index}"),
                max_chars=64,
            ).strip()
        with right:
            sites = _upload(
                f"Plan {index + 1} sites (CSV)",
                ("csv",),
                f"plan_file_{index}",
                "Roadside sites in metres, columns as in the baseline.csv template.",
            )
        plans.append((label, sites))
    problem = plan_problem([label for label, _ in plans])
    if problem:
        st.warning(problem)
    with st.expander("Optional tables"):
        classes = _upload("Task classes (CSV)", ("csv",), "classes", "Defaults apply if omitted.")
        zones = _upload(
            "Zones (GeoJSON)",
            ("geojson", "json"),
            "zones",
            "Polygons with zone_id. Use either zones here or a grid in the settings.",
        )
        groups = _upload(
            "Zone groups (CSV)",
            ("csv",),
            "groups",
            "zone_id,group_set,group. Each named zone once per declared set.",
        )
    return Design(settings, tuple(plans), classes, zones, groups, None, problem)


def _min_spans() -> int | None:
    override = st.toggle(
        "Set the minimum spans here",
        key=_key("min_spans_override"),
        help="Off: use min_spans from v2 settings, or 5 when absent.",
    )
    if not override:
        st.caption(
            f"Using min_spans from the settings, or {DEFAULT_MIN_SPANS} when absent. "
            "Zone-time cells with fewer spans are flagged as low support."
        )
        return None
    return int(
        st.number_input(
            "Minimum spans per zone and time bin",
            1,
            MAX_MIN_SPANS,
            DEFAULT_MIN_SPANS,
            1,
            key=_key("min_spans"),
            help="Cells with fewer separate vehicle spans are flagged as low support.",
        )
    )


def _design(examples: dict[str, bytes] | None) -> Design:
    st.subheader("2. Site plans and settings")
    design = _example_design(examples) if examples is not None else _local_design()
    return Design(
        design.settings,
        design.plans,
        design.classes,
        design.zones,
        design.groups,
        _min_spans(),
        design.problem,
        len(design.plans) > 2
        and st.toggle(
            "Compare every pair of plans",
            key=_key("pairwise"),
            help="Each later plan is compared with every earlier one. This adds tests to "
            "each Holm family. No extra simulations are needed.",
        ),
    )


# -- freeze and run ----------------------------------------------------------------------


@dataclass(frozen=True)
class Frozen:
    protocol: Row
    files: dict[str, bytes]


def _missing(traces: Traces | None, design: Design) -> list[str]:
    missing = []
    if traces is None:
        missing.append("reviewed windows or processed traces")
    if design.settings is None:
        missing.append("settings")
    missing += [
        f"plan {index} sites" for index, (_, data) in enumerate(design.plans, 1) if data is None
    ]
    if design.problem:
        missing.append("valid plan names")
    return missing


def _freeze_action(traces: Traces, design: Design) -> Frozen:
    siting = _module("urban.siting")
    settings = design.settings
    assert settings is not None
    if traces.contexts is not None:
        settings = siting.combine_settings(settings, traces.contexts)
    sites = [(label, data) for label, data in design.plans if data is not None]
    protocol = siting.freeze_siting(
        settings,
        list(traces.items),
        sites,
        classes=design.classes,
        zones=design.zones,
        groups=design.groups,
        min_spans=design.min_spans,
        pairwise=design.pairwise,
    )
    files = _module("urban.siting_package").freeze_files(protocol)
    return Frozen(dict(protocol), {str(name): bytes(data) for name, data in files.items()})


def _show_support(protocol: Row) -> None:
    summary = plan_summary(protocol)
    st.markdown("**Exposure and coverage per plan**")
    st.caption(
        "Each row covers the recording windows once. The study total also counts "
        "repetitions across plans, rules, conditions and seeds. A span appears in every "
        "zone and time bin it visits. Coverage is the share of vehicle time in range."
    )
    st.dataframe(
        summary,
        hide_index=True,
        column_config={
            "Coverage": st.column_config.NumberColumn(format="percent"),
            "Expected tasks": st.column_config.NumberColumn(format="%.2f"),
        },
        key=_key("plan_summary"),
    )
    zero = zero_coverage(protocol)
    if zero:
        st.warning(
            f"{len(zero)} plan-zone pair(s) have exposure but no site coverage. Tasks from "
            "these origins cannot reach a site under that plan."
        )
        st.dataframe(zero[:SHOWN_ROWS], hide_index=True, key=_key("zero_coverage"))
    low = summary[0]["Low-support cells"] if summary else 0
    if low:
        st.warning(
            f"{low} zone-time cell(s) per plan have fewer than the minimum spans. Treat their "
            "estimates as fragile."
        )
    st.caption("Low support describes thin coverage. It does not make results anonymous.")


def _show_resolution(protocol: Row) -> None:
    resolution = protocol.get("resolution", {})
    st.markdown("**Statistical resolution before simulation**")
    left, middle, right = st.columns(3)
    left.metric("Independent blocks", resolution.get("n_blocks", "—"))
    middle.metric("Complete blocks", "yes" if resolution.get("complete_blocks") else "no")
    min_p = resolution.get("min_p")
    right.metric("Smallest p-value", "none" if min_p is None else f"{float(min_p):.4g}")
    st.caption(f"Method: {plain(resolution.get('method', ''))}")
    for note in resolution_notes(resolution):
        st.warning(note)
    if resolution.get("note"):
        st.caption(plain(resolution["note"]))
    families = resolution.get("families", [])
    if families:
        st.dataframe(flat_rows(families), hide_index=True, key=_key("families"))


def _show_protocol(frozen: Frozen) -> Row:
    protocol = frozen.protocol
    shape = study_shape(protocol)
    st.markdown(f"Protocol digest `{plain(protocol.get('protocol_sha256', ''))}`")
    st.caption(
        f"Evidence {plain(protocol.get('evidence', ''))}, mobility source "
        f"{plain(protocol.get('mobility_source_class', ''))}, reference plan "
        f"{plain(protocol.get('reference', ''))}."
    )
    columns = st.columns(5)
    for column, (label, name) in zip(
        columns,
        (
            ("Plans", "plans"),
            ("Traces", "traces"),
            ("Runs", "runs"),
            ("Expected tasks", "tasks"),
            ("Minimum spans", "min_spans"),
        ),
        strict=True,
    ):
        value = shape[name]
        column.metric(label, "—" if value is None else value)
    if protocol.get("pairwise"):
        names = plan_names(protocol)
        contrasts = [f"{plan} minus {ref}" for i, plan in enumerate(names) for ref in names[:i]]
        st.caption("Frozen comparisons · " + plain(" · ".join(contrasts)))
    _show_support(protocol)
    _show_resolution(protocol)
    st.markdown("**Frozen files**")
    columns = st.columns(max(1, len(frozen.files)))
    for column, name in zip(columns, sorted(frozen.files), strict=False):
        with column:
            _download(
                f"Download {name}",
                frozen.files[name],
                name,
                f"freeze_{name.split('.')[0]}",
                _mime(name),
            )
    return shape


def _freeze(mode: str, traces: Traces | None, design: Design) -> tuple[Frozen, str] | None:
    st.subheader("3. Freeze site plans")
    identity = token(
        mode,
        traces.identity if traces else "",
        _digest(design.settings),
        *(f"{label}:{_digest(data)}" for label, data in design.plans),
        _digest(design.classes),
        _digest(design.zones),
        _digest(design.groups),
        design.min_spans,
        design.pairwise,
    )
    missing = _missing(traces, design)
    if missing:
        st.caption("Needs " + plain(", ".join(missing)) + ".")
    if st.button("Freeze site plans", key=_key("freeze"), disabled=bool(missing)):
        assert traces is not None
        with st.spinner("Checking and freezing the site plans"):
            result = attempt(lambda: _freeze_action(traces, design))
        if result is not None:
            keep("frozen", identity, result)
    frozen = fresh("frozen", identity, Frozen)
    if frozen is None:
        return None
    _show_protocol(frozen)
    return frozen, identity


def _run_action(protocol: Row, traces: Traces) -> Row:
    siting = _module("urban.siting")
    report = siting.run_siting(json_bytes(protocol), list(traces.items))
    siting.validate_siting_report(report)
    return dict(report)


def _run(frozen: tuple[Frozen, str] | None, traces: Traces | None) -> tuple[Row, str] | None:
    st.subheader("4. Run site plans")
    identity = frozen[1] if frozen else ""
    shape = study_shape(frozen[0].protocol) if frozen else None
    allowed = shape is not None and within_budget(shape)
    if shape is not None and not allowed:
        st.warning(
            f"This study exceeds the page limit of {UI_MAX_RUNS} runs or {UI_MAX_TASKS:,} "
            "expected tasks. Use the local Python route below."
        )
        st.caption(CLI_NOTE)
        st.code(cli_snippet(shape["traces"]), language="python")
    elif shape is None:
        st.caption("Freeze the site plans to enable the run.")
    if st.button(
        "Run site plans", key=_key("run"), disabled=not allowed or traces is None, type="primary"
    ):
        assert frozen is not None and traces is not None
        with st.spinner("Running the frozen site plans"):
            result = attempt(lambda: _run_action(frozen[0].protocol, traces))
        if result is not None:
            keep("report", identity, result)
    report = fresh("report", identity, dict)
    return None if report is None else (report, identity)


# -- results and package -----------------------------------------------------------------


def _headline(report: Row) -> None:
    left, middle, right = st.columns(3)
    left.metric("Evidence", str(report.get("evidence", "")))
    middle.metric("Mobility source class", str(report.get("mobility_source_class", "")))
    right.metric("Reference plan", str(report.get("protocol", {}).get("reference", "")))


def _export(report: Row, identity: str) -> None:
    from traffictwin.ui.urban_sharing import sharing_review

    st.markdown("**Aggregate package**")
    sharing_review(report, siting=True)
    st.warning(EXPORT_WARNING, icon=":material/privacy_tip:")
    package_identity = token(identity, report.get("report_sha256", ""))
    if st.button("Prepare package", key=_key("package")):
        package = attempt(lambda: bytes(_module("urban.siting_package").export_siting(report)))
        if package is not None:
            keep("package", package_identity, package)
    package = fresh("package", package_identity, bytes)
    if package is not None:
        _download(
            "Download siting package (ZIP)",
            package,
            "siting_package.zip",
            "package_download",
            "application/zip",
        )


def _results(report: Row, identity: str) -> None:
    st.subheader("5. Results")
    _headline(report)
    try:
        renderer = _module("ui.siting_results").render_siting_results
    except ModuleNotFoundError as error:
        if not str(error.name or "").startswith("traffictwin"):
            raise
        st.info("Result charts are not available in this Studio build.")
    else:
        renderer(report)
    _export(report, identity)


def _verify() -> None:
    with st.expander("Verify a package"):
        raw = _upload("Package (ZIP)", ("zip",), "verify_file", "A ZIP from Prepare package.")
        identity = token("verify", _digest(raw))
        if st.button("Verify package", key=_key("verify"), disabled=raw is None):
            assert raw is not None
            result = attempt(lambda: dict(_module("urban.siting_package").verify_siting(raw)))
            if result is not None:
                keep("verified", identity, result)
        result = fresh("verified", identity, dict)
        if result is None:
            return
        if result.get("valid") is not True:
            st.error("The package could not be verified.")
            return
        st.success("Package verified.", icon=":material/verified:")
        st.text(
            "\n".join(
                f"{label} {result.get(name, '')}"
                for label, name in (
                    ("Format", "format"),
                    ("Evidence", "evidence"),
                    ("Plans", "plans"),
                    ("Runs", "runs"),
                    ("Report digest", "report_sha256"),
                    ("Protocol digest", "protocol_sha256"),
                )
            )
        )


# -- page --------------------------------------------------------------------------------


def render_siting_panel() -> None:
    """Render the site plan study: windows, plans, freeze, run, results and package."""

    st.session_state[SEEN] = set()
    st.caption(
        "Compare 2 to 4 roadside site plans on the same local mobility windows. Outcomes are "
        "simulated and exploratory; the input fleet need not represent general traffic."
    )
    st.info(PRIVACY, icon=":material/lock:")
    mode = str(st.radio("Input", MODES, key=_key("mode"), horizontal=True))
    examples = _example_files() if mode == EXAMPLE else None
    if mode == LOCAL:
        _templates()
    if mode == EXAMPLE and examples is None:
        _sweep()
        return
    traces = _traces(mode, examples)
    st.divider()
    design = _design(examples)
    st.divider()
    frozen = _freeze(mode, traces, design)
    st.divider()
    report = _run(frozen, traces)
    if report is not None:
        st.divider()
        _results(*report)
    st.divider()
    _verify()
    with st.expander("Larger studies outside the browser"):
        st.caption(CLI_NOTE)
        st.caption(
            "Unzip the private windows into a folder named private. Save the frozen "
            "protocol alongside that folder, then run these commands locally."
        )
        st.code(
            "traffictwin siting run --protocol protocol.json --windows-dir private "
            "--output report.json\n"
            "traffictwin siting export --report report.json --output siting_package.zip\n"
            "traffictwin siting verify siting_package.zip",
            language="bash",
        )
        st.caption("For Python, place numbered traces and protocol.json in the same folder.")
        count = len(traces.items) if traces else 1
        st.code(cli_snippet(count), language="python")
    _sweep()
