"""Local data view of Benchmarks > Trace study: an urban placement study on local mobility.

The view orchestrates :mod:`traffictwin.urban.api` and presents what it returns. It imports
a local trajectory table, optionally compares a trace with detector counts, freezes a study
protocol (or checks processed traces, uploaded in any order, against a saved one), runs
it on explicit request and offers a portable package. Every statistic on
screen is read from an API result; the view only selects, renames and sums report counts.

Privacy: uploaded files are processed by the local Studio server. Processed traces are
offered for download as private files and never shown. Messages and tables show aggregate
values only. Results live in this browser session and are bound to the exact inputs that
produced them, so editing, reordering or switching inputs clears them.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import streamlit as st

from traffictwin.urban import api, replay

Row = dict[str, Any]
T = TypeVar("T")

PREFIX = "urban_"
EXAMPLE = "Built-in synthetic example"
LOCAL = "My local files"
MODES = (EXAMPLE, LOCAL)
IMPORT_RAW = "Import a CSV or Parquet table"
USE_PROCESSED = "Use processed trace.json files"
TRACE_SOURCES = (IMPORT_RAW, USE_PROCESSED)
USE_SAVED = "Use a saved protocol"
QA_KEYS = (
    "input_samples",
    "kept_samples",
    "dropped_samples",
    "speed_flags",
    "gaps",
    "output_samples",
)
QA_LABELS = {
    "input_samples": "Input samples",
    "kept_samples": "Kept samples",
    "dropped_samples": "Dropped samples",
    "speed_flags": "Speed flags",
    "gaps": "Gaps",
    "output_samples": "Output samples",
}
EXAMPLE_KEYS = (
    "mobility.csv",
    "manifest.json",
    "settings.json",
    "sites.csv",
    "classes.csv",
    "observations.csv",
)
MINIMUM_BLOCKS = 3  # Matches traffictwin.urban.inference.MINIMUM_BLOCKS.
UI_MAX_RUNS = 400
UI_MAX_TASKS = 200_000
REPORT_LIMIT = 160_000_000
DEFAULT_DURATION_S = 20
DEFAULT_GATE_WIDTH_M = 10.0
DETECTOR_COLUMNS = {
    "detector_id": "Detector",
    "split": "Split",
    "gate": "Gate",
    "expected_bins": "Bins in window",
    "coverage_good_fraction": "Good-bin fraction",
    "compared_bins": "Compared bins",
    "observed_count_veh": "Observed count (veh)",
    "simulated_count_est_veh": "Simulated estimate (veh)",
    "mean_count_error_veh": "Mean count error (veh)",
    "mean_abs_count_error_veh": "Mean absolute count error (veh)",
    "mean_geh": "Mean GEH",
    "mean_speed_error_mps": "Mean speed error (m/s)",
}
EFFECT_LABELS = {
    "zone_id": "Zone",
    "stratum": "Stratum",
    "policy": "Rule",
    "mean": "Difference in on-time fraction",
    "n_units": "Independent blocks",
    "status": "Status",
    "lower": "95% lower",
    "upper": "95% upper",
    "p_value": "p-value",
    "holm_p_value": "Holm p-value",
}
CLI_NOTE = (
    "Studies above the page budget run outside the browser. Download the frozen protocol, "
    "keep the processed traces in the same order and run the urban study with the "
    "TrafficTwin command line. Use traffictwin study run, then traffictwin study export. "
    "The resulting ZIP can be checked below with Verify a package."
)
COMMAND_NOTE = (
    "Copy this command for a manual run. Replace each placeholder path with the private "
    "trace.json of that study trace (see Trace hash in the crosswalk above)."
)
_MARKDOWN = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~$:])")


# -- small helpers -----------------------------------------------------------------------


def _key(name: str) -> str:
    return f"{PREFIX}{name}"


def _result(name: str) -> str:
    """Session key of a stored result, apart from widget keys."""

    return f"{PREFIX}result_{name}"


def plain(text: object) -> str:
    """Escape Markdown so API or file text is shown literally, never as markup."""

    return _MARKDOWN.sub(r"\\\1", str(text)).replace("\n", " ")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def token(*parts: object) -> str:
    """Identity of the inputs that produced a result."""

    return sha256(json.dumps([str(part) for part in parts]).encode())


def json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def fresh(name: str, identity: str, kind: type[T]) -> T | None:
    """Return the stored result for ``name`` only if it was made from ``identity``."""

    saved = st.session_state.get(_result(name))
    if saved is None:
        return None
    if saved[0] != identity or not isinstance(saved[1], kind):
        del st.session_state[_result(name)]
        st.info("Inputs changed, so the earlier result was cleared.", icon=":material/refresh:")
        return None
    return saved[1]


def keep(name: str, identity: str, value: object) -> None:
    st.session_state[_result(name)] = (identity, value)


def attempt(action: Callable[[], T]) -> T | None:
    """Run one API call and report refused data as plain text."""

    try:
        return action()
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


def _short(digest: str) -> str:
    return digest[:12]


# -- pure table helpers ------------------------------------------------------------------


def qa_row(qa: Row, trace: int | None = None) -> Row:
    """Aggregate QA counts only, with readable labels."""

    row: Row = {} if trace is None else {"Trace": trace}
    row.update({QA_LABELS[name]: qa.get(name) for name in QA_KEYS})
    return row


def detector_rows(fit: Row) -> list[Row]:
    return [
        {label: item.get(name) for name, label in DETECTOR_COLUMNS.items()}
        for item in fit.get("detectors", [])
    ]


def study_shape(protocol: Row) -> Row:
    """Counts a scientist needs before running: runs, tasks, traces, sites, blocks."""

    settings = protocol.get("design", {}).get("settings", {})
    contexts = settings.get("contexts", [])
    blocks = sorted({str(item["block_id"]) for item in contexts})
    strata: dict[str, set[str]] = {}
    for item in contexts:
        strata.setdefault(f"{item['day_type']}/{item['period']}", set()).add(str(item["block_id"]))
    complete = all(members == set(blocks) for members in strata.values())
    return {
        "runs": int(protocol.get("run_count", 0)),
        "tasks": int(protocol.get("expected_tasks", 0)),
        "traces": len(protocol.get("traces", [])),
        "sites": len(protocol.get("sites_geojson", {}).get("features", [])),
        "blocks": len(blocks),
        "strata": len(strata),
        "complete_blocks": complete,
    }


def within_budget(shape: Row) -> bool:
    return bool(shape["runs"] <= UI_MAX_RUNS and shape["tasks"] <= UI_MAX_TASKS)


def conditions(report: Row) -> list[tuple[int, str, bool]]:
    found = {(row["age_ms"], row["variant"], row["outage"]) for row in report.get("effects", [])}
    return sorted(found)


def condition_label(condition: tuple[int, str, bool]) -> str:
    age, variant, outage = condition
    return f"load age {age} ms, {variant} uplinks, {'with' if outage else 'no'} outage"


def effect_rows(report: Row, scope: str, condition: tuple[int, str, bool]) -> list[Row]:
    """Effect rows of one scope and condition; '' stratum is the weighted estimate."""

    age, variant, outage = condition
    rows = []
    for row in report.get("effects", []):
        if row["scope"] != scope or (row["age_ms"], row["variant"], row["outage"]) != condition:
            continue
        shown = {label: row[name] for name, label in EFFECT_LABELS.items()}
        shown["Stratum"] = row["stratum"] or "weighted"
        if scope != "zone":
            del shown["Zone"]
        rows.append(shown)
    return rows


def _match(row: Row, condition: tuple[int, str, bool]) -> bool:
    return (row["age_ms"], row["variant"], row["outage"]) == condition


def pooled(cells: Iterable[Row], by: str, condition: tuple[int, str, bool]) -> list[Row]:
    """Descriptive pooled counts across runs per ``by`` value and rule. No inference."""

    sums: dict[tuple[str, str], list[int]] = {}
    for row in cells:
        if not _match(row, condition):
            continue
        entry = sums.setdefault((str(row[by]), str(row["policy"])), [0, 0, 0])
        entry[0] += int(row["offered"])
        entry[1] += int(row["on_time"])
        entry[2] += int(row["offered"]) == 0
    return [
        {
            by: name,
            "policy": policy,
            "offered": offered,
            "on_time": on_time,
            "on_time_fraction": on_time / offered if offered else None,
            "empty_cells": empty,
        }
        for (name, policy), (offered, on_time, empty) in sorted(sums.items())
    ]


def status_counts(report: Row) -> list[Row]:
    counts: dict[str, int] = {}
    for row in report.get("effects", []):
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    meanings = report.get("method", {}).get("statuses", {})
    return [
        {"Status": name, "Rows": count, "Meaning": meanings.get(name, "")}
        for name, count in sorted(counts.items())
    ]


# -- inputs ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Traces:
    """Processed traces in study order and the identity of that ordered set."""

    items: tuple[bytes, ...]
    identity: str
    saved: bool = False


def _examples() -> dict[str, bytes]:
    files = api.example_files()
    return {name: files[name] for name in EXAMPLE_KEYS}


def _templates() -> None:
    with st.expander("Templates (synthetic example files)"):
        st.caption(
            "This synthetic example has one 20-second trace in two bins. Use the files "
            "as column and field templates for your own data."
        )
        columns = st.columns(3)
        for index, (name, data) in enumerate(_examples().items()):
            mime = "application/json" if name.endswith(".json") else "text/csv"
            with columns[index % 3]:
                _download(name, data, name, f"template_{name.split('.')[0]}", mime)


def _privacy() -> None:
    st.info(
        "Use a trusted local Studio server for sensitive data. The server receives uploaded "
        "files. Keep trace.json private because it contains trajectories. Review site locations, "
        "study dates, fleet labels and small groups before sharing aggregate results.",
        icon=":material/lock:",
    )


def _show_qa(qa: Row) -> None:
    columns = st.columns(len(QA_KEYS))
    for column, name in zip(columns, QA_KEYS, strict=True):
        column.metric(QA_LABELS[name], qa.get(name, "—"))


def _import_trace(mode: str, examples: dict[str, bytes] | None) -> Traces | None:
    if examples is not None:
        st.caption("Uses the example mobility.csv and manifest.json.")
        raw: bytes | None = examples["mobility.csv"]
        manifest: bytes | None = examples["manifest.json"]
        parquet = False
        label = "Process example trace"
    else:
        table = _upload_named(
            "Trajectory table (CSV or Parquet)",
            ("csv", "parquet"),
            "raw",
            "One row per vehicle position, columns as in the mobility.csv template.",
        )
        raw = None if table is None else table[1]
        parquet = table is not None and table[0].lower().endswith(".parquet")
        manifest = _upload(
            "Matching manifest (JSON)",
            ("json",),
            "manifest",
            "Declares source class, projected CRS, start instant, step and QA limits.",
        )
        label = "Import trace"
    ready = raw is not None and manifest is not None
    identity = token(mode, "import", sha256(raw or b""), sha256(manifest or b""), parquet)
    if st.button(label, key=_key("import"), disabled=not ready, type="primary"):
        assert raw is not None and manifest is not None
        result = attempt(lambda: api.import_local(raw, manifest, parquet=parquet))
        if result is not None:
            keep("imported", identity, result)
    imported = fresh("imported", identity, tuple)
    if imported is None:
        return None
    trace, qa = imported
    st.markdown("**Import quality (aggregate counts)**")
    _show_qa(qa)
    left, right = st.columns(2)
    with left:
        _download(
            "Download PRIVATE trace.json", trace, "trace.json", "trace_download", "application/json"
        )
    with right:
        _download(
            "Download QA (shareable)",
            json_bytes(qa),
            "trace_qa.json",
            "qa_download",
            "application/json",
        )
    return Traces((trace,), token(mode, "traces", sha256(trace)))


def _processed_traces(mode: str, saved: bool) -> Traces | None:
    files = st.file_uploader(
        "Processed trace.json files",
        type=["json"],
        accept_multiple_files=True,
        key=_key("processed"),
        help="Files written by Import trace. Each file is one trace.",
    )
    if not files:
        return None
    if saved:
        uploads = tuple(item.getvalue() for item in files)
        st.caption(
            "Upload the traces in any order. The saved protocol fixes the study order; "
            "file names are not used."
        )
        st.dataframe(
            [
                {"Upload": index, "File SHA-256 prefix": _short(sha256(item))}
                for index, item in enumerate(uploads, 1)
            ],
            hide_index=True,
            key=_key("upload_table"),
        )
        return Traces(uploads, token(mode, "uploads", *map(sha256, uploads)), saved=True)
    named = [(f"{index}. {item.name}", item.getvalue()) for index, item in enumerate(files, 1)]
    labels = [label for label, _ in named]
    order = st.multiselect(
        "Study order (trace 1 first)",
        labels,
        default=labels,
        key=_key(f"order_{token(*labels)[:10]}"),
        help="Trace k is matched to the k-th context in the settings file. Remove and re-add "
        "files to change their position.",
    )
    if not order:
        st.warning("Choose at least one trace for the study order.")
        return None
    data = dict(named)
    st.dataframe(
        [
            {"Trace": index, "Upload": label, "SHA-256 prefix": _short(sha256(data[label]))}
            for index, label in enumerate(order, 1)
        ],
        hide_index=True,
        key=_key("order_table"),
    )
    items = tuple(data[label] for label in order)
    return Traces(items, token(mode, "traces", *(sha256(item) for item in items)))


def _traces(mode: str, examples: dict[str, bytes] | None) -> Traces | None:
    st.subheader("1. Mobility traces")
    if examples is not None:
        return _import_trace(mode, examples)
    source = st.radio("Trace source", TRACE_SOURCES, key=_key("trace_source"), horizontal=True)
    if source == IMPORT_RAW:
        return _import_trace(f"{mode}/{source}", None)
    st.session_state.pop(_result("imported"), None)
    saved = st.checkbox(
        USE_SAVED,
        key=_key("use_saved"),
        help="Replay a downloaded protocol JSON on its processed traces instead of freezing "
        "a new study. Traces are matched to the protocol by content fingerprint.",
    )
    return _processed_traces(f"{mode}/{source}/{'saved' if saved else 'new'}", saved)


# -- detector check ----------------------------------------------------------------------


def _detectors(traces: Traces | None, examples: dict[str, bytes] | None) -> None:
    st.subheader("2. Detector comparison (optional)")
    st.caption(
        "For simulated or synthetic mobility: counts virtual gate crossings at declared "
        "detector positions and compares them descriptively with measured counts. No "
        "threshold is applied and no validity claim is made."
    )
    if examples is not None:
        observations: bytes | None = examples["observations.csv"]
        st.caption("Uses the example observations.csv.")
    else:
        observations = _upload(
            "Detector observations (CSV)",
            ("csv",),
            "observations",
            "Columns as in the observations.csv template.",
        )
    left, middle, right = st.columns(3)
    duration_s = int(
        left.number_input(
            "Window duration (s)", 1, 31 * 86_400, DEFAULT_DURATION_S, 1, key=_key("fit_duration")
        )
    )
    gate_width_m = float(
        middle.number_input(
            "Gate width (m)",
            0.1,
            1000.0,
            DEFAULT_GATE_WIDTH_M,
            0.5,
            key=_key("fit_gate"),
            format="%.1f",
        )
    )
    count = len(traces.items) if traces else 1
    position = int(right.selectbox("Trace", range(1, count + 1), key=_key("fit_trace")))
    trace = traces.items[position - 1] if traces and position <= count else None
    ready = trace is not None and observations is not None
    identity = token(
        traces.identity if traces else "",
        position,
        sha256(observations or b""),
        duration_s,
        gate_width_m,
    )
    if st.button("Compare with detectors", key=_key("fit"), disabled=not ready):
        assert trace is not None and observations is not None
        fit = attempt(
            lambda: api.check_mobility(
                trace, observations, duration_s=duration_s, gate_width_m=gate_width_m
            )
        )
        if fit is not None:
            keep("fit", identity, fit)
    fit = fresh("fit", identity, dict)
    if fit is None:
        return
    st.markdown(
        f"Evidence **{plain(fit.get('evidence', ''))}**, mobility source "
        f"**{plain(fit.get('source_class', ''))}**"
    )
    coverage = fit.get("coverage", {})
    st.dataframe(
        [{"Measure": name.replace("_", " "), "Value": value} for name, value in coverage.items()],
        hide_index=True,
        key=_key("fit_coverage"),
    )
    st.dataframe(detector_rows(fit), hide_index=True, key=_key("fit_detectors"))
    for warning in fit.get("warnings", []):
        st.warning(plain(warning))
    if not fit.get("warnings"):
        st.caption("No warnings.")
    _download(
        "Download fit JSON",
        json_bytes(fit),
        "detector_fit.json",
        "fit_download",
        "application/json",
    )


# -- freeze and run ----------------------------------------------------------------------


def _design_files(examples: dict[str, bytes] | None) -> tuple[bytes | None, ...]:
    if examples is not None:
        st.caption("Uses the example settings.json, sites.csv and classes.csv with a metric grid.")
        return examples["settings.json"], examples["sites.csv"], examples["classes.csv"], None
    left, right = st.columns(2)
    with left:
        settings = _upload(
            "Settings (JSON)",
            ("json",),
            "settings",
            "Contexts in trace order, stratum weights, horizon, bins, rules and seeds.",
        )
        sites = _upload("Sites (CSV)", ("csv",), "sites", "Roadside sites in metres.")
    with right:
        classes = _upload(
            "Task classes (CSV, optional)", ("csv",), "classes", "Defaults apply if omitted."
        )
        zones = _upload(
            "Zones (GeoJSON, optional)",
            ("geojson", "json"),
            "zones",
            "Polygons with zone_id. Use either zones here or a grid in the settings.",
        )
    return settings, sites, classes, zones


def _crosswalk(protocol: Row, uploads: Sequence[int] | None = None) -> None:
    """Study order and timing of every trace, with a command for a manual run."""

    try:
        rows = replay.crosswalk(protocol, uploads)
        pairs = replay.overlaps(protocol)
    except ValueError:
        st.caption("The trace order crosswalk is unavailable for this protocol.")
        return
    zone = protocol.get("design", {}).get("settings", {}).get("time_zone", "UTC")
    st.markdown("**Trace order and timing**")
    st.caption(
        f"Local times are in {plain(zone)} with their UTC offset. Study trace k uses "
        "context k of the settings."
        + (" Upload is the position of the matching uploaded file." if uploads else "")
    )
    st.dataframe(rows, hide_index=True, key=_key("crosswalk"))
    if pairs:
        listed = ", ".join(f"{first} and {second}" for first, second in pairs[:10])
        st.warning(
            f"Observation windows overlap in time for study traces {listed}. Overlapping "
            "windows may not be independent; check the block assignment."
        )
    st.code(replay.cli_command(len(rows)), language="bash")
    st.caption(COMMAND_NOTE)


def _show_protocol(protocol: Row, uploads: Sequence[int] | None = None) -> Row:
    shape = study_shape(protocol)
    st.markdown(f"Protocol digest `{plain(protocol.get('protocol_sha256', ''))}`")
    columns = st.columns(6)
    for column, (label, name) in zip(
        columns,
        (
            ("Runs", "runs"),
            ("Expected tasks", "tasks"),
            ("Traces", "traces"),
            ("Sites", "sites"),
            ("Independent blocks", "blocks"),
            ("Strata", "strata"),
        ),
        strict=True,
    ):
        column.metric(label, shape[name])
    if shape["blocks"] < MINIMUM_BLOCKS:
        st.warning(
            f"Only {shape['blocks']} independent block(s). Intervals and p-values need at least "
            f"{MINIMUM_BLOCKS}; the report will give point estimates only."
        )
    if not shape["complete_blocks"]:
        st.warning(
            "Not every block covers every stratum. Weighted rows will report a point estimate "
            "without an interval."
        )
    _crosswalk(protocol, uploads)
    _download(
        "Download protocol JSON",
        json_bytes(protocol),
        "urban_protocol.json",
        "protocol_download",
        "application/json",
    )
    return shape


def _freeze(mode: str, traces: Traces | None, examples: dict[str, bytes] | None) -> Row | None:
    st.subheader("3. Check and freeze the study")
    settings, sites, classes, zones = _design_files(examples)
    identity = token(
        mode,
        traces.identity if traces else "",
        *(sha256(item) if item is not None else "-" for item in (settings, sites, classes, zones)),
    )
    ready = traces is not None and settings is not None and sites is not None
    if traces is None:
        st.caption("Import or upload at least one trace first.")
    if st.button("Check and freeze", key=_key("freeze"), disabled=not ready):
        assert traces is not None and settings is not None and sites is not None
        protocol = attempt(
            lambda: api.freeze_urban(settings, traces.items, sites, classes=classes, zones=zones)
        )
        if protocol is not None:
            keep("protocol", identity, protocol)
    protocol = fresh("protocol", identity, dict)
    if protocol is None:
        return None
    return {"protocol": protocol, "identity": identity, "shape": _show_protocol(protocol)}


def _saved_mode(examples: dict[str, bytes] | None) -> bool:
    state = st.session_state
    return (
        examples is None
        and state.get(_key("trace_source")) == USE_PROCESSED
        and bool(state.get(_key("use_saved")))
    )


def _saved(mode: str, traces: Traces | None) -> tuple[Row | None, Traces | None]:
    """Load a saved protocol and, on request, match the uploads to it in its order."""

    st.subheader("3. Check against the saved protocol")
    raw = _upload(
        "Saved protocol (JSON)",
        ("json",),
        "saved_protocol",
        "A protocol downloaded from Check and freeze. It is read, never executed.",
    )
    identity = token(mode, "saved", traces.identity if traces else "", sha256(raw or b""))
    if traces is None:
        st.caption("Upload the processed traces first.")
    if st.button(
        "Check traces against protocol",
        key=_key("match"),
        disabled=raw is None or traces is None,
        type="primary",
    ):
        assert raw is not None and traces is not None
        matched = attempt(lambda: replay.match_protocol(raw, traces.items))
        if matched is not None:
            keep("matched", identity, matched)
    matched = fresh("matched", identity, tuple)
    if matched is None:
        if raw is not None:
            preview = attempt(lambda: replay.read_protocol(raw))
            if preview is not None:
                st.caption("Saved protocol loaded. Check the traces against it to enable the run.")
                _crosswalk(preview)
        return None, None
    assert traces is not None
    lock, ordered = matched
    positions = {sha256(item): index for index, item in enumerate(traces.items, 1)}
    uploads = [positions[sha256(item)] for item in ordered]
    st.success(
        f"All {len(ordered)} uploaded traces match the saved protocol and reproduce it.",
        icon=":material/verified:",
    )
    frozen = {"protocol": lock, "identity": identity, "shape": _show_protocol(lock, uploads)}
    return frozen, Traces(ordered, token(identity, "ordered"))


def _run(frozen: Row | None, traces: Traces | None) -> Row | None:
    st.subheader("4. Run")
    identity = frozen["identity"] if frozen else ""
    allowed = frozen is not None and within_budget(frozen["shape"])
    if frozen is not None and not allowed:
        st.warning(
            f"This study exceeds the page budget of {UI_MAX_RUNS} runs or {UI_MAX_TASKS:,} "
            "expected tasks."
        )
        st.caption(CLI_NOTE)
    elif frozen is None:
        st.caption("Freeze the study, or check a saved protocol, to enable the run.")
    if st.button(
        "Run study", key=_key("run"), disabled=not allowed or traces is None, type="primary"
    ):
        assert frozen is not None and traces is not None
        raw = json_bytes(frozen["protocol"])
        with st.spinner("Running the frozen study"):
            result = attempt(lambda: api.run_urban(raw, traces.items))
        if result is not None:
            keep("report", identity, result)
    return fresh("report", identity, dict)


# -- results -----------------------------------------------------------------------------


def _headline(report: Row) -> None:
    left, middle, right = st.columns(3)
    left.metric("Evidence", str(report.get("evidence", "")))
    middle.metric("Mobility source class", str(report.get("mobility_source_class", "")))
    right.metric("Baseline rule", str(report.get("baseline", "")))
    st.caption(f"Report digest {plain(report.get('report_sha256', ''))}")
    with st.expander("Limitations"):
        st.text(str(report.get("limitations", "")))


def _coverage(report: Row) -> None:
    st.markdown("**Coverage and missingness**")
    st.dataframe(
        [qa_row(qa, index) for index, qa in enumerate(report.get("qa", []), 1)],
        hide_index=True,
        key=_key("result_qa"),
    )
    st.dataframe(status_counts(report), hide_index=True, key=_key("result_status"))
    st.caption(
        "Empty cells are zone and time bins without offered tasks. They have no on-time "
        "fraction; they are not zero."
    )


def _effects(report: Row, condition: tuple[int, str, bool]) -> None:
    method = report.get("method", {})
    st.markdown("**Block-aware paired effects**")
    st.caption(
        f"Difference = rule minus baseline on-time fraction, paired by trace and seed. The "
        f"statistical unit is the independent block ({method.get('n_blocks', '—')} blocks, "
        f"{method.get('n_traces', '—')} traces). Intervals are "
        f"{plain(method.get('interval_method', ''))}, {method.get('confidence', 0.95):.0%}. "
        "Status explains when an interval is withheld."
    )
    st.dataframe(
        effect_rows(report, "overall", condition), hide_index=True, key=_key("effects_overall")
    )
    if report.get("zones_geojson"):
        from traffictwin.ui.urban_map import render_zone_map

        render_zone_map(report, condition)
    zone_rows = effect_rows(report, "zone", condition)
    if zone_rows:
        st.markdown("**Effects by zone**")
        st.dataframe(zone_rows, hide_index=True, key=_key("effects_zone"))


def _zones_and_time(report: Row, condition: tuple[int, str, bool]) -> None:
    cells = report.get("cells", [])
    st.markdown("**Zones and time (pooled counts, descriptive)**")
    st.caption("Counts summed over all runs of each rule. These are not effect estimates.")
    st.dataframe(pooled(cells, "zone_id", condition), hide_index=True, key=_key("zone_table"))
    over_time = pooled(cells, "bin_start_local", condition)
    st.dataframe(over_time, hide_index=True, key=_key("time_table"))
    points = [row for row in over_time if row["on_time_fraction"] is not None]
    if points:
        st.line_chart(
            points,
            x="bin_start_local",
            y="on_time_fraction",
            color="policy",
            x_label="Bin start (study time zone)",
            y_label="On-time fraction",
        )


def _export(report: Row) -> None:
    from traffictwin.ui.urban_sharing import sharing_review

    sharing_review(report)
    st.markdown("**Downloads**")
    _download(
        "Download report JSON",
        json_bytes(report),
        "urban_report.json",
        "report_download",
        "application/json",
    )
    parquet = st.toggle("Include Parquet tables", key=_key("parquet"))
    with st.expander("RO-Crate metadata (optional)"):
        st.caption(
            "Supply both fields to include publication metadata. Leave both blank for a "
            "working copy. This download does not publish anything."
        )
        date = st.text_input("Publication date (YYYY-MM-DD)", key=_key("publication_date"))
        terms = st.text_input("Usage terms or licence identifier", key=_key("license"))
    identity = token(report.get("report_sha256", ""), parquet, date, terms)
    if st.button("Prepare portable package", key=_key("package")):
        package = attempt(
            lambda: api.export_package(
                report,
                parquet=parquet,
                publication_date=date.strip() or None,
                license_text=terms.strip() or None,
            )
        )
        if package is not None:
            keep("package_bytes", identity, package)
    package = fresh("package_bytes", identity, bytes)
    if package is not None:
        _download(
            "Download package",
            package,
            "urban_package.zip",
            "package_download",
            "application/zip",
        )


def _results(report: Row) -> None:
    st.subheader("5. Results")
    _headline(report)
    options = conditions(report)
    if not options:
        st.warning("The report has no effect rows.")
        _export(report)
        return
    condition = st.selectbox(
        "Condition", options, format_func=condition_label, key=_key("condition")
    )
    if condition is None:
        return
    _coverage(report)
    _effects(report, condition)
    _zones_and_time(report, condition)
    _export(report)


def _verify() -> None:
    with st.expander("Verify a package"):
        raw = _upload("Package", ("zip",), "verify_file", "A package from Prepare package.")
        identity = token(sha256(raw or b""))
        if st.button("Verify package", key=_key("verify"), disabled=raw is None):
            assert raw is not None
            result = attempt(lambda: api.verify_package(raw))
            if result is not None:
                keep("verified", identity, result)
        result = fresh("verified", identity, dict)
        if result is not None and result.get("valid") is not True:
            st.error("The package could not be verified.")
        if result is not None and result.get("valid") is True:
            st.success("Package verified.", icon=":material/verified:")
            st.text(
                f"Report digest {result.get('report_sha256', '')}\n"
                f"Protocol digest {result.get('protocol_sha256', '')}"
            )
        if st.button(
            "Recalculate from the package tables", key=_key("audit"), disabled=raw is None
        ):
            from traffictwin.urban.audit import audit_package

            assert raw is not None
            summary = attempt(lambda: audit_package(raw))
            if summary is not None:
                keep("audit", identity, summary)
        summary = fresh("audit", identity, dict)
        if summary is not None:
            st.success(
                f"Recalculation matched {summary['effects']:,} effect rows across "
                f"{summary['runs']:,} runs."
            )
            st.caption(summary["limitations"])
            _download(
                "Download arithmetic audit",
                json_bytes(summary),
                "audit.json",
                "audit_download",
                "application/json",
            )


# -- page --------------------------------------------------------------------------------


def render_urban_panel() -> None:
    """Render the urban trace study on local data: import, check, freeze, run, export."""

    st.caption(
        "Compare roadside placement rules on your own mobility traces. Outcomes are simulated "
        "and exploratory; the input fleet need not represent general traffic."
    )
    _privacy()
    mode = st.radio("Input", MODES, key=_key("mode"), horizontal=True)
    examples = _examples() if mode == EXAMPLE else None
    if examples is None:
        _templates()
    traces = _traces(mode, examples)
    st.divider()
    _detectors(traces, examples)
    st.divider()
    if _saved_mode(examples):
        st.session_state.pop(_result("protocol"), None)
        frozen, traces = _saved(mode, traces)
    else:
        st.session_state.pop(_result("matched"), None)
        frozen = _freeze(mode, traces, examples)
    st.divider()
    report = _run(frozen, traces)
    if report is not None:
        st.divider()
        _results(report)
    else:
        st.session_state.pop(_result("package_bytes"), None)
        st.session_state.pop(_key("disclosure"), None)
    st.divider()
    _verify()
    with st.expander("Heavier studies from the command line"):
        st.caption(CLI_NOTE)
