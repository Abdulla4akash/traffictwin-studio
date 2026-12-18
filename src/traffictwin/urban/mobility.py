"""Import declared urban vehicle positions as a private, gap-aware mobility trace.

An opt-in step beside ``traffictwin.env.study``. It reads bytes the caller already
holds and never opens a path, a URL or a subprocess, and it runs no tasks.

**Input.** A CSV (UTF-8) or Parquet table whose columns are exactly, in this order,
``vehicle_id,t_utc,x_m,y_m`` (``coordinates="xy"``: easting and northing in metres
of the declared EPSG) or ``vehicle_id,t_utc,lon,lat`` (``coordinates="lonlat"``:
degrees in EPSG:4326, projected here to the declared EPSG). ``t_utc`` is either
ISO-8601 UTC text ending in ``Z`` or epoch seconds, one form per file, with at
most microsecond precision. Every sample must lie in the area of use of the
declared EPSG, checked offline on the declared or projected coordinates; an
encoded trace is checked against a rectangle holding that area.

**Processing.** Times become whole microseconds after ``wall_clock_start_utc``;
a sample before the start is an error. Exact repeats of a vehicle, time and
position are dropped and counted; a repeat with another position is an error.
Each vehicle is cut wherever it is silent for longer than ``gap_ceiling_s``.
Every piece is resampled by straight-line interpolation onto the regular grid
``k * step_s`` seconds after the start. A piece that reaches no grid time is
dropped and counted. A kept original sample supplies a grid position or an
interpolation endpoint. Unused sub-step samples count as off-grid drops. A
speed flag by itself never removes data.

**Spans, not vehicles.** Each retained piece is one *span* named ``span-000001``
onwards in an order that depends only on the processed positions. No input
vehicle identifier is kept anywhere, and nothing records which spans came from
one vehicle. ``MobilityTrace`` holds a position until the next sample and holds the
last one for one step. The last grid position of a span is therefore held for
exactly ``step_s`` and no longer: nothing is present, and no task can arise,
across a silence longer than the ceiling.

**Privacy.** Positions exist only in the returned trace and in ``encode_trace``
output, which is a private artifact. The QA record and every error carry counts,
row numbers and content hashes only: no vehicle identifier, coordinate, sample
time or input row. Output positions are rounded to one millimetre.

Reading Parquet needs PyArrow and checking an EPSG code needs pyproj; both are
imported only when used. PROJ must have network access off, so a projection uses
local data only and its operation and stated accuracy are recorded in the QA.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from traffictwin.env.holdout import mobility_content_sha256
from traffictwin.env.model import MICROSECONDS, MobilityTrace
from traffictwin.env.study_plan import Digest, canonical, digest, read_record
from traffictwin.urban.spatial import count_outside_area, count_outside_degrees

if TYPE_CHECKING:
    from pyproj import CRS

__all__ = [
    "LIMITATIONS",
    "MAX_ARTIFACT_BYTES",
    "MAX_HORIZON_S",
    "MAX_INPUT_SAMPLES",
    "MAX_OUTPUT_SAMPLES",
    "MAX_PARQUET_DECODED_BYTES",
    "MAX_RAW_BYTES",
    "ImportedTrace",
    "MobilityManifest",
    "decode_trace",
    "encode_trace",
    "import_mobility",
]

MAX_RAW_BYTES = 64_000_000
"""Largest CSV or Parquet input, in bytes."""
MAX_PARQUET_DECODED_BYTES = 256_000_000
"""Largest uncompressed size a Parquet input may declare."""
MAX_INPUT_SAMPLES = 1_000_000
"""Most input rows."""
MAX_OUTPUT_SAMPLES = 300_000
"""Most grid positions in one trace, checked before any is interpolated."""
MAX_ARTIFACT_BYTES = 16_000_000
"""Largest encoded trace; the limit of ``read_record``."""
MAX_HORIZON_S = 31 * 86_400
"""Latest sample, in seconds after ``wall_clock_start_utc``."""
MAX_COORDINATE_M = 100_000_000.0
"""Largest absolute planar coordinate, in metres."""

LIMITATIONS = (
    "Positions are the declared sample of the declared fleet, not all road traffic. "
    "Grid positions between recorded samples are straight-line interpolations within "
    "the gap ceiling, not map-matched paths, in the metres of the declared EPSG. A "
    "vehicle silent for longer than the ceiling ends its span one step after its last "
    "grid position and returns as a new span, so spans are not vehicles. Speed flags "
    "are diagnostic only. Samples unused by the grid count as off-grid drops."
)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ISO = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,6}))?Z"
)
_EPOCH_SECONDS = re.compile(r"[0-9]{1,11}(?:\.[0-9]{1,6})?")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_COUNTED = (
    "input_samples",
    "kept_samples",
    "dropped_samples",
    "dropped_duplicate_samples",
    "dropped_off_grid_samples",
    "gaps",
    "speed_flags",
    "interpolated_samples",
    "vehicles",
    "projection",
)

T = TypeVar("T", bound=BaseModel)
_Text = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^\S(.*\S)?$")]
_Count = Annotated[int, Field(ge=0, le=MAX_INPUT_SAMPLES)]
_Span = tuple[int, tuple[float, ...], tuple[float, ...]]
"""First grid step, then one easting and one northing in metres for each step."""


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", allow_inf_nan=False)


class MobilityManifest(_Strict):
    """What the owner of a position file declares about it. Nothing is inferred.

    ``penetration`` is the share of ``fleet_population`` that the file samples, or
    ``"unknown"``. ``wall_clock_start_utc`` is time zero of the trace, written as
    ``2026-01-31T08:00:00Z``. ``gap_ceiling_s`` is the longest silence that is
    still interpolated. ``epsg`` is the planar CRS of every output position: it
    must be projected, with one easting and one northing axis in metres.
    """

    format: Literal["traffictwin.mobility.v1"] = "traffictwin.mobility.v1"
    source_class: Literal["observed", "simulated", "synthetic"]
    fleet_population: _Text
    penetration: Annotated[float, Field(gt=0, le=1)] | Literal["unknown"]
    terms_reference: _Text
    wall_clock_start_utc: str
    gap_ceiling_s: int = Field(ge=1, le=86_400)
    speed_flag_mps: float = Field(gt=0, le=1000)
    step_s: int = Field(ge=1, le=3600)
    epsg: int = Field(ge=1024, le=32767)
    coordinates: Literal["xy", "lonlat"]

    @field_validator("wall_clock_start_utc")
    @classmethod
    def _canonical_start(cls, value: str) -> str:
        moment = _iso_us(value)
        if moment is None or moment < 0 or len(value) != 20:
            raise ValueError(
                "write the start as UTC whole seconds from 1970, like 2026-01-31T08:00:00Z"
            )
        return value

    @model_validator(mode="after")
    def _planar_metres(self) -> Self:
        if self.step_s > self.gap_ceiling_s:
            raise ValueError("step_s must not exceed gap_ceiling_s")
        _metric_crs(self.epsg)
        return self


@dataclass(frozen=True)
class ImportedTrace:
    """A processed trace with the declaration, QA counts and input hash that bind it.

    ``qa`` holds counts and content hashes only. ``source_sha256`` is the SHA-256
    of the input file bytes.
    """

    trace: MobilityTrace
    manifest: MobilityManifest
    qa: dict[str, Any]
    source_sha256: str


class _Projection(_Strict):
    source_crs: Literal["EPSG:4326"]
    target_crs: str = Field(pattern=r"^EPSG:[0-9]{4,5}$")
    operation: str = Field(min_length=1, max_length=300)
    accuracy_m: float | None = Field(ge=0)
    proj_version: str = Field(min_length=1, max_length=40)


class _Qa(_Strict):
    format: Literal["traffictwin.mobility.qa.v1"]
    input_samples: _Count
    kept_samples: _Count
    dropped_samples: _Count
    dropped_duplicate_samples: _Count
    dropped_off_grid_samples: _Count
    gaps: _Count
    speed_flags: _Count
    output_samples: _Count
    interpolated_samples: _Count
    vehicles: _Count
    spans: _Count
    source_sha256: Digest
    manifest_sha256: Digest
    trace_sha256: Digest
    execution_trace_sha256: Digest
    projection: _Projection | None
    limitations: str

    @model_validator(mode="after")
    def _balanced(self) -> Self:
        unique = self.kept_samples + self.dropped_off_grid_samples
        if not (
            self.input_samples == self.kept_samples + self.dropped_samples
            and self.dropped_samples
            == self.dropped_duplicate_samples + self.dropped_off_grid_samples
            and self.output_samples - self.interpolated_samples <= self.kept_samples
            and 1 <= self.spans <= min(self.output_samples, self.kept_samples)
            and 1 <= self.vehicles <= unique
            and self.spans <= self.vehicles + self.gaps
            and self.gaps + self.speed_flags <= unique - self.vehicles
            and 0 <= self.interpolated_samples <= self.output_samples <= MAX_OUTPUT_SAMPLES
        ):
            raise ValueError("sample counts do not balance")
        return self


class _Artifact(_Strict):
    format: Literal["traffictwin.mobility.trace.v1"]
    manifest: MobilityManifest
    source_sha256: Digest
    qa: _Qa
    spans: tuple[_Span, ...] = Field(min_length=1, max_length=MAX_OUTPUT_SAMPLES)
    artifact_sha256: Digest


def import_mobility(
    raw: bytes, manifest: MobilityManifest, *, parquet: bool = False
) -> ImportedTrace:
    """Validate and resample one position file under its manifest.

    Raises ``ValueError`` for any input that is not exactly as declared. The QA
    record satisfies ``input_samples == kept_samples + dropped_samples`` and
    ``output_samples`` equals the number of positions in the trace.
    """

    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_RAW_BYTES:
        raise ValueError(f"position input must be 1 to {MAX_RAW_BYTES:,} bytes")
    manifest = _checked(manifest)
    lonlat = manifest.coordinates == "lonlat"
    header = ["vehicle_id", "t_utc", *(("lon", "lat") if lonlat else ("x_m", "y_m"))]
    limits = (180.0, 90.0) if lonlat else (MAX_COORDINATE_M, MAX_COORDINATE_M)
    start_us = _iso_us(manifest.wall_clock_start_utc) or 0
    horizon_us = MAX_HORIZON_S * MICROSECONDS

    vehicles: list[str] = []
    times: list[int] = []
    firsts: list[float] = []
    seconds: list[float] = []
    forms: set[str] = set()
    early = late = outside = 0
    rows = _parquet_rows(raw, header) if parquet else _csv_rows(raw, header)
    for number, row in enumerate(rows, 1):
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
                f"{header[2]} and {header[3]} on data row {number} must be finite decimal numbers"
            )
        forms.add(moment[1])
        early += moment[0] < start_us
        late += moment[0] - start_us > horizon_us
        outside += abs(first) > limits[0] or abs(second) > limits[1]
        vehicles.append(vehicle)
        times.append(moment[0] - start_us)
        firsts.append(first)
        seconds.append(second)
    if not vehicles:
        raise ValueError("position input has a header but no data rows")
    if len(forms) > 1:
        raise ValueError("t_utc mixes ISO text and epoch seconds; use one form in a file")
    if early:
        raise ValueError(
            f"{early:,} samples are earlier than wall_clock_start_utc; declare an earlier "
            "start or remove them"
        )
    if late:
        raise ValueError(
            f"{late:,} samples are more than {MAX_HORIZON_S // 86_400} days after "
            "wall_clock_start_utc; check the start and that t_utc is in seconds"
        )
    if outside:
        raise ValueError(
            f"{outside:,} samples have {header[2]} or {header[3]} outside "
            f"±{limits[0]:,.0f} and ±{limits[1]:,.0f}"
        )

    tracks: dict[str, dict[int, int]] = {}
    duplicates = conflicts = 0
    for index, (vehicle, time_us) in enumerate(zip(vehicles, times, strict=True)):
        earlier = tracks.setdefault(vehicle, {}).setdefault(time_us, index)
        if earlier != index:
            same = (firsts[earlier], seconds[earlier]) == (firsts[index], seconds[index])
            duplicates += same
            conflicts += not same
    if conflicts:
        raise ValueError(
            f"{conflicts:,} samples repeat a vehicle and time with a different position; "
            "resolve them before import"
        )
    projection = None
    xs, ys = firsts, seconds
    if lonlat:
        xs, ys, projection = _project(firsts, seconds, manifest.epsg)
    else:
        _require_local_proj()
        outside = count_outside_area(manifest.epsg, firsts, seconds)
        if outside:
            raise ValueError(
                f"{outside:,} samples lie outside the area of use of EPSG:{manifest.epsg}; "
                "check the declared EPSG and that the columns are easting then northing"
            )

    step_us = manifest.step_s * MICROSECONDS
    ceiling_us = manifest.gap_ceiling_s * MICROSECONDS
    spans: list[_Span] = []
    gaps = flags = kept = off_grid = output = interpolated = 0
    for samples in tracks.values():
        track = sorted((time_us, xs[index], ys[index]) for time_us, index in samples.items())
        begin = 0
        for end in range(1, len(track) + 1):
            if end < len(track):
                (t0, x0, y0), (t1, x1, y1) = track[end - 1], track[end]
                if t1 - t0 <= ceiling_us:
                    metres = math.hypot(x1 - x0, y1 - y0)
                    flags += metres * MICROSECONDS > manifest.speed_flag_mps * (t1 - t0)
                    continue
                gaps += 1
            piece, begin = track[begin:end], end
            first_step, last_step = -(-piece[0][0] // step_us), piece[-1][0] // step_us
            if last_step < first_step:
                off_grid += len(piece)
                continue
            output += last_step - first_step + 1
            if output > MAX_OUTPUT_SAMPLES:
                raise ValueError(
                    f"the regular grid would hold more than {MAX_OUTPUT_SAMPLES:,} positions; "
                    "use a larger step_s, a smaller gap_ceiling_s or a shorter extract"
                )
            span, made, used = _resample(piece, first_step, last_step, step_us)
            kept += used
            off_grid += len(piece) - used
            spans.append(span)
            interpolated += made
    if not spans:
        raise ValueError(
            "no sample falls on the declared grid; check step_s and wall_clock_start_utc"
        )
    counted = {
        "input_samples": len(vehicles),
        "kept_samples": kept,
        "dropped_samples": duplicates + off_grid,
        "dropped_duplicate_samples": duplicates,
        "dropped_off_grid_samples": off_grid,
        "gaps": gaps,
        "speed_flags": flags,
        "interpolated_samples": interpolated,
        "vehicles": len(tracks),
        "projection": projection,
    }
    return _assemble(manifest, hashlib.sha256(raw).hexdigest(), spans, counted)


def encode_trace(item: ImportedTrace) -> bytes:
    """Return the private, portable JSON form of an imported trace.

    The bytes hold the positions and are not for publication. Their last member,
    ``artifact_sha256``, is the SHA-256 of the canonical JSON of all the others.
    ``item`` is validated again: the positions, the manifest and every QA value
    that follows from them must be unchanged since import or decoding. The sample
    counts that only the import can know must still balance.
    """

    try:
        trace = item.trace
        spans = [
            (trace.times_us[name][0] // trace.step_us, trace.xs_m[name], trace.ys_m[name])
            for name in trace.vehicles
        ]
        counted = {key: item.qa[key] for key in _COUNTED}
        checked = _assemble(item.manifest, item.source_sha256, spans, counted)
    except (AttributeError, KeyError, TypeError):
        checked = None
    if checked is None or checked != item:
        raise ValueError(
            "this is not an unchanged imported trace; import or decode it again before encoding"
        )
    return _serialise(checked)


def decode_trace(raw: bytes) -> ImportedTrace:
    """Read ``encode_trace`` output, accepting only bytes that it could have written.

    The fingerprint, every position and the manifest are checked again, the
    content hashes are recomputed from the positions and the sample counts must
    balance. Any other input raises ``ValueError`` without quoting a value from it.
    The fingerprint detects accidental change; it does not prove who wrote the file.
    """

    if not isinstance(raw, bytes) or len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError(f"a trace artifact is at most {MAX_ARTIFACT_BYTES:,} bytes")
    record = _read(_Artifact, raw, "trace artifact")
    body = record.model_dump(mode="json", exclude={"artifact_sha256"})
    if digest(body) != record.artifact_sha256:
        raise ValueError("trace artifact fingerprint mismatch; it was changed after export")
    item = _assemble(record.manifest, record.source_sha256, record.spans, body["qa"])
    if item.qa != body["qa"]:
        raise ValueError("trace artifact QA does not describe its manifest and positions")
    if _serialise(item) != raw:
        raise ValueError("trace artifact is not in canonical form; export it again")
    return item


def _serialise(item: ImportedTrace) -> bytes:
    trace = item.trace
    step_us = trace.step_us
    payload = {
        "format": "traffictwin.mobility.trace.v1",
        "manifest": item.manifest.model_dump(mode="json"),
        "source_sha256": item.source_sha256,
        "qa": item.qa,
        "spans": [
            (trace.times_us[name][0] // step_us, trace.xs_m[name], trace.ys_m[name])
            for name in trace.vehicles
        ],
    }
    raw = canonical({**payload, "artifact_sha256": digest(payload)})
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError(f"the encoded trace exceeds {MAX_ARTIFACT_BYTES:,} bytes")
    return raw


def _assemble(
    manifest: MobilityManifest,
    source_sha256: str,
    spans: Sequence[_Span],
    counted: Mapping[str, Any],
) -> ImportedTrace:
    """Check every span, name the spans by content and derive the rest of the QA."""

    manifest = _checked(manifest)
    last_step = MAX_HORIZON_S // manifest.step_s
    total = 0
    for first, xs, ys in spans:
        total += len(xs)
        if not xs or len(xs) != len(ys) or not 0 <= first <= last_step - len(xs) + 1:
            raise ValueError("a span is empty, uneven or outside the trace horizon")
        if not all(
            isinstance(value, float) and abs(value) <= MAX_COORDINATE_M and round(value, 3) == value
            for value in (*xs, *ys)
        ):
            raise ValueError("positions must be finite metres rounded to one millimetre")
    if not 1 <= total <= MAX_OUTPUT_SAMPLES:
        raise ValueError(f"a trace holds 1 to {MAX_OUTPUT_SAMPLES:,} positions")
    # Grid positions interpolate accepted samples, so only the convex projected
    # envelope of the area of use is checked here. It still refuses a decoded or
    # edited trace whose positions belong to another CRS or have swapped axes.
    _require_local_proj()
    outside = count_outside_area(
        manifest.epsg,
        [x for _, xs, _ in spans for x in xs],
        [y for _, _, ys in spans for y in ys],
        envelope_only=True,
    )
    if outside:
        raise ValueError(
            f"{outside:,} positions lie outside the area of use of EPSG:{manifest.epsg}"
        )
    step_us = manifest.step_s * MICROSECONDS
    named = {f"span-{number:06d}": span for number, span in enumerate(sorted(spans), 1)}
    trace = MobilityTrace(
        source=f"urban_{manifest.source_class}",
        step_us=step_us,
        times_us={
            name: tuple(step * step_us for step in range(first, first + len(xs)))
            for name, (first, xs, _) in named.items()
        },
        xs_m={name: xs for name, (_, xs, _) in named.items()},
        ys_m={name: ys for name, (_, _, ys) in named.items()},
    )
    projection = counted.get("projection")
    if (projection is None) != (manifest.coordinates == "xy") or (
        isinstance(projection, Mapping) and projection.get("target_crs") != f"EPSG:{manifest.epsg}"
    ):
        raise ValueError("the QA projection does not match the declared coordinates and EPSG")
    try:
        encoded = canonical(
            {
                **counted,
                "format": "traffictwin.mobility.qa.v1",
                "output_samples": total,
                "spans": len(named),
                "source_sha256": source_sha256,
                "manifest_sha256": digest(manifest.model_dump(mode="json")),
                "trace_sha256": mobility_content_sha256(trace),
                "execution_trace_sha256": trace.fingerprint(),
                "limitations": LIMITATIONS,
            }
        )
    except TypeError:
        raise ValueError("the QA record holds a value that is not plain JSON") from None
    qa = _read(_Qa, encoded, "QA record").model_dump(mode="json")
    return ImportedTrace(trace=trace, manifest=manifest, qa=qa, source_sha256=source_sha256)


def _resample(
    piece: Sequence[tuple[int, float, float]], first_step: int, last_step: int, step_us: int
) -> tuple[_Span, int, int]:
    """Interpolate one gap-free piece at each grid time it covers.

    Return the span, interpolation count and number of contributing raw samples.
    """

    xs: list[float] = []
    ys: list[float] = []
    made = cursor = 0
    used = bytearray(len(piece))
    for step in range(first_step, last_step + 1):
        time_us = step * step_us
        while cursor + 1 < len(piece) and piece[cursor + 1][0] <= time_us:
            cursor += 1
        used[cursor] = 1
        t0, x_m, y_m = piece[cursor]
        if t0 != time_us:
            used[cursor + 1] = 1
            t1, x1, y1 = piece[cursor + 1]
            share = (time_us - t0) / (t1 - t0)
            x_m, y_m = x_m + share * (x1 - x_m), y_m + share * (y1 - y_m)
            made += 1
        # Adding 0.0 turns -0.0 into 0.0 so equal positions have one written form.
        xs.append(round(x_m, 3) + 0.0)
        ys.append(round(y_m, 3) + 0.0)
    return (first_step, tuple(xs), tuple(ys)), made, sum(used)


def _iso_us(text: str) -> int | None:
    """Return microseconds since 1970 for strict ISO-8601 UTC text, else ``None``."""

    match = _ISO.fullmatch(text)
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    fraction = int((match.group(7) or "").ljust(6, "0"))
    try:
        moment = datetime(year, month, day, hour, minute, second, fraction, tzinfo=UTC)
    except ValueError:
        return None
    return (moment - _EPOCH) // timedelta(microseconds=1)


def _time_us(value: object) -> tuple[int, str] | None:
    """Return microseconds since 1970 and the form used, or ``None`` when invalid."""

    if isinstance(value, str):
        moment = _iso_us(value)
        if moment is not None:
            return moment, "iso"
        if _EPOCH_SECONDS.fullmatch(value):
            return int(Decimal(value) * MICROSECONDS), "epoch"
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < 1e11:
        return None
    # Float32 loses minutes at current epochs. Float64 seconds must express
    # a whole number of microseconds in their shortest decimal representation.
    scaled = Decimal(str(value)) * MICROSECONDS
    return (int(scaled), "epoch") if scaled == int(scaled) else None


def _number(value: object) -> float | None:
    """Return a finite float for a plain decimal number, or ``None`` when invalid."""

    if isinstance(value, str):
        if not _DECIMAL.fullmatch(value):
            return None
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _header_error(header: Sequence[str]) -> ValueError:
    # The first line of a file without a header is a data row, so it is never quoted.
    return ValueError(
        f"columns must be exactly {','.join(header)} in that order, as the manifest "
        "coordinates declare"
    )


def _csv_rows(raw: bytes, header: Sequence[str]) -> Iterator[Sequence[object]]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(
            "CSV input is not UTF-8 text; pass parquet=True for a Parquet file"
        ) from None
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        if next(reader, None) != list(header):
            raise _header_error(header)
        yield from reader
    except csv.Error as exc:
        raise ValueError(f"CSV input cannot be parsed at line {reader.line_num}: {exc}") from None


def _parquet_rows(raw: bytes, header: Sequence[str]) -> Iterable[Sequence[object]]:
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
    try:
        parquet = pq.ParquetFile(pa.BufferReader(raw))
        schema, metadata = parquet.schema_arrow, parquet.metadata
        if list(schema.names) != list(header):
            raise _header_error(header)
        for field in schema:
            kinds = allowed.get(field.name, (pa.types.is_integer, pa.types.is_floating))
            if (
                field.name == "t_utc"
                and pa.types.is_timestamp(field.type)
                and field.type.tz == "UTC"
            ):
                continue
            if not any(kind(field.type) for kind in kinds):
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
        table = parquet.read()
        timestamps = table.column("t_utc")
        if pa.types.is_timestamp(timestamps.type):
            # A safe Arrow cast rejects values finer than one microsecond.
            micros = timestamps.cast(pa.timestamp("us", tz="UTC"), safe=True).cast(pa.int64())
            times = [
                format(Decimal(t) / MICROSECONDS, "f") if t is not None else None
                for t in micros.to_pylist()
            ]
            columns = [
                table.column("vehicle_id").to_pylist(),
                times,
                *(table.column(name).to_pylist() for name in header[2:]),
            ]
        else:
            columns = [table.column(name).to_pylist() for name in header]
    except pa.ArrowException as exc:
        raise ValueError(
            f"Parquet input cannot be read ({type(exc).__name__}); pass parquet=False for CSV"
        ) from None
    return zip(*columns, strict=True)


def _metric_crs(epsg: int) -> CRS:
    """Return the CRS when it is projected with one east and one north metre axis."""

    try:
        from pyproj import CRS
        from pyproj.exceptions import CRSError
    except ModuleNotFoundError:
        raise ValueError(
            "Checking an EPSG code requires pyproj. Install TrafficTwin with [studio]."
        ) from None
    try:
        crs = CRS.from_epsg(epsg)
    except CRSError:
        raise ValueError(f"EPSG:{epsg} is not a known coordinate reference system") from None
    axes = crs.axis_info
    operation = crs.coordinate_operation
    if (
        not crs.is_projected
        or operation is None
        or len(axes) != 2
        or {axis.direction for axis in axes} != {"east", "north"}
        or any(axis.unit_name != "metre" for axis in axes)
    ):
        raise ValueError(
            f"EPSG:{epsg} is not a projected CRS with one easting and one northing axis "
            "in metres; use a national grid such as 27700 or a UTM zone"
        )
    if "Pseudo Mercator" in operation.method_name:
        raise ValueError(
            f"EPSG:{epsg} is a web-map projection whose metres are not ground metres; "
            "use a national grid such as 27700 or a UTM zone"
        )
    return crs


def _require_local_proj() -> None:
    """Refuse before any transformation when PROJ may fetch data over the network."""

    # pyproj re-exports this function without declaring it in its type stubs.
    from pyproj.network import is_network_enabled  # type: ignore[attr-defined, unused-ignore]

    if is_network_enabled():
        raise ValueError(
            "PROJ network access is on; set PROJ_NETWORK=OFF so that positions are "
            "projected with local data only"
        )


def _project(
    lons: Sequence[float], lats: Sequence[float], epsg: int
) -> tuple[list[float], list[float], dict[str, Any]]:
    """Project EPSG:4326 degrees to the declared CRS with one recorded local operation."""

    import pyproj
    from pyproj.exceptions import ProjError
    from pyproj.transformer import AreaOfInterest, TransformerGroup

    _require_local_proj()
    target = _metric_crs(epsg)
    area = target.area_of_use
    outside = count_outside_degrees(None if area is None else area.bounds, lons, lats)
    if outside:
        raise ValueError(
            f"{outside:,} samples lie outside the area of use of EPSG:{epsg}; check "
            "the declared EPSG and that the columns are lon then lat"
        )
    try:
        with warnings.catch_warnings():
            # A missing optional grid is reported through the recorded operation instead.
            warnings.simplefilter("ignore")
            group = TransformerGroup(
                pyproj.CRS.from_epsg(4326),
                target,
                always_xy=True,
                allow_ballpark=False,
                area_of_interest=AreaOfInterest(min(lons), min(lats), max(lons), max(lats)),
            )
        transformer = group.transformers[0]
        xs, ys = transformer.transform(list(lons), list(lats), errcheck=True)
    except (ProjError, IndexError):
        raise ValueError(
            f"lon and lat cannot be projected to EPSG:{epsg} with the local PROJ data"
        ) from None
    if not all(math.isfinite(v) and abs(v) <= MAX_COORDINATE_M for v in (*xs, *ys)):
        raise ValueError(f"projection to EPSG:{epsg} gave positions that are not usable metres")
    return (
        list(xs),
        list(ys),
        {
            "source_crs": "EPSG:4326",
            "target_crs": f"EPSG:{epsg}",
            "operation": transformer.description[:300],
            "accuracy_m": float(transformer.accuracy) if transformer.accuracy >= 0 else None,
            "proj_version": pyproj.proj_version_str,
        },
    )


def _checked(manifest: MobilityManifest) -> MobilityManifest:
    if not isinstance(manifest, MobilityManifest):
        raise ValueError("manifest must be a MobilityManifest")
    return _read(MobilityManifest, canonical(manifest.model_dump(mode="json")), "manifest")


def _read(model: type[T], raw: bytes, what: str) -> T:
    """``read_record`` with errors that name fields and never quote input values."""

    try:
        return read_record(model, raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or what}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)[:5]
        )
        raise ValueError(
            f"{what} is not valid ({exc.error_count()} problems): {problems}"
        ) from None
    except UnicodeDecodeError:
        raise ValueError(f"{what} is not UTF-8 text") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{what} is not JSON: {exc.msg} at character {exc.pos}") from None
    except ValueError as exc:
        # Size, nesting depth, a repeated member name or a non-finite number.
        raise ValueError(f"{what} cannot be read: {exc}") from None
