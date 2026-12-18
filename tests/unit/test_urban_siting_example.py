"""Unit tests for the synthetic urban siting v2 teaching example."""

from __future__ import annotations

import csv
import io
import json
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from traffictwin.env.holdout import mobility_content_sha256
from traffictwin.env.model import MICROSECONDS
from traffictwin.env.study_plan import canonical, read_record
from traffictwin.urban import api
from traffictwin.urban.design import Design, Settings
from traffictwin.urban.mobility import MobilityManifest, decode_trace
from traffictwin.urban.siting_example import siting_files
from traffictwin.urban.spatial import OUTSIDE, Grid, build_zones
from traffictwin.urban.tables import parse_classes, parse_sites

EXPECTED_FILES = {
    "mobility.csv",
    "manifest.json",
    "windows.csv",
    "settings.json",
    "baseline.csv",
    "upgrade.csv",
    "extension.csv",
    "classes.csv",
    "zone_groups.csv",
}
LOCAL_ISO = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?$")
UTC_ISO = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
ASCII_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _parse_csv(raw: bytes) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
    header = next(reader)
    rows = [dict(zip(header, row, strict=True)) for row in reader]
    return header, rows


def _v1_settings(raw: bytes) -> Settings:
    data: dict[str, Any] = json.loads(raw.decode("utf-8"))
    data["format"] = "traffictwin.urban.settings.v1"
    data.pop("min_spans", None)
    return read_record(Settings, canonical(data))


def test_siting_files_keys_ascii_and_deterministic() -> None:
    first = siting_files()
    second = siting_files()
    assert set(first) == EXPECTED_FILES
    assert first == second
    for name, content in first.items():
        assert isinstance(content, bytes), name
        assert len(content) > 0, name
        text = content.decode("utf-8")
        assert text.isascii(), name
        assert "\r" not in text, name


def test_windows_and_settings_v2_invariants() -> None:
    files = siting_files()
    header, rows = _parse_csv(files["windows.csv"])
    assert header == ["window_id", "start_local", "duration_s", "day_type", "period", "block_id"]
    assert len(rows) == 10

    settings_data: dict[str, Any] = json.loads(files["settings.json"].decode("utf-8"))
    assert settings_data["format"] == "traffictwin.urban.settings.v2"
    assert settings_data["min_spans"] == 2
    assert settings_data["time_zone"] == "Europe/London"
    assert settings_data["weights"] == {"weekday/AM": 0.6, "weekday/PM": 0.4}
    assert settings_data["ages_ms"] == [0]
    assert settings_data["seeds_per_trace"] == 1
    assert settings_data["repetitions"] == 1000
    assert len(settings_data["policies"]) == 2

    v1 = _v1_settings(files["settings.json"])
    assert 20 <= v1.duration_s <= 30

    london = ZoneInfo("Europe/London")
    window_ids: set[str] = set()
    intervals: list[tuple[datetime, datetime]] = []
    block_periods: dict[str, set[str]] = {}
    dates: set[str] = set()

    for row, context in zip(rows, v1.contexts, strict=True):
        assert ASCII_LABEL.fullmatch(row["window_id"])
        assert row["window_id"] not in window_ids
        window_ids.add(row["window_id"])
        assert LOCAL_ISO.fullmatch(row["start_local"])
        assert int(row["duration_s"]) == v1.duration_s
        start_local = datetime.fromisoformat(row["start_local"]).replace(tzinfo=london)
        assert start_local.weekday() < 5
        start_utc = start_local.astimezone(UTC)
        end_utc = start_utc + timedelta(seconds=v1.duration_s)
        intervals.append((start_utc, end_utc))

        recorded_date = start_local.date().isoformat()
        dates.add(recorded_date)
        assert context.recorded_date == recorded_date
        assert context.day_type == row["day_type"] == "weekday"
        assert context.period == row["period"]
        assert context.block_id == row["block_id"]
        block_periods.setdefault(context.block_id, set()).add(context.period)

    assert len(dates) == 5
    assert len(block_periods) == 5
    assert all(periods == {"AM", "PM"} for periods in block_periods.values())
    intervals.sort()
    for (_, end_prev), (start_next, _) in zip(intervals, intervals[1:], strict=False):
        assert end_prev <= start_next


def test_sites_classes_and_zone_groups_invariants() -> None:
    files = siting_files()
    v1 = _v1_settings(files["settings.json"])
    assert v1.grid is not None
    assert v1.grid.columns * v1.grid.rows == 3

    classes = parse_classes(files["classes.csv"])
    baseline = parse_sites(files["baseline.csv"])
    upgrade = parse_sites(files["upgrade.csv"])
    extension = parse_sites(files["extension.csv"])

    assert len(baseline) >= 2
    assert [s.rsu_id for s in upgrade] == [s.rsu_id for s in baseline]
    for base_site, up_site in zip(baseline, upgrade, strict=True):
        assert (base_site.x_m, base_site.y_m) == (up_site.x_m, up_site.y_m)
        assert base_site.coverage_m == up_site.coverage_m
        assert up_site.units > base_site.units
        assert up_site.unit_speed_mcycles_s > base_site.unit_speed_mcycles_s
        assert up_site.waiting_spaces > base_site.waiting_spaces

    assert len(extension) == len(baseline) + 1
    assert extension[: len(baseline)] == baseline

    for plan_sites in (baseline, upgrade, extension):
        Design(settings=v1, sites=plan_sites, classes=classes, polygons=None)
        for site in plan_sites:
            assert v1.grid.x_m <= site.x_m < v1.grid.x_m + v1.grid.columns * v1.grid.size_m
            assert v1.grid.y_m <= site.y_m < v1.grid.y_m + v1.grid.rows * v1.grid.size_m

    named_zones = {
        f"r{row:02d}c{col:02d}" for row in range(v1.grid.rows) for col in range(v1.grid.columns)
    }
    group_header, group_rows = _parse_csv(files["zone_groups.csv"])
    assert group_header == ["zone_id", "group_set", "group"]
    sets: dict[str, dict[str, set[str]]] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for row in group_rows:
        zone_id, group_set, group = row["zone_id"], row["group_set"], row["group"]
        assert zone_id != OUTSIDE
        assert ASCII_LABEL.fullmatch(zone_id)
        assert ASCII_LABEL.fullmatch(group_set)
        assert ASCII_LABEL.fullmatch(group)
        assert (group_set, zone_id) not in seen_pairs
        seen_pairs.add((group_set, zone_id))
        sets.setdefault(group_set, {}).setdefault(group, set()).add(zone_id)

    assert len(sets) == 1
    (groups,) = sets.values()
    assert len(groups) == 2
    assert all(len(members) >= 1 for members in groups.values())
    assert any(len(members) >= 2 for members in groups.values())
    assert {zone for members in groups.values() for zone in members} == named_zones


def test_east_zone_coverage_gap_and_extension_coverage() -> None:
    files = siting_files()
    v1 = _v1_settings(files["settings.json"])
    assert v1.grid is not None
    baseline = parse_sites(files["baseline.csv"])
    upgrade = parse_sites(files["upgrade.csv"])
    extension = parse_sites(files["extension.csv"])

    east_x0 = v1.grid.x_m + 2 * v1.grid.size_m
    east_x1 = east_x0 + v1.grid.size_m
    y0 = v1.grid.y_m
    y1 = y0 + v1.grid.size_m

    # Every point in r00c02 has zero nominal coverage under baseline and upgrade.
    for plan_sites in (baseline, upgrade):
        for site in plan_sites:
            clamped_x = min(max(site.x_m, east_x0), east_x1)
            clamped_y = min(max(site.y_m, y0), y1)
            min_distance = math.hypot(site.x_m - clamped_x, site.y_m - clamped_y)
            assert min_distance > site.coverage_m

    # The added site in extension covers the east zone along the corridor.
    added_site = extension[-1]
    assert east_x0 <= added_site.x_m < east_x1
    assert y0 <= added_site.y_m < y1
    _, mobility_rows = _parse_csv(files["mobility.csv"])
    east_points = [
        (float(r["x_m"]), float(r["y_m"])) for r in mobility_rows if float(r["x_m"]) >= east_x0
    ]
    assert east_points
    assert all(
        math.hypot(x - added_site.x_m, y - added_site.y_m) <= added_site.coverage_m
        for x, y in east_points
    )


def test_mobility_windows_import_distinct_content_and_zone_offers() -> None:
    pytest.importorskip("pyproj")
    files = siting_files()
    manifest = read_record(MobilityManifest, canonical(json.loads(files["manifest.json"])))
    v1 = _v1_settings(files["settings.json"])
    assert isinstance(v1.grid, Grid)
    zones = build_zones(manifest.epsg, grid=v1.grid)

    _, window_rows = _parse_csv(files["windows.csv"])
    mob_header, mob_rows = _parse_csv(files["mobility.csv"])
    assert mob_header == ["vehicle_id", "t_utc", "x_m", "y_m"]

    vehicles = {row["vehicle_id"] for row in mob_rows}
    assert 2 <= len(vehicles) <= 4
    assert all(ASCII_LABEL.fullmatch(v) for v in vehicles)
    assert all(UTC_ISO.fullmatch(row["t_utc"]) for row in mob_rows)

    london = ZoneInfo(v1.time_zone)
    window_bounds: list[tuple[datetime, datetime]] = []
    for row in window_rows:
        start_local = datetime.fromisoformat(row["start_local"]).replace(tzinfo=london)
        start_utc = start_local.astimezone(UTC)
        end_utc = start_utc + timedelta(seconds=int(row["duration_s"]))
        window_bounds.append((start_utc, end_utc))

    buckets: list[list[dict[str, str]]] = [[] for _ in window_bounds]
    for row in mob_rows:
        moment = datetime.fromisoformat(row["t_utc"])
        matched = [idx for idx, (start, end) in enumerate(window_bounds) if start <= moment < end]
        assert len(matched) == 1
        buckets[matched[0]].append(row)

    content_hashes: set[str] = set()
    manifest_template: dict[str, Any] = json.loads(files["manifest.json"].decode("utf-8"))
    for (start_utc, _), slice_rows in zip(window_bounds, buckets, strict=True):
        assert {row["vehicle_id"] for row in slice_rows} == vehicles
        lines = ["vehicle_id,t_utc,x_m,y_m"]
        lines.extend(f"{r['vehicle_id']},{r['t_utc']},{r['x_m']},{r['y_m']}" for r in slice_rows)
        window_manifest = {
            **manifest_template,
            "wall_clock_start_utc": start_utc.isoformat().replace("+00:00", "Z"),
        }
        encoded, qa = api.import_local(
            ("\n".join(lines) + "\n").encode("utf-8"),
            json.dumps(window_manifest).encode("utf-8"),
        )
        assert qa["dropped_samples"] == 0
        assert qa["speed_flags"] == 0
        imported = decode_trace(encoded)
        content_hashes.add(mobility_content_sha256(imported.trace))

        zone_seconds: dict[str, float] = dict.fromkeys(zones.ids, 0.0)
        zone_spans: dict[str, set[str]] = {zone_id: set() for zone_id in zones.ids}
        step_s = imported.trace.step_us / MICROSECONDS
        for span in imported.trace.vehicles:
            for x_m, y_m in zip(imported.trace.xs_m[span], imported.trace.ys_m[span], strict=True):
                zone_id = zones.locate(x_m, y_m)
                assert zone_id != OUTSIDE
                zone_seconds[zone_id] += step_s
                zone_spans[zone_id].add(span)

        for zone_id in zones.ids:
            assert len(zone_spans[zone_id]) >= 2
            assert zone_seconds[zone_id] * v1.rate >= 20.0

    assert len(content_hashes) == 10
