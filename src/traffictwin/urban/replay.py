"""Replay a saved urban study protocol on processed traces supplied in any order.

``match_protocol`` decodes every processed trace with the trusted decoder, pairs it
with exactly one trace record of the saved protocol by its execution and content
fingerprints, and then re-checks the whole study with ``prepare_run`` in the
protocol's own order. Nothing is executed. Diagnostics name positions and counts
only, never file names, positions or identifiers from the data.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from traffictwin import __version__
from traffictwin.env.holdout import mobility_content_sha256
from traffictwin.env.model import MODEL_VERSION
from traffictwin.env.study_plan import MAX_TRACES, canonical, digest, read_record
from traffictwin.urban.design import Design
from traffictwin.urban.mobility import MAX_ARTIFACT_BYTES, decode_trace
from traffictwin.urban.protocol import FORMAT, MAX_TRACE_BYTES, prepare_run, read_json

__all__ = [
    "MAX_PROTOCOL_BYTES",
    "cli_command",
    "crosswalk",
    "match_protocol",
    "overlaps",
    "read_protocol",
]

MAX_PROTOCOL_BYTES = 16_000_000
"""Largest saved protocol accepted (the limit ``read_json`` and the CLI apply)."""

_HEX = re.compile(r"[0-9a-f]{64}")
_PLACEHOLDER_PROTOCOL = "urban_protocol.json"
_PLACEHOLDER_REPORT = "urban_report.json"


def _digest_field(record: Mapping[str, Any], name: str, index: int) -> str:
    value = record.get(name)
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise ValueError(f"Protocol trace {index} has no valid {name}")
    return value


def read_protocol(raw: bytes) -> dict[str, Any]:
    """Parse a saved protocol and check that it is complete, unedited and current.

    This is a structural check without traces. ``match_protocol`` performs the full one.
    """
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_PROTOCOL_BYTES:
        raise ValueError(f"A saved protocol is 1 to {MAX_PROTOCOL_BYTES:,} bytes")
    saved = read_json(raw, limit=MAX_PROTOCOL_BYTES)
    if saved.get("format") != FORMAT or not isinstance(saved.get("design"), dict):
        raise ValueError("Expected a frozen urban study protocol")
    body = {name: value for name, value in saved.items() if name != "protocol_sha256"}
    if saved.get("protocol_sha256") != digest(body):
        raise ValueError("Protocol digest mismatch. The file was changed after freezing")
    if saved.get("software_version") != __version__ or saved.get("model_version") != MODEL_VERSION:
        raise ValueError(
            "Protocol was frozen with a different TrafficTwin or model version. "
            "Freeze the study again with this version"
        )
    try:
        design = read_record(Design, canonical(saved["design"]))
    except ValidationError:
        raise ValueError("Protocol design is not a valid urban study design") from None
    records = saved.get("traces")
    contexts = design.settings.contexts
    if not isinstance(records, list) or len(records) != len(contexts):
        raise ValueError("Protocol must list one trace record per context")
    seen: set[str] = set()
    for index, record in enumerate(records, 1):
        if not isinstance(record, dict) or record.get("trace") != index:
            raise ValueError(f"Protocol trace {index} is out of order or malformed")
        if not isinstance(record.get("start_utc"), str):
            raise ValueError(f"Protocol trace {index} has no start instant")
        execution = _digest_field(record, "execution_sha256", index)
        content = _digest_field(record, "content_sha256", index)
        if execution in seen or content in seen:
            raise ValueError(f"Protocol trace {index} duplicates an earlier trace")
        seen.update((execution, content))
    for name in ("run_count", "expected_tasks"):
        value = saved.get(name)
        if type(value) is not int or value < 0:
            raise ValueError(f"Protocol has no valid {name}")
    return saved


def match_protocol(
    protocol: bytes, traces: Sequence[bytes]
) -> tuple[dict[str, Any], tuple[bytes, ...]]:
    """Return the verified protocol lock and the traces in its order.

    ``traces`` may arrive in any order. Each must decode, carry a valid fingerprint
    and match exactly one protocol trace by execution and content digest. Missing,
    extra, duplicate, modified or stale traces and protocols raise ``ValueError``.
    """
    saved = read_protocol(protocol)
    records: list[dict[str, Any]] = saved["traces"]
    if not 0 < len(traces) <= MAX_TRACES:
        raise ValueError(f"Supply 1 to {MAX_TRACES} processed traces")
    if any(not isinstance(raw, bytes) for raw in traces):
        raise ValueError("Each processed trace must be bytes")
    if sum(map(len, traces)) > MAX_TRACE_BYTES:
        raise ValueError(f"Processed traces exceed {MAX_TRACE_BYTES:,} bytes in total")
    wanted = {
        (record["execution_sha256"], record["content_sha256"]): index
        for index, record in enumerate(records)
    }
    placed: dict[int, int] = {}  # protocol index -> upload index
    keys: dict[tuple[str, str], int] = {}
    for upload, raw in enumerate(traces):
        if len(raw) > MAX_ARTIFACT_BYTES:
            raise ValueError(f"Upload {upload + 1} exceeds {MAX_ARTIFACT_BYTES:,} bytes")
        try:
            item = decode_trace(raw)
        except ValueError:
            raise ValueError(f"Upload {upload + 1} is not an unmodified processed trace") from None
        key = (item.trace.fingerprint(), mobility_content_sha256(item.trace))
        if key in keys:
            raise ValueError(f"Upload {upload + 1} duplicates upload {keys[key] + 1}")
        keys[key] = upload
        index = wanted.get(key)
        if index is None:
            raise ValueError(f"Upload {upload + 1} matches no trace in the saved protocol")
        placed[index] = upload
    missing = [index + 1 for index in range(len(records)) if index not in placed]
    if missing:
        listed = ", ".join(map(str, missing[:10]))
        raise ValueError(f"No upload matches protocol trace(s) {listed}")
    ordered = tuple(traces[placed[index]] for index in range(len(records)))
    try:
        prepared = prepare_run(protocol, ordered)
    except ValidationError:
        raise ValueError("Traces match by digest, but the protocol does not reproduce") from None
    except ValueError as error:
        raise ValueError(
            f"Traces match by digest, but the protocol does not reproduce: {error}"
        ) from None
    return prepared.protocol, ordered


def _instant(text: str) -> datetime:
    if not text.endswith("Z"):
        raise ValueError("Trace start is not a UTC instant")
    return datetime.fromisoformat(text)


def _windows(protocol: Mapping[str, Any]) -> list[tuple[datetime, datetime]]:
    settings = protocol["design"]["settings"]
    length = timedelta(seconds=int(settings["duration_s"]))
    return [
        (start, start + length)
        for start in (_instant(str(record["start_utc"])) for record in protocol["traces"])
    ]


def crosswalk(
    protocol: Mapping[str, Any], uploads: Sequence[int] | None = None
) -> list[dict[str, Any]]:
    """One row per protocol trace: study order, upload position, timing and context.

    ``uploads[k]`` is the 1-based upload position of protocol trace ``k + 1``. Rows
    hold dates, labels and a short content hash only. Raises ``ValueError`` when the
    protocol lacks the fields needed.
    """
    try:
        settings = protocol["design"]["settings"]
        contexts = settings["contexts"]
        records = protocol["traces"]
        zone = ZoneInfo(str(settings.get("time_zone", "UTC")))
        windows = _windows(protocol)
        if len(contexts) != len(records) or (uploads is not None and len(uploads) != len(records)):
            raise ValueError("count")
        rows = []
        for index, (record, context, (start, end)) in enumerate(
            zip(records, contexts, windows, strict=True)
        ):
            row: dict[str, Any] = {"Study trace": index + 1}
            if uploads is not None:
                row["Upload"] = int(uploads[index])
            row.update(
                {
                    "Recorded date": str(context["recorded_date"]),
                    "Day type": str(context["day_type"]),
                    "Period": str(context["period"]),
                    "Block": str(context["block_id"]),
                    "Start (UTC)": start.isoformat().replace("+00:00", "Z"),
                    "Start (local)": start.astimezone(zone).isoformat(),
                    "End (local)": end.astimezone(zone).isoformat(),
                    "Trace hash": str(record["content_sha256"])[:12],
                }
            )
            rows.append(row)
    except (KeyError, TypeError, ValueError, OverflowError, LookupError):
        raise ValueError("The protocol has no complete trace timing") from None
    return rows


def overlaps(protocol: Mapping[str, Any]) -> list[tuple[int, int]]:
    """Pairs of 1-based study traces whose observation windows overlap in time."""
    try:
        windows = _windows(protocol)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("The protocol has no complete trace timing") from None
    return [
        (first + 1, second + 1)
        for first in range(len(windows))
        for second in range(first + 1, len(windows))
        if windows[first][0] < windows[second][1] and windows[second][0] < windows[first][1]
    ]


def cli_command(count: int) -> str:
    """Shell command running a saved protocol on ``count`` traces in study order.

    Paths are placeholders: ``trace-01.json`` stands for study trace 1, and so on.
    """
    if type(count) is not int or not 0 < count <= MAX_TRACES:
        raise ValueError(f"Use 1 to {MAX_TRACES} traces")
    lines = [f"traffictwin study run --protocol {_PLACEHOLDER_PROTOCOL}"]
    lines += [f"  --trace trace-{index:02d}.json" for index in range(1, count + 1)]
    lines.append(f"  --output {_PLACEHOLDER_REPORT}")
    return " \\\n".join(lines)
