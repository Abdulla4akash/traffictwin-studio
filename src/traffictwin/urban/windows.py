"""Cut one long recording into the declared windows of a paired urban study.

An opt-in urban v2 step that sits before ``traffictwin.urban.mobility``. It reads
bytes the caller already holds, writes nothing and runs no tasks. Every window
becomes an ordinary v1 trace, so nothing downstream changes when it is unused.

**Inputs.** ``raw`` is one recording in the v1 position format: CSV (UTF-8) or
Parquet with the columns ``vehicle_id,t_utc,x_m,y_m`` or ``vehicle_id,t_utc,lon,lat``
and ``t_utc`` as ISO-8601 UTC text ending in ``Z`` or epoch seconds, one form per
recording. ``manifest`` is one v1 ``traffictwin.mobility.v1`` manifest shared by
every window. Its ``wall_clock_start_utc`` is the *recording origin*: no sample
may precede it and none may lie more than 31 days after it. ``windows`` is a
UTF-8 CSV with exactly these columns, in this order, and 1 to 40 rows::

    window_id,start_local,duration_s,day_type,period,block_id
    mon-am,2026-06-01T08:00,600,weekday,AM,day-1
    mon-pm,2026-06-01T17:00:00,600,weekday,PM,day-1

* ``window_id``: a private label ``[A-Za-z0-9][A-Za-z0-9_.-]{0,63}``, unique
  without regard to case. It appears only in ``window-audit.json``.
* ``start_local``: wall time ``YYYY-MM-DDTHH:MM[:SS]`` in ``time_zone``, an IANA
  name such as ``Europe/London``. A wall time that the zone skips or repeats at a
  daylight-saving change is refused, never guessed.
* ``duration_s``: whole seconds from 10 to 3600, the same in every row.
* ``day_type``, ``period``, ``block_id``: the v1 trace context identifiers.

**Windows.** A window is the half-open UTC range ``[start, start + duration_s)``.
Windows must be disjoint in real UTC time, start at or after the recording
origin and each hold at least one sample; a window without samples is refused
rather than emitted empty. Each local calendar day that a window touches belongs
to the window's block, and a day may belong to one block only, so a window that
crosses midnight cannot make the next day a second independent block. No
analytical weight is derived: ``contexts.json`` carries contexts only.

**Cutting.** A row belongs to the window that holds its ``t_utc`` and to no
other. A CSV window is the recording's header followed by the recording's own
rows, byte for byte and in recording order (a leading byte-order mark is kept),
so the trace equals the v1 import of the same hand-cut CSV under the same
manifest with ``wall_clock_start_utc`` set to the window start, including its
``artifact_sha256``. Samples outside a window are never used: nothing is
interpolated across a window edge and nothing fills a silence. Every row is
parsed, so a malformed row is refused wherever it lies. The area of use of the
declared EPSG is checked by the v1 importer for the rows inside windows.

**Parquet.** A Parquet recording is read in bounded batches and each window is
written as CSV before the v1 import; see ``PARQUET_CONVERSION`` for the exact
text rules. Times, identifiers and coordinates keep their values, so the trace
content equals the v1 import of the same rows. Only ``source_sha256`` (and so
``artifact_sha256``) names the converted CSV instead of a Parquet file.

**Output.** A flat mapping of file names to bytes, all private:

* ``trace-01.json``, ``qa-01.json``, ...: ``encode_trace`` output and the v1 QA
  record of each window, numbered in ``windows.csv`` row order.
* ``contexts.json``: ``contexts`` (v1 context objects in the same order),
  ``time_zone`` and ``duration_s``, ready to place in v1 study settings.
* ``window-audit.json``: row accounting (``input_rows == window_rows +
  outside_rows``), an index and QA counts for each window and
  ``edge_truncated_spans``. It holds counts, hashes, window times and labels
  only: no coordinate and no vehicle identifier.

**Limits.** 64 MB and one million rows of recording, 40 windows, 128 MB of
encoded traces in total and ``MAX_OUTPUT_BYTES`` for all files together. Every
refusal is a ``ValueError`` that names a row number or count, never a value.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import re
from array import array
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any, Final
from zoneinfo import ZoneInfo, available_timezones

from pydantic import ValidationError

from traffictwin.env.model import MICROSECONDS
from traffictwin.env.study_plan import MAX_TRACES, canonical, digest, read_record
from traffictwin.urban.inference import IDENTIFIER, TraceContext
from traffictwin.urban.mobility import (
    MAX_COORDINATE_M,
    MAX_HORIZON_S,
    MAX_INPUT_SAMPLES,
    MAX_PARQUET_DECODED_BYTES,
    MAX_RAW_BYTES,
    MobilityManifest,
    _header_error,
    _iso_us,
    _number,
    _time_us,
    encode_trace,
    import_mobility,
)
from traffictwin.urban.protocol import MAX_TRACE_BYTES, read_json

__all__ = [
    "AUDIT_FORMAT",
    "CSV_CONVERSION",
    "DEFINITIONS",
    "MAX_INPUT_SAMPLES",
    "MAX_OUTPUT_BYTES",
    "MAX_RAW_BYTES",
    "MAX_TRACE_BYTES",
    "MAX_WINDOWS",
    "MAX_WINDOWS_BYTES",
    "PARQUET_CONVERSION",
    "WINDOW_COLUMNS",
    "cut_windows",
]

AUDIT_FORMAT: Final = "traffictwin.urban.window_audit.v2"
WINDOW_COLUMNS: Final = (
    "window_id",
    "start_local",
    "duration_s",
    "day_type",
    "period",
    "block_id",
)
MAX_WINDOWS: Final = MAX_TRACES
"""Most windows in one cut; the v1 limit on traces in one study."""
MAX_WINDOWS_BYTES: Final = 256_000
"""Largest ``windows.csv``, in bytes."""
MAX_OUTPUT_BYTES: Final = MAX_TRACE_BYTES + 2_000_000
"""Largest total size of all returned files: the trace limit plus QA, contexts and audit."""
PARQUET_BATCH_ROWS: Final = 50_000
"""Most Parquet rows decoded into Python objects at one time."""

PRIVACY: Final = (
    "PRIVATE: every file from this cut describes individual vehicle movements or the "
    "private window plan. Keep them on this machine; do not share, upload or publish them."
)
CSV_CONVERSION: Final = (
    "Each window is the header of the recording followed by the rows of the recording "
    "whose t_utc lies in the window, byte for byte and in recording order. A leading "
    "UTF-8 byte-order mark is kept."
)
PARQUET_CONVERSION: Final = (
    "Each window is written as UTF-8 CSV: the header line, then one line per Parquet row "
    "in recording order, each ending in a line feed. Text vehicle_id is unchanged and is "
    "quoted only when it holds a comma, a double quote or a line break; a whole-number "
    "vehicle_id is written in decimal. Text t_utc is unchanged; whole and 64-bit floating "
    "epoch seconds are written as plain decimals and UTC timestamps as epoch seconds to "
    "the microsecond. Whole-number coordinates are written in decimal and floating ones "
    "as the shortest decimal that reads back to the same 64-bit value."
)
DEFINITIONS: Final = {
    "input_rows": "Data rows in the recording. input_rows equals window_rows plus outside_rows.",
    "window_rows": (
        "Rows whose t_utc lies in a window, start included and end excluded. Each such "
        "row is in exactly one window and is the whole input of that window's import."
    ),
    "outside_rows": (
        "Rows in no window: before the first, between two or after the last. They are "
        "checked for form and never used."
    ),
    "edge_truncated_spans": (
        "Gap-free sample runs that a window edge cut short: a vehicle has a sample in the "
        "window and its neighbouring sample in time, no more than gap_ceiling_s away, "
        "lies before the window start or at or after its end. A run cut at both edges "
        "counts once. The samples beyond the edge are not used, so the trace of such a "
        "vehicle starts at its first sample in the window and ends at its last."
    ),
    "qa": (
        "Counts copied from the v1 QA record of the window, which is the qa file in "
        "full. Missing samples stay missing: a silence longer than gap_ceiling_s is a gap."
    ),
}

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_LOCAL = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?")
_DURATION = re.compile(r"[1-9][0-9]{1,3}")
_HOST_ZONES = frozenset({"localtime", "posixrules"})
_QA_COUNTS = (
    "input_samples",
    "kept_samples",
    "dropped_samples",
    "dropped_duplicate_samples",
    "dropped_off_grid_samples",
    "gaps",
    "speed_flags",
    "output_samples",
    "interpolated_samples",
    "vehicles",
    "spans",
)
_Record = tuple[Sequence[object], str | None]
"""The values of one data row, then its original CSV text when the input is CSV."""


@dataclass(frozen=True)
class _Window:
    """One checked ``windows.csv`` row. ``line`` counts the header as row 1."""

    line: int
    window_id: str
    start_local: str
    start_us: int
    end_us: int
    days: frozenset[str]
    context: TraceContext


@dataclass
class _Cut:
    """Window rows as CSV text, and for every input row its time, window and vehicle number."""

    rows: list[list[str]]
    times: array[int]
    slots: array[int]
    who: array[int]


def cut_windows(
    raw: bytes, manifest: bytes, windows: bytes, *, time_zone: str, parquet: bool = False
) -> dict[str, bytes]:
    """Cut ``raw`` into the windows of ``windows`` and import each one as a v1 trace.

    Returns the private files described in the module docstring, in the order
    ``trace-01.json``, ``qa-01.json``, ..., ``contexts.json``, ``window-audit.json``.
    Raises ``ValueError`` and returns nothing unless every window succeeds.
    """

    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_RAW_BYTES:
        raise ValueError(f"position input must be 1 to {MAX_RAW_BYTES:,} bytes")
    declaration = _declaration(manifest)
    zone = _zone(time_zone)
    origin_us = _iso_us(declaration.wall_clock_start_utc) or 0
    plan, duration_s = _plan(windows, zone, origin_us)
    lonlat = declaration.coordinates == "lonlat"
    columns = ["vehicle_id", "t_utc", *(("lon", "lat") if lonlat else ("x_m", "y_m"))]
    header, records = _parquet_records(raw, columns) if parquet else _csv_records(raw, columns)
    mark = codecs.BOM_UTF8 if not parquet and raw.startswith(codecs.BOM_UTF8) else b""
    cut = _assign(records, plan, columns, origin_us, lonlat, len(mark) + len(header.encode()))
    empty = [window.line for window, rows in zip(plan, cut.rows, strict=True) if not rows]
    if empty:
        raise ValueError(
            f"windows.csv rows {_listed(empty)} select no recorded sample. A window without "
            "data is not emitted empty; remove it or check start_local and time_zone"
        )
    truncated = _edge_truncated(cut, declaration.gap_ceiling_s * MICROSECONDS, len(plan))

    files: dict[str, bytes] = {}
    entries: list[dict[str, Any]] = []
    encoded = 0
    for index, window in enumerate(plan, 1):
        count = len(cut.rows[index - 1])
        piece = mark + (header + "".join(cut.rows[index - 1])).encode()
        cut.rows[index - 1] = []
        start_utc = _utc_text(window.start_us)
        try:
            item = import_mobility(
                piece, declaration.model_copy(update={"wall_clock_start_utc": start_utc})
            )
            trace = encode_trace(item)
        except ValueError as exc:
            raise ValueError(f"windows.csv row {window.line} (trace {index:02d}): {exc}") from None
        encoded += len(trace)
        if encoded > MAX_TRACE_BYTES:
            raise ValueError(
                f"the encoded traces exceed {MAX_TRACE_BYTES:,} bytes in total; cut fewer "
                "or shorter windows or use a larger step_s"
            )
        if item.qa["input_samples"] != count:
            raise ValueError(f"windows.csv row {window.line}: window rows are not all accounted")
        quality = _json(item.qa)
        names = (f"trace-{index:02d}.json", f"qa-{index:02d}.json")
        files[names[0]], files[names[1]] = trace, quality
        entries.append(
            {
                "index": index,
                "window_id": window.window_id,
                "windows_row": window.line,
                "trace_file": names[0],
                "qa_file": names[1],
                "start_local": window.start_local,
                "start_utc": start_utc,
                "end_utc": _utc_text(window.end_us),
                "context": window.context.model_dump(mode="json"),
                "window_rows": count,
                "edge_truncated_spans": truncated[index - 1],
                "source_sha256": item.source_sha256,
                "trace_sha256": item.qa["trace_sha256"],
                "trace_file_sha256": hashlib.sha256(trace).hexdigest(),
                "qa_file_sha256": hashlib.sha256(quality).hexdigest(),
                "qa": {name: item.qa[name] for name in _QA_COUNTS},
            }
        )

    inside, outside = sum(entry["window_rows"] for entry in entries), cut.slots.count(-1)
    if inside + outside != len(cut.times):
        raise ValueError("recording rows are not all accounted for; nothing was written")
    files["contexts.json"] = _json(
        {
            "contexts": [window.context.model_dump(mode="json") for window in plan],
            "time_zone": zone.key,
            "duration_s": duration_s,
        }
    )
    files["window-audit.json"] = _json(
        {
            "format": AUDIT_FORMAT,
            "private": True,
            "notice": PRIVACY,
            "time_zone": zone.key,
            "duration_s": duration_s,
            "recording": {
                "format": "parquet" if parquet else "csv",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "manifest_sha256": digest(declaration.model_dump(mode="json")),
                "windows_sha256": hashlib.sha256(windows).hexdigest(),
                "origin_utc": declaration.wall_clock_start_utc,
            },
            "slices": {
                "format": "csv",
                "conversion": PARQUET_CONVERSION if parquet else CSV_CONVERSION,
            },
            "counts": {
                "windows": len(plan),
                "input_rows": len(cut.times),
                "window_rows": inside,
                "outside_rows": outside,
                "edge_truncated_spans": sum(truncated),
            },
            "definitions": DEFINITIONS,
            "windows": entries,
        }
    )
    if sum(map(len, files.values())) > MAX_OUTPUT_BYTES:
        raise ValueError(f"the cut exceeds {MAX_OUTPUT_BYTES:,} bytes of output in total")
    return files


def _declaration(manifest: bytes) -> MobilityManifest:
    """Read the shared manifest exactly as ``api.import_local`` reads a manifest."""

    if not isinstance(manifest, bytes):
        raise ValueError("manifest must be the bytes of one v1 mobility manifest")
    try:
        return read_record(MobilityManifest, canonical(read_json(manifest)))
    except ValidationError as exc:
        problem = exc.errors(include_url=False, include_input=False)[0]
        fields = ".".join(str(k) for k in problem["loc"] if k in MobilityManifest.model_fields)
        raise ValueError(f"Check manifest {fields or 'fields'}. {problem['msg']}") from None
    except ValueError as exc:
        raise ValueError(f"manifest: {exc}") from None


def _zone(time_zone: str) -> ZoneInfo:
    # Only listed names, and never the alias for the zone of this host: the same
    # inputs must give the same cut on every machine.
    if (
        not isinstance(time_zone, str)
        or time_zone in _HOST_ZONES
        or time_zone not in available_timezones()
    ):
        raise ValueError("time_zone must be a known IANA name such as Europe/London, or UTC")
    return ZoneInfo(time_zone)


def _instants(naive: datetime, zone: ZoneInfo) -> list[datetime]:
    """Every UTC instant at which ``zone`` shows the wall time ``naive``: none, one or two."""

    found = {naive.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1)}
    return sorted(m for m in found if m.astimezone(zone).replace(tzinfo=None) == naive)


def _start(text: str, zone: ZoneInfo, where: str) -> tuple[datetime, datetime]:
    """Return the wall time and its one UTC instant, refusing a skipped or repeated time."""

    match = _LOCAL.fullmatch(text)
    try:
        if match is None:
            raise ValueError
        year, month, day, hour, minute, second = (int(part) for part in match.groups("0"))
        naive = datetime(year, month, day, hour, minute, second)
        moments = _instants(naive, zone)
    except (ValueError, OverflowError):
        raise ValueError(
            f"{where}: start_local must be a real local wall time like 2026-01-31T08:00 "
            "or 2026-01-31T08:00:00, without an offset or a Z"
        ) from None
    if not moments:
        raise ValueError(
            f"{where}: start_local does not exist in {zone.key}; the clocks skip it "
            "at a daylight-saving change"
        )
    if len(moments) > 1:
        raise ValueError(
            f"{where}: start_local happens twice in {zone.key} when the clocks go back; "
            "choose a start outside the repeated time"
        )
    return naive, moments[0]


def _plan(raw: bytes, zone: ZoneInfo, origin_us: int) -> tuple[list[_Window], int]:
    """Check ``windows.csv`` and return its windows in row order with their shared duration."""

    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_WINDOWS_BYTES:
        raise ValueError(f"windows.csv must be 1 to {MAX_WINDOWS_BYTES:,} bytes")
    try:
        table = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        raise ValueError("windows.csv must be a UTF-8 CSV with complete rows") from None
    if not table or table[0] != list(WINDOW_COLUMNS):
        raise ValueError(
            f"windows.csv columns must be exactly {','.join(WINDOW_COLUMNS)} in that order"
        )
    if not 1 <= len(table) - 1 <= MAX_WINDOWS:
        raise ValueError(f"windows.csv needs 1 to {MAX_WINDOWS} windows after its header")

    plan: list[_Window] = []
    seen: dict[str, int] = {}
    shared = 0
    for line, values in enumerate(table[1:], 2):
        where = f"windows.csv row {line}"
        if len(values) != len(WINDOW_COLUMNS) or any(value != value.strip() for value in values):
            raise ValueError(f"{where} needs {len(WINDOW_COLUMNS)} values without padding")
        window_id, start_local, duration, day_type, period, block_id = values
        if not IDENTIFIER.fullmatch(window_id):
            raise ValueError(
                f"{where}: window_id must be an ASCII identifier [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}"
            )
        if seen.setdefault(window_id.casefold(), line) != line:
            raise ValueError(
                f"{where} repeats the window_id of row {seen[window_id.casefold()]}; "
                "identifiers must be unique without regard to case"
            )
        if not _DURATION.fullmatch(duration) or not 10 <= int(duration) <= 3600:
            raise ValueError(f"{where}: duration_s must be whole seconds from 10 to 3600")
        shared = shared or int(duration)
        if int(duration) != shared:
            raise ValueError(
                f"{where}: duration_s differs from row 2; every window of a study has one duration"
            )
        naive, start = _start(start_local, zone, where)
        try:
            end = start + timedelta(seconds=shared)
            last_day = (end - timedelta(microseconds=1)).astimezone(zone).date()
        except OverflowError:
            raise ValueError(f"{where}: the window runs past the end of the calendar") from None
        try:
            context = TraceContext(
                recorded_date=naive.date().isoformat(),
                day_type=day_type,
                period=period,
                block_id=block_id,
            )
        except ValidationError as exc:
            field = exc.errors(include_url=False, include_input=False)[0]["loc"][0]
            raise ValueError(
                f"{where}: {field} must be an ASCII identifier [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}"
            ) from None
        plan.append(
            _Window(
                line=line,
                window_id=window_id,
                start_local=naive.isoformat(),
                start_us=(start - _EPOCH) // timedelta(microseconds=1),
                end_us=(end - _EPOCH) // timedelta(microseconds=1),
                days=frozenset({context.recorded_date, last_day.isoformat()}),
                context=context,
            )
        )

    block_of_day: dict[str, _Window] = {}
    for window in plan:
        if window.start_us < origin_us:
            raise ValueError(
                f"windows.csv row {window.line} starts before wall_clock_start_utc, the "
                "recording origin; nothing was recorded then"
            )
        if window.end_us - origin_us > MAX_HORIZON_S * MICROSECONDS:
            raise ValueError(
                f"windows.csv row {window.line} ends more than {MAX_HORIZON_S // 86_400} days "
                "after wall_clock_start_utc; check the origin, start_local and time_zone"
            )
        for day in sorted(window.days):
            first = block_of_day.setdefault(day, window)
            if first.context.block_id != window.context.block_id:
                raise ValueError(
                    f"windows.csv rows {first.line} and {window.line} put one local day in two "
                    "blocks. A day, including the day a window runs into after midnight, "
                    "cannot count as two independent blocks; give them one block_id"
                )
    for earlier, later in pairwise(sorted(plan, key=lambda window: window.start_us)):
        if later.start_us < earlier.end_us:
            raise ValueError(
                f"windows.csv rows {earlier.line} and {later.line} overlap in real UTC time; "
                "windows are half-open ranges and must be disjoint"
            )
    return plan, shared


def _assign(
    records: Iterator[_Record],
    plan: Sequence[_Window],
    columns: Sequence[str],
    origin_us: int,
    lonlat: bool,
    reserved: int,
) -> _Cut:
    """Check every row once and give it to the one window that holds its time, if any.

    ``reserved`` is the UTF-8 size of what precedes the rows in every window (the
    byte-order mark and header), so each window file stays within ``MAX_RAW_BYTES``.
    A CSV cut never exceeds it: its rows are a subset of the recording's own bytes.
    """

    ordered = sorted(range(len(plan)), key=lambda slot: plan[slot].start_us)
    starts = [plan[slot].start_us for slot in ordered]
    ends = [plan[slot].end_us for slot in ordered]
    limits = (180.0, 90.0) if lonlat else (MAX_COORDINATE_M, MAX_COORDINATE_M)
    horizon_us = MAX_HORIZON_S * MICROSECONDS
    cut = _Cut([[] for _ in plan], array("q"), array("b"), array("l"))
    numbers: dict[str, int] = {}
    forms: set[str] = set()
    early = late = outside = 0
    kept = reserved
    for number, (row, text) in enumerate(records, 1):
        if number > MAX_INPUT_SAMPLES:
            raise ValueError(f"position input has more than {MAX_INPUT_SAMPLES:,} rows")
        if len(row) != 4:
            raise ValueError(f"data row {number} has {len(row)} values; each row needs 4")
        vehicle = row[0]
        if isinstance(vehicle, int) and not isinstance(vehicle, bool):
            vehicle = str(vehicle)
        if not isinstance(vehicle, str) or not vehicle or vehicle != vehicle.strip():
            raise ValueError(f"vehicle_id on data row {number} is empty, padded or not text")
        moment = _time_us(row[1])
        if moment is None:
            raise ValueError(
                f"t_utc on data row {number} must be UTC text like 2026-01-31T08:00:00Z "
                "or epoch seconds, with at most six decimal places"
            )
        first, second = _number(row[2]), _number(row[3])
        if first is None or second is None:
            raise ValueError(
                f"{columns[2]} and {columns[3]} on data row {number} must be finite decimal numbers"
            )
        time_us = moment[0]
        forms.add(moment[1])
        early += time_us < origin_us
        late += time_us - origin_us > horizon_us
        outside += abs(first) > limits[0] or abs(second) > limits[1]
        place = bisect_right(starts, time_us) - 1
        slot = ordered[place] if place >= 0 and time_us < ends[place] else -1
        if slot >= 0:
            line = text if text is not None else _line(vehicle, row)
            kept += len(line.encode())  # UTF-8 bytes, as written, not characters.
            if kept > MAX_RAW_BYTES:
                raise ValueError(
                    f"the windows hold more than {MAX_RAW_BYTES:,} bytes of position rows as "
                    "CSV; cut fewer or shorter windows"
                )
            cut.rows[slot].append(line)
        cut.times.append(time_us)
        cut.slots.append(slot)
        cut.who.append(numbers.setdefault(vehicle, len(numbers)))
    if not cut.times:
        raise ValueError("position input has a header but no data rows")
    if len(forms) > 1:
        raise ValueError("t_utc mixes ISO text and epoch seconds; use one form in a file")
    if early:
        raise ValueError(
            f"{early:,} samples are earlier than wall_clock_start_utc, the recording origin; "
            "declare an earlier origin or remove them"
        )
    if late:
        raise ValueError(
            f"{late:,} samples are more than {MAX_HORIZON_S // 86_400} days after "
            "wall_clock_start_utc; check the origin and that t_utc is in seconds"
        )
    if outside:
        raise ValueError(
            f"{outside:,} samples have {columns[2]} or {columns[3]} outside "
            f"±{limits[0]:,.0f} and ±{limits[1]:,.0f}"
        )
    return cut


def _edge_truncated(cut: _Cut, ceiling_us: int, windows: int) -> list[int]:
    """Count per window the gap-free sample runs that continue past a window edge."""

    times, slots, who = cut.times, cut.slots, cut.who
    truncated = [0] * windows
    counted = False  # The run now open in its window is already in the count.
    for before, after in pairwise(sorted(range(len(times)), key=lambda i: (who[i], times[i]))):
        if who[before] != who[after] or times[after] - times[before] > ceiling_us:
            counted = False
            continue
        left, right = slots[before], slots[after]
        if left == right:
            continue
        if left >= 0 and not counted:
            truncated[left] += 1
        counted = right >= 0
        if counted:
            truncated[right] += 1
    return truncated


def _csv_records(raw: bytes, columns: Sequence[str]) -> tuple[str, Iterator[_Record]]:
    """Return the header text, then every data row with the exact text it was read from."""

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(
            "CSV input is not UTF-8 text; pass parquet=True for a Parquet file"
        ) from None
    held: list[str] = []

    def lines() -> Iterator[str]:
        for line in io.StringIO(text, newline=""):
            held.append(line)
            yield line

    def taken() -> str:
        record = "".join(held)
        held.clear()
        return record

    reader = csv.reader(lines(), strict=True)

    def rows() -> Iterator[_Record]:
        try:
            for row in reader:
                yield row, taken()
        except csv.Error as exc:
            raise ValueError(
                f"CSV input cannot be parsed at line {reader.line_num}: {exc}"
            ) from None

    try:
        if next(reader, None) != list(columns):
            raise _header_error(columns)
    except csv.Error as exc:
        raise ValueError(f"CSV input cannot be parsed at line {reader.line_num}: {exc}") from None
    return taken(), rows()


def _parquet_records(raw: bytes, columns: Sequence[str]) -> tuple[str, Iterator[_Record]]:
    """Check the schema as the v1 importer does, then stream rows in bounded batches."""

    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ModuleNotFoundError:
        raise ValueError(
            "Reading Parquet requires PyArrow. Install TrafficTwin with [studio]."
        ) from None
    text = (pa.types.is_string, pa.types.is_large_string)
    allowed = {
        "vehicle_id": (*text, pa.types.is_integer),
        "t_utc": (*text, pa.types.is_integer, pa.types.is_float64),
    }

    def unreadable(exc: Exception) -> ValueError:
        return ValueError(
            f"Parquet input cannot be read ({type(exc).__name__}); pass parquet=False for CSV"
        )

    try:
        parquet = pq.ParquetFile(pa.BufferReader(raw))
        schema, metadata = parquet.schema_arrow, parquet.metadata
        if list(schema.names) != list(columns):
            raise _header_error(columns)
        stamped = False
        for field in schema:
            kinds = allowed.get(field.name, (pa.types.is_integer, pa.types.is_floating))
            if (
                field.name == "t_utc"
                and pa.types.is_timestamp(field.type)
                and field.type.tz == "UTC"
            ):
                stamped = True
            elif not any(kind(field.type) for kind in kinds):
                raise ValueError(
                    f"Parquet column {field.name} has type {field.type}; use text or "
                    "whole numbers for vehicle_id, UTC text or epoch seconds for t_utc "
                    "and numbers for coordinates"
                )
        declared = sum(
            metadata.row_group(index).total_byte_size for index in range(metadata.num_row_groups)
        )
        if metadata.num_rows > MAX_INPUT_SAMPLES or declared > MAX_PARQUET_DECODED_BYTES:
            raise ValueError(
                f"Parquet input exceeds {MAX_INPUT_SAMPLES:,} rows or "
                f"{MAX_PARQUET_DECODED_BYTES:,} uncompressed bytes"
            )
    except pa.ArrowException as exc:
        raise unreadable(exc) from None

    def rows() -> Iterator[_Record]:
        try:
            for batch in parquet.iter_batches(batch_size=PARQUET_BATCH_ROWS):
                moments = batch.column(1)
                if stamped:
                    # A safe Arrow cast rejects values finer than one microsecond.
                    micros = moments.cast(pa.timestamp("us", tz="UTC"), safe=True)
                    times = [
                        format(Decimal(t) / MICROSECONDS, "f") if t is not None else None
                        for t in micros.cast(pa.int64()).to_pylist()
                    ]
                else:
                    times = moments.to_pylist()
                values = zip(
                    batch.column(0).to_pylist(),
                    times,
                    batch.column(2).to_pylist(),
                    batch.column(3).to_pylist(),
                    strict=True,
                )
                for row in values:
                    yield row, None
        except pa.ArrowException as exc:
            raise unreadable(exc) from None

    return ",".join(columns) + "\n", rows()


def _line(vehicle: str, row: Sequence[object]) -> str:
    """Write one checked Parquet row as CSV text; ``PARQUET_CONVERSION`` states the rules."""

    if any(mark in vehicle for mark in ',"\r\n'):
        vehicle = '"' + vehicle.replace('"', '""') + '"'
    moment = row[1]
    if isinstance(moment, float):
        # Adding 0.0 writes -0.0 as 0.0: the v1 Parquet import takes -0.0 as 1970,
        # but v1 CSV epoch seconds have no sign.
        moment = format(Decimal(str(moment + 0.0)), "f")
    first, second = (
        str(value) if isinstance(value, int) else repr(_number(value)) for value in row[2:4]
    )
    return f"{vehicle},{moment},{first},{second}\n"


def _utc_text(moment_us: int) -> str:
    moment = _EPOCH + timedelta(microseconds=moment_us)
    return moment.isoformat().replace("+00:00", "Z")


def _listed(lines: Sequence[int]) -> str:
    return ", ".join(str(line) for line in lines)


def _json(data: dict[str, Any]) -> bytes:
    """The indented, key-sorted form in which the CLI writes ``qa.json``."""

    return (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
