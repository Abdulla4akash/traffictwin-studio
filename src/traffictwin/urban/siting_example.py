"""Self-contained synthetic teaching example for paired urban siting studies.

Provides a five-weekday AM/PM corridor (ten 30 s windows across five independent
day blocks) with three adjacent 100 m grid zones and three paired site plans:

* ``baseline.csv``: two capacity-limited sites (west and central) leaving the
  eastern zone (``r00c02``) with zero nominal V2I coverage;
* ``upgrade.csv``: the same two sites with higher compute and queue capacity;
* ``extension.csv``: the baseline sites plus a new eastern site covering
  ``r00c02``.

All positions, counts and parameters are synthetic software teaching fixtures,
not a physical or transport result.
"""

from __future__ import annotations

import json
from typing import Any

__all__ = ["siting_files"]

_DAYS: tuple[str, ...] = (
    "2026-01-12",
    "2026-01-13",
    "2026-01-14",
    "2026-01-15",
    "2026-01-16",
)
_PERIODS: tuple[tuple[str, int], ...] = (("AM", 8), ("PM", 17))
_WEIGHTS: dict[str, float] = {"weekday/AM": 0.6, "weekday/PM": 0.4}
_TIME_ZONE = "Europe/London"
_DURATION_S = 30
_BIN_S = 10
_MIN_SPANS = 2
_FLEET = "Synthetic corridor shuttles"
_VEHICLES: tuple[str, ...] = ("shuttle-0", "shuttle-1", "shuttle-2")
_GRID: dict[str, int] = {
    "x_m": 500000,
    "y_m": 5900000,
    "size_m": 100,
    "columns": 3,
    "rows": 1,
}


def _template(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _csv_bytes(header: tuple[str, ...], rows: list[tuple[object, ...]]) -> bytes:
    lines = [",".join(header), *(",".join(str(cell) for cell in row) for row in rows)]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _window_specs() -> tuple[tuple[str, str, str, int, int, str], ...]:
    """Return ``(window_id, day, period, hour, minute, block_id)`` in order."""
    specs: list[tuple[str, str, str, int, int, str]] = []
    index = 1
    for day_index, day in enumerate(_DAYS):
        minute = 5 * day_index
        block_id = f"day-{day_index + 1}"
        for period, hour in _PERIODS:
            specs.append((f"w{index:02d}", day, period, hour, minute, block_id))
            index += 1
    return tuple(specs)


def _mobility_csv(specs: tuple[tuple[str, str, str, int, int, str], ...]) -> bytes:
    """Generate regular 1 s UTC samples across all ten windows inside the grid."""
    rows: list[tuple[object, ...]] = []
    for window_index, (_, day, period, hour, minute, _) in enumerate(specs):
        day_index = window_index // 2
        clock = f"{day}T{hour:02d}:{minute:02d}:"
        for second in range(_DURATION_S):
            stamp = f"{clock}{second:02d}Z"
            for vehicle_index, vehicle_id in enumerate(_VEHICLES):
                eastbound = vehicle_index < 2 if period == "AM" else vehicle_index == 2
                lane_shift = 3 if vehicle_index == 1 else 0
                x_m = (
                    500008 + day_index + lane_shift + 9 * second
                    if eastbound
                    else 500292 - day_index - lane_shift - 9 * second
                )
                y_m = 5900032 + 3 * window_index + 3 * vehicle_index
                rows.append((vehicle_id, stamp, x_m, y_m))
    return _csv_bytes(("vehicle_id", "t_utc", "x_m", "y_m"), rows)


def siting_files() -> dict[str, bytes]:
    """Return deterministic synthetic inputs for an urban siting v2 study."""
    specs = _window_specs()
    _, first_day, _, first_hour, first_minute, _ = specs[0]
    first_start_utc = f"{first_day}T{first_hour:02d}:{first_minute:02d}:00Z"

    manifest = {
        "format": "traffictwin.mobility.v1",
        "source_class": "synthetic",
        "fleet_population": _FLEET,
        "penetration": 1.0,
        "terms_reference": "Synthetic TrafficTwin siting example",
        "wall_clock_start_utc": first_start_utc,
        "gap_ceiling_s": 6,
        "speed_flag_mps": 25,
        "step_s": 1,
        "epsg": 32630,
        "coordinates": "xy",
    }

    windows_rows: list[tuple[object, ...]] = [
        (window_id, f"{day}T{hour:02d}:{minute:02d}:00", _DURATION_S, "weekday", period, block_id)
        for window_id, day, period, hour, minute, block_id in specs
    ]

    settings = {
        "format": "traffictwin.urban.settings.v2",
        "contexts": [
            {
                "recorded_date": day,
                "day_type": "weekday",
                "period": period,
                "block_id": block_id,
            }
            for _, day, period, _, _, block_id in specs
        ],
        "weights": dict(_WEIGHTS),
        "time_zone": _TIME_ZONE,
        "duration_s": _DURATION_S,
        "bin_s": _BIN_S,
        "rate": 1.5,
        "seeds_per_trace": 1,
        "first_seed": 1,
        "ages_ms": [0],
        "policies": ["ingress", "least-loaded"],
        "repetitions": 1000,
        "min_spans": _MIN_SPANS,
        "grid": dict(_GRID),
    }

    site_header = (
        "site_id",
        "x_m",
        "y_m",
        "coverage_m",
        "units",
        "max_units",
        "unit_speed_mcycles_s",
        "waiting_spaces",
    )
    baseline_rows: list[tuple[object, ...]] = [
        ("west", 500045, 5900050, 80, 1, 1, 250, 1),
        ("central", 500140, 5900050, 58, 1, 1, 300, 1),
    ]
    upgrade_rows: list[tuple[object, ...]] = [
        ("west", 500045, 5900050, 80, 2, 3, 1000, 6),
        ("central", 500140, 5900050, 58, 2, 3, 1000, 6),
    ]
    extension_rows: list[tuple[object, ...]] = [
        *baseline_rows,
        ("east", 500250, 5900050, 80, 2, 3, 1000, 6),
    ]

    classes_rows: list[tuple[object, ...]] = [
        ("telemetry", 90000000, 10000, 400, 0.6),
        ("perception", 180000000, 150000, 450, 0.4),
    ]

    zone_groups_rows: list[tuple[object, ...]] = [
        ("r00c00", "corridor", "served"),
        ("r00c01", "corridor", "served"),
        ("r00c02", "corridor", "east_gap"),
    ]

    return {
        "mobility.csv": _mobility_csv(specs),
        "manifest.json": _template(manifest),
        "windows.csv": _csv_bytes(
            ("window_id", "start_local", "duration_s", "day_type", "period", "block_id"),
            windows_rows,
        ),
        "settings.json": _template(settings),
        "baseline.csv": _csv_bytes(site_header, baseline_rows),
        "upgrade.csv": _csv_bytes(site_header, upgrade_rows),
        "extension.csv": _csv_bytes(site_header, extension_rows),
        "classes.csv": _csv_bytes(
            ("name", "cycles", "size_bytes", "deadline_ms", "weight"),
            classes_rows,
        ),
        "zone_groups.csv": _csv_bytes(("zone_id", "group_set", "group"), zone_groups_rows),
    }
