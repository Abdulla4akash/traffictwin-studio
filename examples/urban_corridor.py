"""Build a tiny multi-day AM/PM urban study package from synthetic traces, offline.

A teaching example. ``traffictwin study example`` writes one 20 s morning trace
recorded on one day. That template is a single block in a single stratum, so it
can only give a point estimate with no interval, and it has no stratum weights.
This script shows what a real design adds:

* four recorded dates, each with an AM and a PM window (8 traces);
* one block per date, so the 8 windows count as 4 independent units;
* two strata, ``weekday/AM`` and ``weekday/PM``, with unequal declared weights;
* a distinct start clock and a distinct path for every window (PM vehicles
  drive west in different lanes), so no two traces are duplicates and the two
  grid zones see different traffic. No vehicle leaves the grid, so the
  ``outside`` zone offers no tasks and reports no estimate rather than zero.

Everything is generated in memory from ``api.example_files()``: the sites, task
classes, grid and manifest come from the template. The mobility is labelled
``synthetic`` and every outcome is simulated. The numbers printed here are a
software check of the pipeline, not a physical or transport result.

Run it with a new output path. An existing file is never replaced::

    python examples/urban_corridor.py --output demo.zip
    traffictwin study verify demo.zip
    python examples/reanalyse_urban_study.py demo.zip

To adapt it, change ``DAYS``, ``PERIODS``, ``WEIGHTS`` and ``_positions``, or
replace ``_positions`` with your own CSV rows and manifest.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from traffictwin.urban import api

DAYS = ("2026-01-12", "2026-01-13", "2026-01-14", "2026-01-15")  # Mondays to Thursdays.
PERIODS = (("AM", 7), ("PM", 16))  # Period label and start hour (UTC equals London in January).
WEIGHTS = {"weekday/AM": 0.6, "weekday/PM": 0.4}  # Declared share of each stratum.
FLEET = "Synthetic corridor shuttles"
DURATION_S = 20


def _positions(window: int, period: str) -> list[tuple[int, int, int, int]]:
    """``(vehicle, t, x, y)`` rows. Each window gets its own lane; PM runs westbound."""
    rows = []
    for t in range(0, DURATION_S + 1, 5):
        for vehicle in range(2):
            x = 500010 + 9 * t if period == "AM" else 500190 - 9 * t
            rows.append((vehicle, t, x, 5900012 + 9 * window + 3 * vehicle))
    return rows


def windows() -> list[tuple[str, str, str, str]]:
    """``(recorded_date, period, start_utc, block_id)`` for every trace, in order."""
    result = []
    for day_index, day in enumerate(DAYS):
        for period, hour in PERIODS:
            minute = 5 * day_index  # Distinct clocks: each day starts a little later.
            start = f"{day}T{hour:02}:{minute:02}:00Z"
            result.append((day, period, start, f"day-{day_index + 1}"))
    return result


def build_inputs() -> tuple[bytes, list[bytes], bytes, bytes]:
    """Return settings, private imported traces, sites and classes, all in memory."""
    base = api.example_files()
    template = json.loads(base["manifest.json"])
    traces = []
    for window, (_, period, start, _) in enumerate(windows()):
        lines = ["vehicle_id,t_utc,x_m,y_m"]
        clock = start[:16]  # "YYYY-MM-DDTHH:MM", seconds are added per row.
        for vehicle, t, x, y in _positions(window, period):
            lines.append(f"shuttle-{vehicle},{clock}:{t:02}Z,{x},{y}")
        manifest = {
            **template,
            "source_class": "synthetic",
            "fleet_population": FLEET,
            "terms_reference": "Synthetic TrafficTwin corridor example",
            "wall_clock_start_utc": start,
        }
        trace, _ = api.import_local(
            ("\n".join(lines) + "\n").encode(), json.dumps(manifest).encode()
        )
        traces.append(trace)
    settings = json.loads(base["settings.json"])
    settings.update(
        contexts=[
            {"recorded_date": day, "day_type": "weekday", "period": period, "block_id": block}
            for day, period, _, block in windows()
        ],
        weights=WEIGHTS,
        duration_s=DURATION_S,
        seeds_per_trace=1,  # One workload seed per window keeps the example fast.
        ages_ms=[0],
    )
    return json.dumps(settings).encode(), traces, base["sites.csv"], base["classes.csv"]


def build_package() -> tuple[bytes, dict[str, Any]]:
    """Freeze, run, export and verify. Returns the ZIP and the in-memory report."""
    settings, traces, sites, classes = build_inputs()
    protocol = api.freeze_urban(settings, traces, sites, classes=classes)
    report = api.run_urban(json.dumps(protocol).encode(), traces)
    package = api.export_package(report)
    if api.verify_package(package).get("valid") is not True:
        raise ValueError("the exported package did not verify")
    return package, report


def overall(report: dict[str, Any]) -> dict[str, Any]:
    """The weighted whole-run effect row (scope overall, stratum '')."""
    (row,) = [r for r in report["effects"] if r["scope"] == "overall" and not r["stratum"]]
    return dict(row)


def summary(report: dict[str, Any]) -> str:
    def interval(row: dict[str, Any]) -> str:
        if row["lower"] is None:
            return f"no interval ({row['status']})"
        return f"95% interval [{row['lower']:+.4f}, {row['upper']:+.4f}], p = {row['p_value']:.3f}"

    row = overall(report)
    lines = [
        f"Paired contrast: {row['policy']} minus {report['baseline']}, on-time fraction.",
        f"Overall weighted estimate {row['mean']:+.4f}, n_units {row['n_units']} blocks, "
        f"{interval(row)}",
    ]
    for stratum in sorted(WEIGHTS):
        (part,) = [
            r for r in report["effects"] if r["scope"] == "overall" and r["stratum"] == stratum
        ]
        lines.append(
            f"  {stratum} (weight {WEIGHTS[stratum]}): {part['mean']:+.4f}, "
            f"n_units {part['n_units']}, {interval(part)}"
        )
    for part in report["effects"]:
        if part["scope"] == "zone" and not part["stratum"]:
            value = "no estimate" if part["mean"] is None else f"{part['mean']:+.4f}"
            lines.append(f"  zone {part['zone_id']}: {value} ({part['status']})")
    lines += [
        f"{len(report['protocol']['traces'])} windows, {len(report['runs'])} runs, "
        f"evidence {report['evidence']}, mobility {report['mobility_source_class']}.",
        "Synthetic software teaching data: not a physical or transport result.",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--output", required=True, help="New ZIP path; never overwritten.")
    args = parser.parse_args(argv)
    if os.path.lexists(args.output):  # Fail fast; O_EXCL below is the real guard.
        print(f"urban_corridor: {args.output} already exists, not overwritten", file=sys.stderr)
        return 1
    try:
        package, report = build_package()
        handle = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        print(f"urban_corridor: {args.output} already exists, not overwritten", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"urban_corridor: {exc}", file=sys.stderr)
        return 1
    with os.fdopen(handle, "wb") as stream:
        stream.write(package)
    print(f"Wrote {args.output} ({len(package):,} bytes, verified).")
    print(summary(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
