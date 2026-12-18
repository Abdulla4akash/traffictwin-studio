"""Integration checks for urban trace studies over real windows, blocks and zones.

Every input is a tiny artificial fixture built from ``api.example_files()``. The
tests import, freeze and run through the public in-memory API only. The single
stub is a guard that fails the test if a policy simulation starts after a
refusal. No network, browser, package export or research workload is used.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pyproj import Transformer

from traffictwin.urban import api

BASE = api.example_files()
FLEET = "Artificial probe shuttles"
WEEKDAY = {"weekday/AM": 0.7, "weekday/PM": 0.3}
RUN_FIELDS = ("trace", "seed", "policy", "age_ms", "variant", "outage")
PRIVATE = ("probe-veh-", "Jane Example", "private note 17", "owner-ref-9")
TO_DEGREES = Transformer.from_crs("EPSG:32630", "EPSG:4326", always_xy=True)


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(data: dict[str, Any]) -> bytes:
    return json.dumps(data).encode()


def _trace(
    start: str,
    *,
    lane: int = 0,
    times: Iterable[int] = range(0, 21, 5),
    source: str = "synthetic",
    lonlat: bool = False,
    gap_ceiling_s: int = 6,
) -> bytes:
    """Two artificial vehicles driving east; ``lane`` keeps trace contents distinct."""
    origin = _utc(start)
    header = "vehicle_id,t_utc,lon,lat" if lonlat else "vehicle_id,t_utc,x_m,y_m"
    rows = [header]
    for t in times:
        for vehicle in range(2):
            x, y = 500000.0 + 10 * (t % 21), 5900010.0 + 7 * lane + 2 * vehicle
            if lonlat:
                lon, lat = TO_DEGREES.transform(x, y)
                place = f"{lon:.9f},{lat:.9f}"
            else:
                place = f"{x:.0f},{y:.0f}"
            rows.append(f"probe-veh-{vehicle},{_iso(origin + timedelta(seconds=t))},{place}")
    manifest = json.loads(BASE["manifest.json"])
    manifest.update(
        source_class=source,
        fleet_population=FLEET,
        terms_reference="Artificial fixture terms",
        wall_clock_start_utc=start,
        gap_ceiling_s=gap_ceiling_s,
        coordinates="lonlat" if lonlat else "xy",
    )
    trace, _ = api.import_local(("\n".join(rows) + "\n").encode(), _json(manifest))
    return trace


def _settings(
    contexts: Sequence[tuple[str, str, str, str]], weights: dict[str, float], **changes: object
) -> bytes:
    data = json.loads(BASE["settings.json"])
    data["contexts"] = [
        {"recorded_date": day, "day_type": kind, "period": period, "block_id": block}
        for day, kind, period, block in contexts
    ]
    data.update(weights=weights, **changes)
    return _json(data)


def _freeze(
    settings: bytes,
    traces: Sequence[bytes],
    *,
    sites: bytes = BASE["sites.csv"],
    classes: bytes | None = BASE["classes.csv"],
    zones: bytes | None = None,
) -> dict[str, Any]:
    return api.freeze_urban(settings, traces, sites, classes=classes, zones=zones)


def _run(protocol: dict[str, Any], traces: Sequence[bytes]) -> dict[str, Any]:
    return api.run_urban(_json(protocol), traces)


def _key(row: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(row[field] for field in RUN_FIELDS)


def _effect(report: dict[str, Any], stratum: str = "") -> dict[str, Any]:
    effects: list[dict[str, Any]] = report["effects"]
    (row,) = [
        r
        for r in effects
        if r["scope"] == "overall" and r["stratum"] == stratum and r["age_ms"] == 0
    ]
    return row


@pytest.fixture
def no_simulation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refused designs must fail before any policy run starts."""

    def refuse(*_: object, **__: object) -> list[dict[str, Any]]:
        raise AssertionError("a policy simulation started after a refusal")

    monkeypatch.setattr("traffictwin.urban.study.collect_study_runs", refuse)


# Three summer weekdays (British Summer Time), AM and PM windows, one block per day.
DAYS = ("2026-07-06", "2026-07-07", "2026-07-08")
WINDOWS = [(day, period, hour) for day in DAYS for period, hour in (("AM", 7), ("PM", 16))]


def _week() -> tuple[bytes, list[bytes]]:
    contexts = [(day, "weekday", period, f"day-{day[-1]}") for day, period, _ in WINDOWS]
    traces = [
        # One window arrives as WGS 84 degrees and is projected to EPSG:32630.
        _trace(f"{day}T{hour:02}:00:00Z", lane=i, lonlat=i == 3)
        for i, (day, _, hour) in enumerate(WINDOWS)
    ]
    return _settings(contexts, WEEKDAY, time_zone="Europe/London"), traces


def test_three_day_blocks_with_unequal_am_pm_weights_reconcile_end_to_end() -> None:
    settings, traces = _week()
    protocol = _freeze(settings, traces)
    report = _run(protocol, traces)

    assert protocol["run_count"] == 6 * 2 * 2 * 2 == len(report["runs"])  # seeds, policies, ages
    assert [t["coordinates"] for t in protocol["traces"]] == ["xy"] * 3 + ["lonlat"] + ["xy"] * 2
    assert report["qa"][3]["projection"]["target_crs"] == "EPSG:32630"
    method = report["method"]
    assert (method["n_blocks"], method["n_traces"], method["complete_blocks"]) == (3, 6, True)
    assert {s["stratum"]: s["weight"] for s in method["strata"]} == WEEKDAY

    runs = {_key(r): r for r in report["runs"]}
    # Paired design: within a trace and seed every policy sees the same tasks and
    # scenario, and seed streams never repeat across traces.
    by_pair: dict[tuple[int, int, int], set[tuple[str, str]]] = defaultdict(set)
    for row in report["runs"]:
        pair = (row["trace"], row["seed"], row["age_ms"])
        by_pair[pair].add((row["tasks_sha256"], row["scenario_sha256"]))
    assert all(len(identity) == 1 for identity in by_pair.values())
    assert sorted(by_pair) == [
        (t, 2 * t - k, a) for t in range(1, 7) for k in (1, 0) for a in (0, 100)
    ]

    # Time bins, zones and task classes add up exactly to every run.
    cell_sum: dict[tuple[Any, ...], list[int]] = defaultdict(lambda: [0, 0, 0])
    class_sum: dict[tuple[Any, ...], list[int]] = defaultdict(lambda: [0, 0, 0])
    for cell in report["cells"]:
        start = _utc(protocol["traces"][cell["trace"] - 1]["start_utc"])
        instant = start + timedelta(microseconds=cell["bin_start_us"])
        assert cell["bin_start_us"] in (0, 10_000_000) and cell["bin_s"] == 10
        assert cell["bin_start_utc"] == _iso(instant)
        assert cell["bin_start_local"] == (instant + timedelta(hours=1)).strftime(
            "%Y-%m-%dT%H:%M:%S+01:00"
        )
        for i, field in enumerate(("offered", "on_time", "dropped")):
            cell_sum[_key(cell)][i] += cell[field]
    for row in report["class_counts"]:
        assert row["task_class"] in {"location", "image"}
        for i, field in enumerate(("offered", "on_time", "dropped")):
            class_sum[_key(row)][i] += row[field]
    for key, run in runs.items():
        totals = [run["offered"], run["on_time"], run["dropped"]]
        assert run["offered"] > 0 and cell_sum[key] == totals == class_sum[key]
    projected = [c for c in report["cells"] if c["trace"] == 4 and c["zone_id"] != "outside"]
    assert sum(c["offered"] for c in projected) > 0

    # Independent recomputation of the declared-weight estimate from run totals.
    def rate(trace: int, seed: int, policy: str) -> float:
        row = runs[trace, seed, policy, 0, "independent", False]
        return float(row["on_time"] / row["offered"])

    trace_mean = {
        t: sum(rate(t, s, "least-loaded") - rate(t, s, "ingress") for s in (2 * t - 1, 2 * t)) / 2
        for t in range(1, 7)
    }
    am = [trace_mean[t] for t in (1, 3, 5)]
    pm = [trace_mean[t] for t in (2, 4, 6)]
    weighted = _effect(report)
    assert _effect(report, "weekday/AM")["mean"] == pytest.approx(sum(am) / 3, abs=1e-12)
    assert _effect(report, "weekday/PM")["mean"] == pytest.approx(sum(pm) / 3, abs=1e-12)
    expected = 0.7 * sum(am) / 3 + 0.3 * sum(pm) / 3
    assert weighted["mean"] == pytest.approx(expected, abs=1e-12)
    assert weighted["mean"] != pytest.approx((sum(am) + sum(pm)) / 6, abs=1e-9)

    # Three complete blocks give an interval; only weighted rows are Holm-adjusted.
    assert weighted["status"] == "available" and weighted["n_units"] == 3
    assert weighted["lower"] <= weighted["mean"] <= weighted["upper"]
    assert 0 < weighted["p_value"] <= weighted["holm_p_value"] <= 1
    assert all(r["holm_p_value"] is None for r in report["effects"] if r["stratum"])

    assert _run(protocol, traces)["report_sha256"] == report["report_sha256"]


def test_repeated_windows_of_one_day_never_gain_confidence() -> None:
    day = "2026-07-06"
    traces = [_trace(f"{day}T{h:02}:00:00Z", lane=i) for i, h in enumerate((7, 8, 16))]
    contexts = [(day, "weekday", p, "day-1") for p in ("AM", "AM", "PM")]
    report = _run(_freeze(_settings(contexts, WEEKDAY), traces), traces)
    assert report["method"]["n_blocks"] == 1
    overall = [r for r in report["effects"] if r["scope"] == "overall"]
    assert {r["status"] for r in overall} == {"too_few_blocks"}
    assert {r["status"] for r in report["effects"]} <= {"too_few_blocks", "zero_denominator"}
    assert all(r["lower"] is r["upper"] is r["p_value"] is None for r in report["effects"])

    split = [(day, "weekday", p, f"b{i}") for i, p in enumerate(("AM", "AM", "PM"))]
    with pytest.raises(ValueError, match="one day cannot count as two independent blocks"):
        _freeze(_settings(split, WEEKDAY), traces)


def test_blocks_missing_a_stratum_withhold_only_the_weighted_interval() -> None:
    starts = [f"{d}T07:00:00Z" for d in DAYS] + [f"{DAYS[0]}T16:00:00Z"]
    traces = [_trace(s, lane=i) for i, s in enumerate(starts)]
    contexts = [(d, "weekday", "AM", f"day-{d[-1]}") for d in DAYS]
    contexts.append((DAYS[0], "weekday", "PM", "day-6"))
    report = _run(_freeze(_settings(contexts, WEEKDAY), traces), traces)
    weighted, am = _effect(report), _effect(report, "weekday/AM")
    assert report["method"]["complete_blocks"] is False
    assert weighted["status"] == "incomplete_blocks" and weighted["mean"] is not None
    assert weighted["lower"] is weighted["p_value"] is weighted["holm_p_value"] is None
    assert am["status"] == "available" and am["lower"] is not None
    assert _effect(report, "weekday/PM")["status"] == "too_few_blocks"


def test_site_units_and_task_classes_change_identity_and_outcomes() -> None:
    day = "2026-01-05"
    traces = [_trace(f"{day}T08:00:00Z")]
    settings = _settings([(day, "weekday", "AM", "day-1")], {"weekday/AM": 1.0})
    base = _freeze(settings, traces)
    sites = BASE["sites.csv"].replace(
        b"west,500050,5900050,180,1,2,", b"west,500050,5900050,180,2,2,"
    )
    wider = _freeze(settings, traces, sites=sites)
    tighter = _freeze(
        settings, traces, classes=BASE["classes.csv"].replace(b"200000,900,", b"200000,300,")
    )
    default = _freeze(settings, traces, classes=None)

    hashes = {p["protocol_sha256"] for p in (base, wider, tighter, default)}
    assert len(hashes) == 4
    units = {
        f["properties"]["site_id"]: f["properties"]["units"]
        for f in wider["sites_geojson"]["features"]
    }
    assert units == {"west": 2, "east": 2}
    speeds = [f["properties"]["unit_speed_mcycles_s"] for f in base["sites_geojson"]["features"]]
    assert speeds == [300, 1000]

    reports = [_run(p, traces) for p in (base, wider, tighter, default)]
    first, more_units, short_deadline, defaults = ({_key(r): r for r in x["runs"]} for x in reports)
    for key, run in first.items():
        # Capacity is not demand: one more unit keeps the arrivals but not the scenario.
        assert more_units[key]["tasks_sha256"] == run["tasks_sha256"]
        assert more_units[key]["scenario_sha256"] != run["scenario_sha256"]
        assert short_deadline[key]["tasks_sha256"] != run["tasks_sha256"]
        assert short_deadline[key]["scenario_sha256"] != run["scenario_sha256"]
    assert any(more_units[k]["on_time"] != r["on_time"] for k, r in first.items())
    assert any(short_deadline[k]["on_time"] < r["on_time"] for k, r in first.items())
    assert {r["task_class"] for r in reports[3]["class_counts"]} == {"T1", "T2", "T3"}
    assert defaults.keys() == first.keys()


SPARSE = (0, 5, 10, 15, 20, 3000, 3005, 3010, 3015, 3020)


def _hour(**changes: object) -> tuple[bytes, list[bytes]]:
    day = "2026-01-05"
    traces = [_trace(f"{day}T08:00:00Z", times=SPARSE)]
    values: dict[str, Any] = {"duration_s": 3600, "bin_s": 600, "rate": 0.5, **changes}
    return _settings([(day, "weekday", "AM", "day-1")], {"weekday/AM": 1.0}, **values), traces


def test_hour_long_sparse_horizon_runs_and_creates_no_tasks_across_the_gap() -> None:
    settings, traces = _hour()
    protocol = _freeze(settings, traces)
    report = _run(protocol, traces)
    assert report["qa"][0]["gaps"] == 2 and report["qa"][0]["spans"] == 4
    assert protocol["expected_tasks"] > 0
    offered: dict[int, int] = defaultdict(int)
    for cell in report["cells"]:
        offered[cell["bin_start_us"]] += cell["offered"]
    assert sorted(offered) == [600_000_000 * i for i in range(6)]
    assert offered[0] > 0 and offered[3_000_000_000] > 0
    assert [offered[600_000_000 * i] for i in range(1, 5)] == [0, 0, 0, 0]
    assert sum(offered.values()) == sum(r["offered"] for r in report["runs"])


def test_oversized_cell_and_tick_budgets_are_refused_before_simulation(
    no_simulation: None,
) -> None:
    settings, traces = _hour(bin_s=1, seeds_per_trace=10)
    with pytest.raises(ValueError, match="150,000 cell budget"):
        _freeze(settings, traces)

    rows = [BASE["sites.csv"].splitlines()[0].decode()]
    rows += [f"s{i:02},{500000 + 3 * i},5900050,180,1,2,300,1" for i in range(64)]
    settings, traces = _hour(seeds_per_trace=40)
    with pytest.raises(ValueError, match="12 million site-tick"):
        _freeze(settings, traces, sites=("\n".join(rows) + "\n").encode())

    # A protocol edited after a valid freeze is re-budgeted before any run.
    settings, traces = _hour(seeds_per_trace=10)
    protocol = _freeze(settings, traces)
    protocol["design"]["settings"]["bin_s"] = 1
    with pytest.raises(ValueError, match="150,000 cell budget"):
        _run(protocol, traces)


def test_mixed_sources_reordered_tampered_or_misdated_traces_are_refused(
    no_simulation: None,
) -> None:
    am, pm = "2026-07-06T07:00:00Z", "2026-07-06T16:00:00Z"
    contexts = [("2026-07-06", "weekday", p, "day-1") for p in ("AM", "PM")]
    settings = _settings(contexts, WEEKDAY, time_zone="Europe/London")
    with pytest.raises(ValueError, match="separate protocols for observed, simulated"):
        _freeze(settings, [_trace(am), _trace(pm, lane=1, source="simulated")])

    traces = [_trace(am), _trace(pm, lane=1)]
    protocol = _freeze(settings, traces)
    changed = "Protocol or trace identity changed"
    with pytest.raises(ValueError, match=changed):
        _run(protocol, traces[::-1])
    with pytest.raises(ValueError, match=changed):
        _run(protocol, [traces[0], _trace(pm, lane=2)])
    reweighted = json.loads(json.dumps(protocol))
    reweighted["design"]["settings"]["weights"] = {"weekday/AM": 0.5, "weekday/PM": 0.5}
    with pytest.raises(ValueError, match=changed):
        _run(reweighted, traces)
    tampered = traces[1].replace(b'"step_s":1', b'"step_s":2', 1)
    assert tampered != traces[1]
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        _run(protocol, [traces[0], tampered])

    # 23:30 UTC on 8 July is 9 July in London: the declared date must be local.
    late = [_trace(f"{DAYS[i]}T07:00:00Z", lane=i) for i in range(2)]
    late.append(_trace("2026-07-08T23:30:00Z", lane=2))
    misdated = [(d, "weekday", "AM", f"day-{d[-1]}") for d in DAYS]
    with pytest.raises(ValueError, match="Recorded date disagrees"):
        _freeze(_settings(misdated, {"weekday/AM": 1.0}, time_zone="Europe/London"), late)
    fixed = [*misdated[:2], ("2026-07-09", "weekday", "AM", "day-9")]
    assert _freeze(_settings(fixed, {"weekday/AM": 1.0}, time_zone="Europe/London"), late)


def _square(x0: float, x1: float) -> list[list[float]]:
    corners = [(x0, 5900000), (x1, 5900000), (x1, 5900100), (x0, 5900100), (x0, 5900000)]
    return [list(TO_DEGREES.transform(x, y)) for x, y in corners]


def _zones() -> bytes:
    def feature(zone_id: str, x0: float, x1: float) -> dict[str, Any]:
        return {
            "type": "Feature",
            "id": "owner-ref-9",
            "properties": {"zone_id": zone_id, "owner": "Jane Example", "note": "private note 17"},
            "geometry": {"type": "Polygon", "coordinates": [_square(x0, x1)]},
        }

    return _json(
        {
            "type": "FeatureCollection",
            "features": [feature("zone-w", 500000, 500100), feature("zone-e", 500100, 500200)],
        }
    )


def test_geojson_private_properties_never_reach_protocol_or_report() -> None:
    day = "2026-01-05"
    traces = [_trace(f"{day}T08:00:00Z")]
    settings = json.loads(_settings([(day, "weekday", "AM", "day-1")], {"weekday/AM": 1.0}))
    del settings["grid"]
    header, west, east = BASE["sites.csv"].splitlines()
    sites = header + b",zone_id\n" + west + b",zone-w\n" + east + b",\n"
    protocol = _freeze(_json(settings), traces, sites=sites, zones=_zones())
    report = _run(protocol, traces)

    for document in (protocol, report):
        text = json.dumps(document)
        assert not [secret for secret in PRIVATE if secret in text]
    for collection in (protocol["design"]["polygons"], report["zones_geojson"]):
        assert [f["properties"] for f in collection["features"]] == [
            {"zone_id": "zone-e"},
            {"zone_id": "zone-w"},
        ]
        assert all(set(f) == {"type", "properties", "geometry"} for f in collection["features"])
    located = {
        f["properties"]["site_id"]: f["properties"]["zone_id"]
        for f in protocol["sites_geojson"]["features"]
    }
    assert located == {"west": "zone-w", "east": "zone-e"}
    assert {c["zone_id"] for c in report["cells"]} == {"zone-e", "zone-w", "outside"}
    assert sum(c["offered"] for c in report["cells"] if c["zone_id"] == "zone-w") > 0
    assert not math.isnan(_effect(report)["mean"])

    swapped = header + b",zone_id\n" + west + b",zone-e\n" + east + b",\n"
    with pytest.raises(ValueError, match="Declared site zone disagrees"):
        _freeze(_json(settings), traces, sites=swapped, zones=_zones())
