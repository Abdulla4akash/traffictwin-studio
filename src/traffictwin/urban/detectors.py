"""Descriptive fit of simulated mobility against a measured traffic-detector table.

Virtual gates are placed at the declared detector locations, simulated crossings are
counted per time bin, scaled by a declared penetration ratio and compared with the
measured counts and speeds. The result is a descriptive comparison only: it makes no
claim that the simulation is valid, calibrated or fit for any purpose, and it applies
no pass/fail threshold.

Observation table (UTF-8 CSV, header in exactly this order)::

    detector_id,x_m,y_m,heading_deg,bin_start_utc,bin_s,count_veh,mean_speed_mps,quality,split

* ``x_m``/``y_m``: detector position in metres, in the same projected CRS (``epsg``)
  as the trace.
* ``heading_deg``: degrees clockwise from grid north, ``0 <= h < 360``. It is the
  normal of a straight detection line of length ``gate_width_m`` centred on the
  detector, and only crossings travelling in that direction are counted. Blank means
  an undirected detector, modelled as a disc of diameter ``gate_width_m`` centred on
  the detector; every entry into the disc counts once.
* ``bin_start_utc``: ``YYYY-MM-DDTHH:MM:SSZ``. Bins are half-open ``[start, start+bin_s)``.
* ``bin_s``: one bin width in whole seconds for the entire table.
* ``count_veh``: non-negative integer vehicles in the bin; blank unless quality is good.
* ``mean_speed_mps``: time-mean spot speed of counted vehicles in m/s; optional for
  good rows with a positive count, otherwise blank.
* ``quality``: one of :data:`QUALITY_CODES`. Only ``good`` rows are compared.
* ``split``: ``fit`` or ``check``, constant per detector. ``check`` is held out.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any, Final, Literal

from traffictwin.env.model import MICROSECONDS, MobilityTrace

__all__ = [
    "COLUMNS",
    "QUALITY_CODES",
    "SIMULATED_SOURCE_CLASSES",
    "SPLITS",
    "detector_fit",
]

COLUMNS: Final = (
    "detector_id",
    "x_m",
    "y_m",
    "heading_deg",
    "bin_start_utc",
    "bin_s",
    "count_veh",
    "mean_speed_mps",
    "quality",
    "split",
)
QUALITY_CODES: Final[Mapping[str, str]] = {
    "good": "measured and usable; the only quality compared",
    "missing": "provider reports no measurement; count and speed must be blank",
    "suspect": "provider flags the measurement as unreliable; count and speed must be blank",
    "imputed": "provider filled the value; count and speed must be blank",
}
SPLITS: Final = ("fit", "check")
SIMULATED_SOURCE_CLASSES: Final = ("simulated", "synthetic")
EVIDENCE: Final = "DESCRIPTIVE_FIT"
METHOD: Final = (
    "urban.detector_fit v1: linear crossing detection of consecutive trace samples one "
    "step apart against virtual gates at declared detector positions; half-open crossing "
    "rule; simulated count estimate = crossings / penetration; signed errors are "
    "simulated minus observed; GEH on hourly-equivalent flows; one-bin lag diagnostic "
    "without shifting; descriptive only, no thresholds"
)

MAX_OBSERVATION_BYTES: Final = 20_000_000
MAX_OBSERVATION_ROWS: Final = 200_000
MAX_DETECTORS: Final = 2_000
MAX_BINS: Final = 10_000
MAX_GRID_CELLS: Final = 200_000
MAX_DURATION_S: Final = 31 * 86_400
MAX_BIN_S: Final = 86_400
MAX_GATE_WIDTH_M: Final = 1_000.0
MAX_PENETRATION: Final = 100.0
MAX_ABS_COORDINATE_M: Final = 1e8
MAX_SPEED_MPS: Final = 150.0
MAX_COUNT_VEH: Final = 1_000_000
MAX_SEGMENT_GATE_CHECKS: Final = 20_000_000

_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_INT = re.compile(r"\d{1,9}")
_ABSENT: Final = "absent"


@dataclass(frozen=True)
class _Gate:
    detector_id: str
    x_m: float
    y_m: float
    heading_deg: float | None
    split: str


@dataclass(frozen=True)
class _Observation:
    quality: str
    count_veh: int | None
    mean_speed_mps: float | None


def _utc_seconds(text: str, what: str) -> int:
    if not _UTC.fullmatch(text):
        raise ValueError(f"{what} must look like YYYY-MM-DDTHH:MM:SSZ (UTC)")
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise ValueError(f"{what} is not a valid UTC date and time") from None
    return int((moment - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds())


def _utc_text(seconds: int) -> str:
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        raise ValueError("Observation window is outside the supported calendar") from None


def _number(value: object, name: str, low: float, high: float, *, low_open: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number > high or number < low or (low_open and number == low):
        bracket = "(" if low_open else "["
        raise ValueError(f"{name} must be in {bracket}{low}, {high}]")
    return number


def _cell_float(text: str, what: str, low: float, high: float) -> float:
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{what} is not a number") from None
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{what} must be a finite number in [{low}, {high}]")
    return value


def _check_epsg(epsg: object) -> int:
    if isinstance(epsg, bool) or not isinstance(epsg, int) or not 1024 <= epsg <= 32767:
        raise ValueError("epsg must be an integer EPSG code between 1024 and 32767")
    try:
        import pyproj  # noqa: PLC0415 - studio dependency, imported only when needed
    except ImportError:
        raise ValueError("verifying the EPSG code needs pyproj (the studio extra)") from None
    try:
        crs = pyproj.CRS.from_epsg(epsg)
    except pyproj.exceptions.CRSError:
        raise ValueError(f"EPSG:{epsg} is not a known coordinate reference system") from None
    units = {axis.unit_name for axis in crs.axis_info}
    if not crs.is_projected or units != {"metre"}:
        raise ValueError(f"EPSG:{epsg} must be a projected CRS with metre axes")
    return epsg


def _parse_observations(
    observations: bytes,
) -> tuple[dict[str, _Gate], dict[tuple[str, int], _Observation], int]:
    """Return gates, observations keyed by (detector, bin start epoch s) and the bin width."""

    if not isinstance(observations, bytes):
        raise ValueError("observations must be bytes")
    if not observations:
        raise ValueError("observations are empty")
    if len(observations) > MAX_OBSERVATION_BYTES:
        raise ValueError(f"observations exceed {MAX_OBSERVATION_BYTES} bytes")
    try:
        text = observations.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("observations must be UTF-8 text") from None
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
        if header is None or tuple(header) != COLUMNS:
            raise ValueError("observation header must be exactly: " + ",".join(COLUMNS))
        gates: dict[str, _Gate] = {}
        table: dict[tuple[str, int], _Observation] = {}
        bin_widths: set[int] = set()
        for line, row in enumerate(reader, start=2):
            if line - 1 > MAX_OBSERVATION_ROWS:
                raise ValueError(f"observations exceed {MAX_OBSERVATION_ROWS} rows")
            if len(row) != len(COLUMNS):
                raise ValueError(f"observation line {line} has {len(row)} fields, expected 10")
            cell = dict(zip(COLUMNS, (value.strip() for value in row), strict=True))
            gate, start_s, bin_s, observation = _parse_row(cell, line)
            bin_widths.add(bin_s)
            if len(bin_widths) > 1:
                raise ValueError(f"observation line {line}: the table must use one bin_s")
            known = gates.get(gate.detector_id)
            if known is None:
                if len(gates) >= MAX_DETECTORS:
                    raise ValueError(f"observations name more than {MAX_DETECTORS} detectors")
                gates[gate.detector_id] = gate
            elif known != gate:
                raise ValueError(
                    f"observation line {line}: position, heading and split must be "
                    "constant for each detector"
                )
            key = (gate.detector_id, start_s)
            if key in table:
                raise ValueError(f"observation line {line} repeats a detector and bin")
            table[key] = observation
    except csv.Error:
        raise ValueError("observations are not well-formed CSV") from None
    if not table:
        raise ValueError("observations have no data rows")
    return gates, table, bin_widths.pop()


def _parse_row(cell: Mapping[str, str], line: int) -> tuple[_Gate, int, int, _Observation]:
    what = f"observation line {line}"
    if not _ID.fullmatch(cell["detector_id"]):
        raise ValueError(f"{what}: detector_id must be 1-64 of A-Z a-z 0-9 _ . : -")
    x_m = _cell_float(cell["x_m"], f"{what}: x_m", -MAX_ABS_COORDINATE_M, MAX_ABS_COORDINATE_M)
    y_m = _cell_float(cell["y_m"], f"{what}: y_m", -MAX_ABS_COORDINATE_M, MAX_ABS_COORDINATE_M)
    heading: float | None = None
    if cell["heading_deg"]:
        heading = _cell_float(cell["heading_deg"], f"{what}: heading_deg", 0.0, 360.0)
        if heading == 360.0:
            raise ValueError(f"{what}: heading_deg must be below 360")
    start_s = _utc_seconds(cell["bin_start_utc"], f"{what}: bin_start_utc")
    if not _INT.fullmatch(cell["bin_s"]) or not 1 <= int(cell["bin_s"]) <= MAX_BIN_S:
        raise ValueError(f"{what}: bin_s must be a whole number of seconds in [1, {MAX_BIN_S}]")
    quality = cell["quality"]
    if quality not in QUALITY_CODES:
        raise ValueError(f"{what}: quality must be one of {', '.join(QUALITY_CODES)}")
    split = cell["split"]
    if split not in SPLITS:
        raise ValueError(f"{what}: split must be fit or check")
    count: int | None = None
    speed: float | None = None
    if quality == "good":
        if not _INT.fullmatch(cell["count_veh"]) or int(cell["count_veh"]) > MAX_COUNT_VEH:
            raise ValueError(f"{what}: good rows need a whole count_veh in [0, {MAX_COUNT_VEH}]")
        count = int(cell["count_veh"])
        if cell["mean_speed_mps"]:
            if count == 0:
                raise ValueError(f"{what}: mean_speed_mps must be blank when count_veh is 0")
            speed = _cell_float(
                cell["mean_speed_mps"], f"{what}: mean_speed_mps", 0.0, MAX_SPEED_MPS
            )
    elif cell["count_veh"] or cell["mean_speed_mps"]:
        raise ValueError(f"{what}: count_veh and mean_speed_mps must be blank unless good")
    gate = _Gate(cell["detector_id"], x_m, y_m, heading, split)
    return gate, start_s, int(cell["bin_s"]), _Observation(quality, count, speed)


def _segments(trace: MobilityTrace) -> int:
    return sum(len(times) - 1 for times in trace.times_us.values())


def _covered_bins(trace: MobilityTrace, bin_us: int, bins: int) -> list[bool]:
    """Require a continuous union of actual sample segments across the entire bin.

    The simulator's final one-step hold cannot support an interpolated crossing.
    This checks temporal support in the fleet, not detector catchment or completeness.
    """
    spans: list[tuple[int, int]] = []
    for times in trace.times_us.values():
        start = previous = times[0]
        for t in times[1:]:
            if t - previous != trace.step_us:
                if previous > start:
                    spans.append((start, previous))
                start = t
            previous = t
        if previous > start:
            spans.append((start, previous))
    covered = [False] * bins
    left = right = 0
    for start, end in sorted(spans):
        if start > right:
            left = start
        # Each complete bin is marked at most once as the union extends.
        first = max(0, (left + bin_us - 1) // bin_us, right // bin_us)
        for index in range(first, min(bins, end // bin_us)):
            covered[index] = True
        right = max(right, end)
    return covered


def _crossings(
    trace: MobilityTrace,
    gates: Sequence[_Gate],
    *,
    half_width_m: float,
    bin_us: int,
    bins: int,
) -> dict[str, list[list[float]]]:
    """Return, per detector and bin, the speeds (m/s) of the simulated crossings."""

    found: dict[str, list[list[float]]] = {
        gate.detector_id: [[] for _ in range(bins)] for gate in gates
    }
    window_us = bin_us * bins
    for vehicle in trace.vehicles:
        times = trace.times_us[vehicle]
        xs = trace.xs_m[vehicle]
        ys = trace.ys_m[vehicle]
        if len(times) < 2:
            continue
        low_x, high_x, low_y, high_y = min(xs), max(xs), min(ys), max(ys)
        for gate in gates:
            if (
                gate.x_m + half_width_m < low_x
                or gate.x_m - half_width_m > high_x
                or gate.y_m + half_width_m < low_y
                or gate.y_m - half_width_m > high_y
            ):
                continue
            speeds = found[gate.detector_id]
            for index in range(len(times) - 1):
                start_us, end_us = times[index], times[index + 1]
                if end_us - start_us != trace.step_us or start_us >= window_us:
                    continue  # only consecutive samples of one continuous span
                when = _gate_crossing(
                    gate, half_width_m, xs[index], ys[index], xs[index + 1], ys[index + 1]
                )
                if when is None:
                    continue
                crossing_us = start_us + when * (end_us - start_us)
                if not 0 <= crossing_us < window_us:
                    continue
                length_m = math.hypot(xs[index + 1] - xs[index], ys[index + 1] - ys[index])
                speed = length_m * MICROSECONDS / (end_us - start_us)
                speeds[math.floor(crossing_us / bin_us)].append(speed)
    return found


def _gate_crossing(
    gate: _Gate, half_m: float, ax: float, ay: float, bx: float, by: float
) -> Fraction | float | None:
    """Return the fraction ``0 < u <= 1`` of the segment at which it enters the gate."""

    if gate.heading_deg is None:
        dx, dy = bx - ax, by - ay
        rx, ry = ax - gate.x_m, ay - gate.y_m
        outside = rx * rx + ry * ry - half_m * half_m
        a = dx * dx + dy * dy
        if outside <= 0 or a == 0:
            return None  # starts inside or on the disc, or does not move
        b = 2 * (rx * dx + ry * dy)
        discriminant = b * b - 4 * a * outside
        if discriminant < 0:
            return None
        u = (-b - math.sqrt(discriminant)) / (2 * a)
        return u if 0 < u <= 1 else None
    nx, ny = _normal(gate.heading_deg)
    side_a = (ax - gate.x_m) * nx + (ay - gate.y_m) * ny
    side_b = (bx - gate.x_m) * nx + (by - gate.y_m) * ny
    if not side_a < 0 <= side_b:
        return None  # half-open: from strictly behind the line to on or beyond it
    exact = Fraction(side_a) / (Fraction(side_a) - Fraction(side_b))
    cx = ax + float(exact) * (bx - ax) - gate.x_m
    cy = ay + float(exact) * (by - ay) - gate.y_m
    lateral = cx * ny - cy * nx
    return exact if abs(lateral) <= half_m else None


def _normal(heading_deg: float) -> tuple[float, float]:
    """Unit (east, north) normal for a heading clockwise from north; exact on the axes."""

    axis = {0.0: (0.0, 1.0), 90.0: (1.0, 0.0), 180.0: (0.0, -1.0), 270.0: (-1.0, 0.0)}
    if heading_deg in axis:
        return axis[heading_deg]
    radians = math.radians(heading_deg)
    return math.sin(radians), math.cos(radians)


def _geh(model_hourly: float, count_hourly: float) -> float:
    total = model_hourly + count_hourly
    if total == 0:
        return 0.0  # declared zero policy: both flows zero
    return math.sqrt(2 * (model_hourly - count_hourly) ** 2 / total)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _mean(values: Sequence[float]) -> float | None:
    return _round(math.fsum(values) / len(values)) if values else None


def _summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    compared = [row for row in rows if row["compared"]]
    speeds = [row["speed_error_mps"] for row in compared if row["speed_error_mps"] is not None]
    return {
        "compared_bins": len(compared),
        "observed_count_veh": sum(row["obs_count_veh"] for row in compared),
        "simulated_count_est_veh": _round(math.fsum(row["sim_count_est_veh"] for row in compared)),
        "mean_count_error_veh": _mean([row["count_error_veh"] for row in compared]),
        "mean_abs_count_error_veh": _mean([abs(row["count_error_veh"]) for row in compared]),
        "mean_geh": _mean([row["geh"] for row in compared]),
        "speed_compared_bins": len(speeds),
        "mean_speed_error_mps": _mean(speeds),
        "mean_abs_speed_error_mps": _mean([abs(value) for value in speeds]),
    }


def _lag_diagnostic(
    rows_by_detector: Mapping[str, Sequence[Mapping[str, Any]]],
    split: str,
    ratio: float,
) -> dict[str, Any]:
    """Compare count errors with observations paired to the bin before/after, never shifting."""

    sums = {-1: 0.0, 0: 0.0, 1: 0.0}
    pairs = 0
    for rows in rows_by_detector.values():
        if rows[0]["split"] != split:
            continue
        for index in range(1, len(rows) - 1):
            row = rows[index]
            if not row["compared"]:
                continue
            neighbours = (rows[index - 1], rows[index + 1])
            if any(other["sim_count_est_veh"] is None for other in neighbours):
                continue
            pairs += 1
            for lag in sums:
                error = rows[index + lag]["sim_crossings"] / ratio - row["obs_count_veh"]
                sums[lag] += error * error
    if pairs == 0:
        return {
            "assessable": False,
            "ambiguous": False,
            "pairs": 0,
            "sse_by_lag_bins": None,
            "better_lag_bins": None,
        }
    better = [lag for lag in (-1, 1) if sums[lag] < sums[0]]
    ambiguous = len(better) == 2 and math.isclose(sums[-1], sums[1], rel_tol=1e-12)
    best = min(better, key=sums.__getitem__) if better and not ambiguous else None
    return {
        "assessable": True,
        "ambiguous": ambiguous,
        "pairs": pairs,
        "sse_by_lag_bins": {str(lag): _round(value) for lag, value in sums.items()},
        "better_lag_bins": best,
    }


def _digest(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def detector_fit(
    trace: MobilityTrace,
    observations: bytes,
    *,
    wall_clock_start_utc: str,
    duration_s: int,
    epsg: int,
    penetration: float | Literal["unknown"],
    gate_width_m: float,
    source_class: str,
) -> dict[str, Any]:
    """Describe how simulated gate counts and speeds compare with a detector table.

    ``trace`` time zero is ``wall_clock_start_utc``; the study window is
    ``[start, start + duration_s)`` and must hold a whole number of bins. Every
    detector is expected in every window bin: absent or non-good bins stay explicit
    and are never filled with zero. Raises ``ValueError`` for any invalid input.
    """

    if not isinstance(trace, MobilityTrace):
        raise ValueError("trace must be a MobilityTrace")
    if source_class not in SIMULATED_SOURCE_CLASSES:
        raise ValueError(
            "detector fit compares simulated mobility only; source_class must be one of "
            + ", ".join(SIMULATED_SOURCE_CLASSES)
        )
    if penetration == "unknown":
        raise ValueError("penetration is unknown; count estimates need a declared ratio")
    ratio = _number(penetration, "penetration", 0.0, MAX_PENETRATION, low_open=True)
    if ratio < 1e-100:
        raise ValueError("penetration is too small to estimate finite squared errors")
    width_m = _number(gate_width_m, "gate_width_m", 0.0, MAX_GATE_WIDTH_M, low_open=True)
    if isinstance(duration_s, bool) or not isinstance(duration_s, int):
        raise ValueError("duration_s must be an integer number of seconds")
    if not 1 <= duration_s <= MAX_DURATION_S:
        raise ValueError(f"duration_s must be in [1, {MAX_DURATION_S}]")
    if not isinstance(wall_clock_start_utc, str):
        raise ValueError("wall_clock_start_utc must be a string")
    start_s = _utc_seconds(wall_clock_start_utc, "wall_clock_start_utc")
    _check_epsg(epsg)

    gates, table, bin_s = _parse_observations(observations)
    if duration_s % bin_s:
        raise ValueError("duration_s must be a whole number of observation bins")
    bins = duration_s // bin_s
    if bins > MAX_BINS or bins * len(gates) > MAX_GRID_CELLS:
        raise ValueError(
            f"the detector-by-bin grid is too large ({len(gates)} detectors x {bins} bins)"
        )
    outside = 0
    for _, observed_s in table:
        if (observed_s - start_s) % bin_s:
            raise ValueError("observation bins are not aligned to the study window bin grid")
        if not 0 <= (observed_s - start_s) // bin_s < bins:
            outside += 1
    checks = _segments(trace) * len(gates)
    if checks > MAX_SEGMENT_GATE_CHECKS:
        raise ValueError(
            f"trace segments x detectors = {checks} exceeds the bound {MAX_SEGMENT_GATE_CHECKS}"
        )

    bin_us = bin_s * MICROSECONDS
    ordered = [gates[name] for name in sorted(gates)]
    speeds = _crossings(trace, ordered, half_width_m=width_m / 2, bin_us=bin_us, bins=bins)
    covered_bins = _covered_bins(trace, bin_us, bins)
    hourly = 3600 / bin_s

    rows: list[dict[str, Any]] = []
    rows_by_detector: dict[str, list[dict[str, Any]]] = {}
    detectors: list[dict[str, Any]] = []
    for gate in ordered:
        own: list[dict[str, Any]] = []
        for index in range(bins):
            observed_s = start_s + index * bin_s
            observation = table.get((gate.detector_id, observed_s))
            covered = covered_bins[index]
            crossing = speeds[gate.detector_id][index]
            sim_est = len(crossing) / ratio if covered else None
            sim_speed = _mean(crossing) if covered else None
            obs_count = observation.count_veh if observation else None
            obs_speed = observation.mean_speed_mps if observation else None
            count_error: float | None = None
            geh: float | None = None
            speed_error: float | None = None
            if sim_est is not None and obs_count is not None:
                count_error = sim_est - obs_count
                geh = _geh(sim_est * hourly, obs_count * hourly)
                if sim_speed is not None and obs_speed is not None:
                    speed_error = sim_speed - obs_speed
            row: dict[str, Any] = {
                "detector_id": gate.detector_id,
                "split": gate.split,
                "bin_index": index,
                "bin_start_utc": _utc_text(observed_s),
                "bin_s": bin_s,
                "quality": observation.quality if observation else _ABSENT,
                "trace_covers_bin": covered,
                "obs_count_veh": obs_count,
                "obs_mean_speed_mps": obs_speed,
                "sim_crossings": len(crossing) if covered else None,
                "sim_count_est_veh": _round(sim_est),
                "sim_mean_speed_mps": sim_speed,
                "compared": count_error is not None,
                "count_error_veh": _round(count_error),
                "speed_error_mps": _round(speed_error),
                "geh": _round(geh),
            }
            own.append(row)
        rows.extend(own)
        rows_by_detector[gate.detector_id] = own
        qualities = dict.fromkeys((*QUALITY_CODES, _ABSENT), 0)
        for row in own:
            qualities[row["quality"]] += 1
        detectors.append(
            {
                "detector_id": gate.detector_id,
                "split": gate.split,
                "x_m": gate.x_m,
                "y_m": gate.y_m,
                "heading_deg": gate.heading_deg,
                "gate": "directed_line" if gate.heading_deg is not None else "undirected_disc",
                "expected_bins": bins,
                "quality_bins": qualities,
                "coverage_good_fraction": _round(qualities["good"] / bins),
                **_summary(own),
            }
        )

    check_rows = [row for row in rows if row["split"] == "check" and row["compared"]]
    if not check_rows:
        raise ValueError(
            "no usable held-out observations: no good check-split bin inside the window "
            "is covered by the trace"
        )
    warnings: list[str] = []
    if outside:
        warnings.append(
            f"TEMPORAL_MISALIGNMENT: {outside} observation rows fall outside the study "
            "window and were excluded"
        )
    lag = _lag_diagnostic(rows_by_detector, "check", ratio)
    if lag["ambiguous"]:
        warnings.append(
            "TEMPORAL_MISALIGNMENT: both adjacent bins fit check counts equally well "
            "and better than the declared alignment. No shift was applied"
        )
    if lag["better_lag_bins"] is not None:
        warnings.append(
            "TEMPORAL_MISALIGNMENT: count errors are strictly smaller when observed bins are "
            f"paired with simulated bins shifted by {lag['better_lag_bins']:+d} bin; "
            "no shift was applied"
        )
    uncovered = sum(
        1 for row in rows_by_detector[ordered[0].detector_id] if not row["trace_covers_bin"]
    )
    if uncovered:
        warnings.append(
            f"TRACE_COVERAGE: the trace does not cover {uncovered} of {bins} window bins; "
            "those bins have no simulated values"
        )
    grid = bins * len(ordered)
    absent = sum(1 for row in rows if row["quality"] == _ABSENT)
    if absent:
        warnings.append(f"MISSING_BINS: {absent} of {grid} detector bins have no observation row")
    unusable = sum(1 for row in rows if row["quality"] not in ("good", _ABSENT))
    if unusable:
        warnings.append(
            f"UNUSABLE_QUALITY: {unusable} of {grid} detector bins have a non-good quality code"
        )

    result: dict[str, Any] = {
        "evidence": EVIDENCE,
        "method": METHOD,
        "source_class": source_class,
        "rows": rows,
        "detectors": detectors,
        "split": {name: _summary([row for row in rows if row["split"] == name]) for name in SPLITS},
        "lag_diagnostic": lag,
        "fit_lag_diagnostic": _lag_diagnostic(rows_by_detector, "fit", ratio),
        "coverage": {
            "detectors": len(ordered),
            "bins": bins,
            "expected_detector_bins": grid,
            "good_detector_bins": sum(1 for row in rows if row["quality"] == "good"),
            "absent_detector_bins": absent,
            "unusable_quality_detector_bins": unusable,
            "rows_outside_window": outside,
        },
        "warnings": warnings,
        "assumptions": {
            "wall_clock_start_utc": wall_clock_start_utc,
            "duration_s": duration_s,
            "bin_s": bin_s,
            "bins": "half-open [bin_start, bin_start + bin_s); trace time zero is the start",
            "epsg": epsg,
            "units": {"position": "m", "speed": "m/s", "count": "vehicles per bin"},
            "penetration": ratio,
            "penetration_meaning": "simulated fleet / detector-observed population",
            "gate_width_m": width_m,
            "directed_gate": (
                "line of gate_width_m centred on the detector, normal heading_deg clockwise "
                "from grid north; counts segments from strictly behind to on/beyond the line"
            ),
            "undirected_gate": (
                "blank heading_deg: disc of diameter gate_width_m; counts entries from "
                "strictly outside to on/inside the boundary"
            ),
            "segments": "consecutive samples exactly one trace step apart, linear motion",
            "sim_speed": "time-mean of crossing segment speeds",
            "quality_codes": dict(QUALITY_CODES),
            "compared_bins": "good observation and trace covers the bin",
            "coverage": "Continuous fleet sample segments over the entire bin, excluding "
            "final position holds. This does not establish spatial or fleet completeness.",
            "error_sign": "simulated minus observed",
            "geh": "sqrt(2(M-C)^2/(M+C)) on hourly-equivalent flows; M+C=0 gives 0",
            "lag_diagnostic": (
                "Separately for check and fit. Sum of squared count errors pairing "
                "observed bin k with simulated bin k+lag "
                "for lag -1, 0, +1 where all three exist; flagged when +/-1 is strictly lower"
            ),
            "split_policy": "split fixed per detector; check is held out and reported apart",
            "thresholds": "none; no validity or acceptance claim",
        },
        "inputs": {
            "trace_sha256": trace.fingerprint(),
            "observations_sha256": hashlib.sha256(observations).hexdigest(),
        },
    }
    result["digest"] = _digest(result)
    return result
