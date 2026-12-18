"""End-to-end synthetic scientific and integrity oracles for urban siting v2."""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pytest

RunKey = tuple[int, int, str, int, str, bool]


@dataclass(frozen=True)
class _SitingBundle:
    files: dict[str, bytes]
    cut: dict[str, bytes]
    traces: tuple[bytes, ...]
    protocol: dict[str, Any]
    report: dict[str, Any]
    freeze_artifacts: dict[str, bytes]
    package: bytes
    verified: dict[str, Any]


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return (text + "\n").encode("utf-8")


def _ordered_traces(cut: Mapping[str, bytes]) -> tuple[bytes, ...]:
    names = sorted(k for k in cut if k.startswith("trace-") and k.endswith(".json"))
    assert names, "cut_windows must emit at least one trace-XX.json"
    return tuple(cut[name] for name in names)


def _window_ids(windows_csv: bytes) -> list[str]:
    reader = csv.DictReader(io.StringIO(windows_csv.decode("utf-8-sig"), newline=""))
    ids = [row["window_id"] for row in reader]
    assert ids, "windows.csv must declare at least one window_id"
    return ids


def _run_key(row: Mapping[str, Any]) -> RunKey:
    return (
        int(row["trace"]),
        int(row["seed"]),
        str(row["policy"]),
        int(row["age_ms"]),
        str(row["variant"]),
        bool(row["outage"]),
    )


def _holm(p_values: Sequence[float | None]) -> list[float | None]:
    """Holm step-down adjustment where None counts towards family size m."""
    m = len(p_values)
    present = sorted((val, idx) for idx, val in enumerate(p_values) if val is not None)
    adjusted: list[float | None] = [None] * m
    running = 0.0
    for rank, (val, idx) in enumerate(present):
        running = max(running, min(1.0, (m - rank) * val))
        adjusted[idx] = running
    return adjusted


def _execute_pipeline(
    files: dict[str, bytes],
    site_plans: Sequence[tuple[str, bytes]],
    *,
    classes: bytes | None = None,
    groups: bytes | None = None,
    min_spans: int | None = None,
) -> _SitingBundle:
    from traffictwin.urban.siting import freeze_siting, run_siting, validate_siting_report
    from traffictwin.urban.siting_package import export_siting, freeze_files, verify_siting
    from traffictwin.urban.windows import cut_windows

    settings_obj: dict[str, Any] = json.loads(files["settings.json"].decode("utf-8"))
    time_zone = str(settings_obj["time_zone"])
    cut = cut_windows(
        files["mobility.csv"],
        files["manifest.json"],
        files["windows.csv"],
        time_zone=time_zone,
    )
    traces = _ordered_traces(cut)
    protocol = freeze_siting(
        files["settings.json"],
        traces,
        site_plans,
        classes=classes,
        groups=groups,
        min_spans=min_spans,
    )
    report = run_siting(_json_bytes(protocol), traces)
    validate_siting_report(report)
    freeze_artifacts = freeze_files(protocol)
    package = export_siting(report)
    verified = verify_siting(package)
    return _SitingBundle(
        files=files,
        cut=cut,
        traces=traces,
        protocol=protocol,
        report=report,
        freeze_artifacts=freeze_artifacts,
        package=package,
        verified=verified,
    )


def _synthetic_manifest(start_utc: str) -> bytes:
    return _json_bytes(
        {
            "format": "traffictwin.mobility.v1",
            "source_class": "synthetic",
            "fleet_population": "Synthetic siting shuttles",
            "penetration": 1.0,
            "terms_reference": "Synthetic TrafficTwin siting oracle",
            "wall_clock_start_utc": start_utc,
            "gap_ceiling_s": 10,
            "speed_flag_mps": 25,
            "step_s": 1,
            "epsg": 32630,
            "coordinates": "xy",
        }
    )


def _stationary_mobility(
    dates: Sequence[str],
    vehicles: Sequence[tuple[str, float, float]],
    *,
    duration_s: int,
) -> bytes:
    """Create UTC samples strictly inside [08:00:00Z, 08:00:duration_s) with full hold."""
    lines = ["vehicle_id,t_utc,x_m,y_m"]
    offsets = [*range(0, duration_s - 1, 5), duration_s - 1]
    for day_idx, day in enumerate(dates, start=1):
        for offset in offsets:
            stamp = f"{day}T08:00:{offset:02d}Z"
            for vid, x_m, y_m in vehicles:
                # Independent days must differ in positions, even after ID removal.
                # A one-metre offset stays in the same zone and within the same discs.
                lines.append(f"{vid}-d{day_idx},{stamp},{x_m + day_idx - 1},{y_m}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _windows_csv(
    dates: Sequence[str],
    *,
    duration_s: int,
    prefix: str,
) -> bytes:
    lines = ["window_id,start_local,duration_s,day_type,period,block_id"]
    for idx, day in enumerate(dates, start=1):
        lines.append(f"{prefix}-{idx:02d},{day}T08:00:00,{duration_s},weekday,AM,day-{idx}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _settings_v2(
    dates: Sequence[str],
    *,
    duration_s: int,
    bin_s: int,
    columns: int,
    rate: float,
    seeds_per_trace: int,
    min_spans: int = 5,
) -> bytes:
    contexts = [
        {
            "recorded_date": day,
            "day_type": "weekday",
            "period": "AM",
            "block_id": f"day-{idx}",
        }
        for idx, day in enumerate(dates, start=1)
    ]
    return _json_bytes(
        {
            "format": "traffictwin.urban.settings.v2",
            "contexts": contexts,
            "weights": {"weekday/AM": 1.0},
            "time_zone": "Europe/London",
            "duration_s": duration_s,
            "bin_s": bin_s,
            "rate": rate,
            "seeds_per_trace": seeds_per_trace,
            "first_seed": 1,
            "ages_ms": [0],
            "policies": ["ingress", "least-loaded"],
            "grid": {
                "x_m": 500000,
                "y_m": 5900000,
                "size_m": 200,
                "columns": columns,
                "rows": 1,
            },
            "repetitions": 1000,
            "resampling_seed": 202612,
            "min_spans": min_spans,
        }
    )


def _sites_csv(rows: Sequence[tuple[str, float, float, float, int, int, int, int]]) -> bytes:
    header = "site_id,x_m,y_m,coverage_m,units,max_units,unit_speed_mcycles_s,waiting_spaces"
    body = [",".join(str(item) for item in row) for row in rows]
    return ("\n".join([header, *body]) + "\n").encode("utf-8")


@pytest.fixture(scope="module")
def example_bundle() -> _SitingBundle:
    from traffictwin.urban.siting_example import siting_files

    files = siting_files()
    plans = [
        ("baseline", files["baseline.csv"]),
        ("upgrade", files["upgrade.csv"]),
        ("extension", files["extension.csv"]),
    ]
    return _execute_pipeline(
        files,
        plans,
        classes=files["classes.csv"],
        groups=files["zone_groups.csv"],
    )


@pytest.fixture(scope="module")
def coverage_edge_bundle() -> _SitingBundle:
    """Vehicles at exact 100 m distance: coverage_m=99 (local) vs coverage_m=100 (V2I)."""
    dates = ("2026-01-05",)
    duration_s = 20
    vehicles = tuple((f"edge-{i}", 500150.0, 5900100.0) for i in range(4))
    classes_csv = (
        b"name,cycles,size_bytes,deadline_ms,weight\n"
        b"fast,60000000,10000,500,0.5\n"
        b"heavy,180000000,10000,500,0.5\n"
    )
    just_outside = _sites_csv([("west", 500050.0, 5900100.0, 99.0, 4, 4, 3000, 16)])
    at_edge = _sites_csv([("west", 500050.0, 5900100.0, 100.0, 4, 4, 3000, 16)])
    files = {
        "manifest.json": _synthetic_manifest("2026-01-05T08:00:00Z"),
        "mobility.csv": _stationary_mobility(dates, vehicles, duration_s=duration_s),
        "windows.csv": _windows_csv(dates, duration_s=duration_s, prefix="edge-win-private"),
        "settings.json": _settings_v2(
            dates,
            duration_s=duration_s,
            bin_s=10,
            columns=1,
            rate=1.0,
            seeds_per_trace=2,
            min_spans=3,
        ),
        "just_outside.csv": just_outside,
        "at_edge.csv": at_edge,
        "classes.csv": classes_csv,
    }
    return _execute_pipeline(
        files,
        [("just_outside", just_outside), ("at_edge", at_edge)],
        classes=classes_csv,
    )


@pytest.fixture(scope="module")
def five_day_inputs() -> dict[str, Any]:
    """Shared 5-day, 3-zone, 2-group synthetic inputs reused by multi-day oracles."""
    from traffictwin.urban.windows import cut_windows

    dates = ("2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09")
    duration_s = 10
    # r00c00: 8 vehicles (always covered); r00c01: 1 vehicle (newly covered);
    # r00c02: 2 vehicles (newly covered).
    vehicles = (
        tuple((f"z0-v{i}", 500100.0, 5900100.0) for i in range(8))
        + (("z1-v0", 500300.0, 5900100.0),)
        + tuple((f"z2-v{i}", 500500.0, 5900100.0) for i in range(2))
    )
    classes_csv = b"name,cycles,size_bytes,deadline_ms,weight\nheavy,180000000,10000,500,1.0\n"
    groups_csv = (
        b"zone_id,group_set,group\n"
        b"r00c00,corridor,mixed\n"
        b"r00c01,corridor,mixed\n"
        b"r00c02,corridor,solo\n"
    )
    baseline_csv = _sites_csv([("west", 500100.0, 5900100.0, 100.0, 4, 4, 3000, 16)])
    extension_csv = _sites_csv(
        [
            ("west", 500100.0, 5900100.0, 100.0, 4, 4, 3000, 16),
            ("mid", 500300.0, 5900100.0, 100.0, 4, 4, 3000, 16),
            ("east", 500500.0, 5900100.0, 100.0, 4, 4, 3000, 16),
        ]
    )
    files = {
        "manifest.json": _synthetic_manifest("2026-01-05T08:00:00Z"),
        "mobility.csv": _stationary_mobility(dates, vehicles, duration_s=duration_s),
        "windows.csv": _windows_csv(dates, duration_s=duration_s, prefix="canary-win-secret"),
        "settings.json": _settings_v2(
            dates,
            duration_s=duration_s,
            bin_s=10,
            columns=3,
            rate=1.5,
            seeds_per_trace=2,
            min_spans=5,
        ),
        "settings_single_seed.json": _settings_v2(
            dates,
            duration_s=duration_s,
            bin_s=10,
            columns=3,
            rate=1.5,
            seeds_per_trace=1,
            min_spans=5,
        ),
        "baseline.csv": baseline_csv,
        "extension.csv": extension_csv,
        "classes.csv": classes_csv,
        "zone_groups.csv": groups_csv,
    }
    cut = cut_windows(
        files["mobility.csv"],
        files["manifest.json"],
        files["windows.csv"],
        time_zone="Europe/London",
    )
    return {"files": files, "cut": cut, "traces": _ordered_traces(cut)}


@pytest.fixture(scope="module")
def five_day_bundle(five_day_inputs: dict[str, Any]) -> _SitingBundle:
    from traffictwin.urban.siting import freeze_siting, run_siting, validate_siting_report
    from traffictwin.urban.siting_package import export_siting, freeze_files, verify_siting

    files: dict[str, bytes] = five_day_inputs["files"]
    traces: tuple[bytes, ...] = five_day_inputs["traces"]
    protocol = freeze_siting(
        files["settings.json"],
        traces,
        [("baseline", files["baseline.csv"]), ("extension", files["extension.csv"])],
        classes=files["classes.csv"],
        groups=files["zone_groups.csv"],
    )
    report = run_siting(_json_bytes(protocol), traces)
    validate_siting_report(report)
    package = export_siting(report)
    return _SitingBundle(
        files=files,
        cut=five_day_inputs["cut"],
        traces=traces,
        protocol=protocol,
        report=report,
        freeze_artifacts=freeze_files(protocol),
        package=package,
        verified=verify_siting(package),
    )


@pytest.fixture(scope="module")
def identical_plan_bundle(five_day_inputs: dict[str, Any]) -> _SitingBundle:
    from traffictwin.urban.siting import freeze_siting, run_siting, validate_siting_report
    from traffictwin.urban.siting_package import export_siting, freeze_files, verify_siting

    files: dict[str, bytes] = five_day_inputs["files"]
    traces: tuple[bytes, ...] = five_day_inputs["traces"]
    protocol = freeze_siting(
        files["settings_single_seed.json"],
        traces,
        [("ref", files["baseline.csv"]), ("twin", files["baseline.csv"])],
        classes=files["classes.csv"],
        groups=files["zone_groups.csv"],
    )
    report = run_siting(_json_bytes(protocol), traces)
    validate_siting_report(report)
    package = export_siting(report)
    return _SitingBundle(
        files=files,
        cut=five_day_inputs["cut"],
        traces=traces,
        protocol=protocol,
        report=report,
        freeze_artifacts=freeze_files(protocol),
        package=package,
        verified=verify_siting(package),
    )


def _recompute_expected_tables(
    report: Mapping[str, Any],
) -> tuple[
    dict[tuple[str, str, str, str, str, int, str, int, str, bool], float | None],
    dict[tuple[str, str, str, str, str, str, str, int, str, bool], float | None],
]:
    """Recompute v2 trace_means and effects point estimates directly from v1 counts."""
    protocol = report["protocol"]
    reference = str(protocol["reference"])
    studies: dict[str, dict[str, Any]] = {
        str(item["plan"]): item["report"] for item in report["studies"]
    }
    ref_design = protocol["plans"][0]["protocol"]["design"]["settings"]
    contexts: list[dict[str, Any]] = ref_design["contexts"]
    weights: dict[str, float] = {k: float(v) for k, v in ref_design["weights"].items()}
    weight_total = math.fsum(weights.values())

    # Group membership: (group_set, group) -> set of zone_ids
    group_zones: dict[tuple[str, str], set[str]] = {}
    for entry in protocol["groups"]:
        group_zones.setdefault((str(entry["group_set"]), str(entry["group"])), set()).add(
            str(entry["zone_id"])
        )

    # Extract raw integer (offered, on_time) counts from each v1 plan report.
    overall_counts: dict[str, dict[RunKey, tuple[int, int]]] = {}
    zone_counts: dict[str, dict[str, dict[RunKey, tuple[int, int]]]] = {}
    all_zones: set[str] = set()
    for plan_name, v1_report in studies.items():
        overall_counts[plan_name] = {
            _run_key(row): (int(row["offered"]), int(row["on_time"])) for row in v1_report["runs"]
        }
        per_zone: dict[str, dict[RunKey, tuple[int, int]]] = {}
        for cell in v1_report["cells"]:
            zone_id = str(cell["zone_id"])
            all_zones.add(zone_id)
            rk = _run_key(cell)
            prev_off, prev_on = per_zone.setdefault(zone_id, {}).get(rk, (0, 0))
            per_zone[zone_id][rk] = (
                prev_off + int(cell["offered"]),
                prev_on + int(cell["on_time"]),
            )
        zone_counts[plan_name] = per_zone

    ref_keys = list(overall_counts[reference])
    seeds_by_trace: dict[int, list[int]] = {}
    for rk in ref_keys:
        seeds_by_trace.setdefault(rk[0], []).append(rk[1])
    seeds_by_trace = {t: sorted(set(vals)) for t, vals in seeds_by_trace.items()}
    policies = sorted({rk[2] for rk in ref_keys})
    conditions = sorted({(rk[3], rk[4], rk[5]) for rk in ref_keys})

    strata_blocks: dict[str, dict[str, list[int]]] = {}
    for trace_idx, ctx in enumerate(contexts, start=1):
        stratum = f"{ctx['day_type']}/{ctx['period']}"
        strata_blocks.setdefault(stratum, {}).setdefault(str(ctx["block_id"]), []).append(trace_idx)

    def _pooled_counts(
        plan_name: str, scope: str, zone_id: str, group_set: str, group: str
    ) -> dict[RunKey, tuple[int, int]]:
        if scope == "overall":
            return overall_counts[plan_name]
        if scope == "zone":
            return zone_counts[plan_name][zone_id]
        members = group_zones[(group_set, group)]
        pooled: dict[RunKey, tuple[int, int]] = {}
        for rk in ref_keys:
            off = sum(zone_counts[plan_name][z][rk][0] for z in members)
            on = sum(zone_counts[plan_name][z][rk][1] for z in members)
            pooled[rk] = (off, on)
        return pooled

    scopes: list[tuple[str, str, str, str]] = [("overall", "", "", "")]
    scopes.extend(("zone", z, "", "") for z in sorted(all_zones))
    scopes.extend(("group", "", gs, g) for gs, g in sorted(group_zones))

    expected_tm: dict[tuple[str, str, str, str, str, int, str, int, str, bool], float | None] = {}
    expected_ef: dict[tuple[str, str, str, str, str, str, str, int, str, bool], float | None] = {}

    candidate_plans = [str(item["plan"]) for item in report["studies"] if item["plan"] != reference]
    for plan_name in candidate_plans:
        for scope, zone_id, group_set, group in scopes:
            ref_tot = _pooled_counts(reference, scope, zone_id, group_set, group)
            cand_tot = _pooled_counts(plan_name, scope, zone_id, group_set, group)
            for age_ms, variant, outage in conditions:
                for policy in policies:
                    per_trace: dict[int, float | None] = {}
                    for trace_idx in range(1, len(contexts) + 1):
                        diffs: list[float] = []
                        valid = True
                        for seed in seeds_by_trace[trace_idx]:
                            rk: RunKey = (trace_idx, seed, policy, age_ms, variant, outage)
                            c_off, c_on = cand_tot[rk]
                            r_off, r_on = ref_tot[rk]
                            if c_off == 0 or r_off == 0:
                                valid = False
                                break
                            diffs.append(c_on / c_off - r_on / r_off)
                        val = math.fsum(diffs) / len(diffs) if valid else None
                        per_trace[trace_idx] = val
                        expected_tm[
                            (
                                plan_name,
                                scope,
                                zone_id,
                                group_set,
                                group,
                                trace_idx,
                                policy,
                                age_ms,
                                variant,
                                outage,
                            )
                        ] = val

                    stratum_means: dict[str, float | None] = {}
                    for stratum, blocks in sorted(strata_blocks.items()):
                        b_means: list[float | None] = []
                        for members in blocks.values():
                            vals = [per_trace[t] for t in members]
                            if any(v is None for v in vals):
                                b_means.append(None)
                            else:
                                b_means.append(
                                    math.fsum(v for v in vals if v is not None) / len(vals)
                                )
                        s_val = (
                            None
                            if any(v is None for v in b_means)
                            else math.fsum(v for v in b_means if v is not None) / len(b_means)
                        )
                        stratum_means[stratum] = s_val
                        expected_ef[
                            (
                                plan_name,
                                scope,
                                zone_id,
                                group_set,
                                group,
                                stratum,
                                policy,
                                age_ms,
                                variant,
                                outage,
                            )
                        ] = s_val

                    weighted_val = (
                        None
                        if any(v is None for v in stratum_means.values())
                        else math.fsum(
                            weights[s] * v for s, v in stratum_means.items() if v is not None
                        )
                        / weight_total
                    )
                    expected_ef[
                        (
                            plan_name,
                            scope,
                            zone_id,
                            group_set,
                            group,
                            "",
                            policy,
                            age_ms,
                            variant,
                            outage,
                        )
                    ] = weighted_val

    return expected_tm, expected_ef


def test_coverage_edge_local_vs_v2i_and_on_time(coverage_edge_bundle: _SitingBundle) -> None:
    """Oracle 1: 100 m distance falls back to local at 99 m and switches to V2I at 100 m."""
    report = coverage_edge_bundle.report
    protocol = coverage_edge_bundle.protocol
    studies = {str(item["plan"]): item["report"] for item in report["studies"]}
    service = {(str(row["plan"]), _run_key(row)): row for row in report["service"]}

    for run in studies["just_outside"]["runs"]:
        rk = _run_key(run)
        svc = service[("just_outside", rk)]
        offered = int(run["offered"])
        assert offered > 0
        assert int(svc["offered_local"]) == offered
        assert int(svc["offered_v2i"]) == 0
        assert int(svc["local_on_time"]) == int(run["on_time"])
        assert int(run["on_time"]) < offered

    for run in studies["at_edge"]["runs"]:
        rk = _run_key(run)
        svc = service[("at_edge", rk)]
        offered = int(run["offered"])
        assert offered > 0
        assert int(svc["offered_local"]) == 0
        assert int(svc["offered_v2i"]) == offered
        assert int(svc["local_on_time"]) == 0
        assert int(run["on_time"]) == offered

    # Heavy class (600 ms local vs 500 ms deadline) fails locally but succeeds on V2I.
    outside_heavy = [
        row for row in studies["just_outside"]["class_counts"] if row["task_class"] == "heavy"
    ]
    edge_heavy = [row for row in studies["at_edge"]["class_counts"] if row["task_class"] == "heavy"]
    assert outside_heavy and all(int(row["on_time"]) == 0 for row in outside_heavy)
    assert edge_heavy and all(int(row["on_time"]) == int(row["offered"]) for row in edge_heavy)

    outside_support = [
        row for row in protocol["support"] if row["plan"] == "just_outside" and row["span_s"] > 0
    ]
    edge_support = [
        row for row in protocol["support"] if row["plan"] == "at_edge" and row["span_s"] > 0
    ]
    assert outside_support and all(float(row["covered_s"]) == 0.0 for row in outside_support)
    assert edge_support and all(
        math.isclose(float(row["covered_s"]), float(row["span_s"]), rel_tol=0.0, abs_tol=1e-9)
        for row in edge_support
    )

    overall_effects = [
        row for row in report["effects"] if row["scope"] == "overall" and row["stratum"] == ""
    ]
    assert overall_effects
    assert all(row["mean"] is not None and float(row["mean"]) > 0.0 for row in overall_effects)


def test_out_of_range_zone_local_before_and_v2i_after_new_site(
    five_day_bundle: _SitingBundle,
) -> None:
    """Oracle 2: out-of-range zones run locally before a new site and switch to V2I after."""
    report = five_day_bundle.report
    protocol = five_day_bundle.protocol
    studies = {str(item["plan"]): item["report"] for item in report["studies"]}

    for zone_id, new_site in (("r00c01", "mid"), ("r00c02", "east")):
        base_cells = [
            cell
            for cell in studies["baseline"]["cells"]
            if cell["zone_id"] == zone_id and int(cell["offered"]) > 0
        ]
        ext_cells = [
            cell
            for cell in studies["extension"]["cells"]
            if cell["zone_id"] == zone_id and int(cell["offered"]) > 0
        ]
        assert base_cells, f"expected offered tasks in {zone_id} under baseline"
        assert ext_cells, f"expected offered tasks in {zone_id} under extension"
        assert all(cell["ingress"] == "" for cell in base_cells)
        assert all(int(cell["on_time"]) == 0 for cell in base_cells)
        assert all(cell["ingress"] == new_site for cell in ext_cells)
        assert all(int(cell["on_time"]) == int(cell["offered"]) for cell in ext_cells)

        base_sup = [
            row
            for row in protocol["support"]
            if row["plan"] == "baseline" and row["zone_id"] == zone_id
        ]
        ext_sup = [
            row
            for row in protocol["support"]
            if row["plan"] == "extension" and row["zone_id"] == zone_id
        ]
        assert base_sup and all(float(row["covered_s"]) == 0.0 for row in base_sup)
        assert ext_sup and all(
            math.isclose(float(row["covered_s"]), float(row["span_s"]), rel_tol=0.0, abs_tol=1e-9)
            and float(row["span_s"]) > 0.0
            for row in ext_sup
        )

    ext_service = [row for row in report["service"] if row["plan"] == "extension"]
    base_service = [row for row in report["service"] if row["plan"] == "baseline"]
    assert base_service and all(int(row["offered_local"]) > 0 for row in base_service)
    assert ext_service and all(
        int(row["offered_local"]) == 0 and int(row["offered_v2i"]) > 0 for row in ext_service
    )

    for site_id in ("mid", "east"):
        loads = [
            row
            for row in report["site_load"]
            if row["plan"] == "extension" and row["site_id"] == site_id
        ]
        assert loads and sum(int(row["arrivals"]) for row in loads) > 0
        assert sum(int(row["admitted"]) for row in loads) > 0
        assert sum(int(row["on_time"]) for row in loads) > 0


def test_exact_denominators_and_task_identities_across_plans(
    example_bundle: _SitingBundle,
) -> None:
    """Oracle 3: matched runs across all plans share exact tasks_sha256 and offered denominators."""
    report = example_bundle.report
    studies = {str(item["plan"]): item["report"] for item in report["studies"]}
    reference = str(report["protocol"]["reference"])
    assert len(studies) >= 2

    ref_runs = {_run_key(row): row for row in studies[reference]["runs"]}
    ref_zone_offered: dict[tuple[RunKey, str], int] = {}
    for cell in studies[reference]["cells"]:
        key = (_run_key(cell), str(cell["zone_id"]))
        ref_zone_offered[key] = ref_zone_offered.get(key, 0) + int(cell["offered"])

    for plan_name, v1_report in studies.items():
        plan_runs = {_run_key(row): row for row in v1_report["runs"]}
        assert set(plan_runs) == set(ref_runs), f"run grid mismatch in {plan_name}"
        for rk, ref_row in ref_runs.items():
            cand_row = plan_runs[rk]
            assert cand_row["tasks_sha256"] == ref_row["tasks_sha256"]
            assert int(cand_row["offered"]) == int(ref_row["offered"])

        plan_zone_offered: dict[tuple[RunKey, str], int] = {}
        for cell in v1_report["cells"]:
            key = (_run_key(cell), str(cell["zone_id"]))
            plan_zone_offered[key] = plan_zone_offered.get(key, 0) + int(cell["offered"])
        assert plan_zone_offered == ref_zone_offered

    service_index = {(str(row["plan"]), _run_key(row)): row for row in report["service"]}
    for plan_name, v1_report in studies.items():
        for run in v1_report["runs"]:
            rk = _run_key(run)
            svc = service_index[(plan_name, rk)]
            assert int(svc["offered_local"]) + int(svc["offered_v2i"]) == int(run["offered"])


def test_preflight_expected_exposure_per_trace(
    example_bundle: _SitingBundle,
    five_day_bundle: _SitingBundle,
) -> None:
    """Oracle 4: preflight support exposure and expected_tasks match decoded trace presence."""
    from traffictwin.env.model import MICROSECONDS
    from traffictwin.urban.mobility import decode_trace

    for bundle in (example_bundle, five_day_bundle):
        protocol = bundle.protocol
        assert protocol["format"] == "traffictwin.urban.protocol.v2"
        assert protocol["evidence"] == "SIMULATED_EXPLORATORY"
        first_design = protocol["plans"][0]["protocol"]["design"]["settings"]
        duration_s = int(first_design["duration_s"])
        rate = float(first_design["rate"])
        min_spans = int(protocol["min_spans"])
        horizon_us = duration_s * MICROSECONDS

        presence_by_trace: dict[int, float] = {}
        for idx, raw_trace in enumerate(bundle.traces, start=1):
            trace = decode_trace(raw_trace).trace
            total_us = sum(
                max(0, min(trace.presence_us(v)[1], horizon_us) - trace.presence_us(v)[0])
                for v in trace.vehicles
            )
            presence_by_trace[idx] = total_us / MICROSECONDS

        by_plan_trace: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for row in protocol["support"]:
            span_s = float(row["span_s"])
            covered_s = float(row["covered_s"])
            expected_tasks = float(row["expected_tasks"])
            spans = int(row["spans"])
            assert 0.0 <= covered_s <= span_s + 1e-9
            assert math.isclose(expected_tasks, span_s * rate, rel_tol=1e-9, abs_tol=1e-9)
            assert bool(row["low_support"]) is (spans < min_spans)
            by_plan_trace.setdefault((str(row["plan"]), int(row["trace"])), []).append(row)

        plan_names = [str(item["plan"]) for item in protocol["plans"]]
        for plan_name in plan_names:
            for trace_idx, expected_s in presence_by_trace.items():
                rows = by_plan_trace[(plan_name, trace_idx)]
                sum_span_s = math.fsum(float(r["span_s"]) for r in rows)
                sum_expected = math.fsum(float(r["expected_tasks"]) for r in rows)
                assert math.isclose(sum_span_s, expected_s, rel_tol=1e-9, abs_tol=1e-9)
                assert math.isclose(sum_expected, expected_s * rate, rel_tol=1e-9, abs_tol=1e-9)

        assert int(protocol["run_count"]) == sum(
            int(item["protocol"]["run_count"]) for item in protocol["plans"]
        )
        assert int(protocol["expected_tasks"]) == sum(
            int(item["protocol"]["expected_tasks"]) for item in protocol["plans"]
        )
        assert {"protocol.json", "support.csv", "resolution.json"} <= set(bundle.freeze_artifacts)
        support_rows = list(
            csv.DictReader(
                io.StringIO(bundle.freeze_artifacts["support.csv"].decode("utf-8"), newline="")
            )
        )
        assert len(support_rows) == len(protocol["support"])


def test_identical_second_plan_zero_for_every_available_effect(
    identical_plan_bundle: _SitingBundle,
) -> None:
    """Oracle 5: a second identical site plan yields exact zero for every available effect."""
    report = identical_plan_bundle.report
    available = [row for row in report["effects"] if row["status"] == "available"]
    assert available, "5-day identical plan study must produce available effects"
    assert {"overall", "zone", "group"} <= {str(row["scope"]) for row in available}

    for row in available:
        assert row["mean"] == 0.0
        assert row["lower"] == 0.0
        assert row["upper"] == 0.0
        assert row["p_value"] == 1.0
        if row["stratum"] == "":
            assert row["holm_p_value"] == 1.0
        else:
            assert row["holm_p_value"] is None

    for row in report["trace_means"]:
        if row["mean"] is not None:
            assert row["mean"] == 0.0


def test_five_day_resolution_min_p_and_lower_bound(
    five_day_bundle: _SitingBundle,
    example_bundle: _SitingBundle,
) -> None:
    """Oracle 6: 5 complete days yield min_p = 0.0625 and no available p-value is smaller."""
    resolution = five_day_bundle.protocol["resolution"]
    assert int(resolution["n_blocks"]) == 5
    assert resolution["complete_blocks"] is True
    assert resolution["min_p"] is not None
    assert math.isclose(float(resolution["min_p"]), 0.0625, rel_tol=0.0, abs_tol=1e-12)
    assert isinstance(resolution["method"], str) and resolution["method"]
    assert isinstance(resolution["note"], str) and resolution["note"]

    available = [row for row in five_day_bundle.report["effects"] if row["status"] == "available"]
    assert available
    p_values = [float(row["p_value"]) for row in available]
    assert all(p >= 0.0625 - 1e-12 for p in p_values)
    assert any(math.isclose(p, 0.0625, rel_tol=0.0, abs_tol=1e-12) for p in p_values)

    ex_min_p = example_bundle.protocol["resolution"]["min_p"]
    if ex_min_p is not None:
        ex_available = [
            row for row in example_bundle.report["effects"] if row["status"] == "available"
        ]
        assert all(float(row["p_value"]) >= float(ex_min_p) - 1e-12 for row in ex_available)


def test_three_way_holm_families(five_day_bundle: _SitingBundle) -> None:
    """Oracle 7: Holm adjustment runs separately over overall, zone, and group weighted families."""
    report = five_day_bundle.report
    resolution = five_day_bundle.protocol["resolution"]
    assert isinstance(resolution["families"], list)
    assert len(resolution["families"]) == 3

    effects = report["effects"]
    family_sizes: dict[str, int] = {}
    for scope in ("overall", "zone", "group"):
        family = [row for row in effects if row["scope"] == scope and row["stratum"] == ""]
        assert family, f"expected weighted rows for scope={scope}"
        family_sizes[scope] = len(family)
        expected_holm = _holm(
            [None if row["p_value"] is None else float(row["p_value"]) for row in family]
        )
        for row, expected in zip(family, expected_holm, strict=True):
            if expected is None:
                assert row["holm_p_value"] is None
            else:
                assert row["holm_p_value"] is not None
                assert math.isclose(
                    float(row["holm_p_value"]), expected, rel_tol=1e-12, abs_tol=1e-12
                )

    for row in effects:
        if row["stratum"] != "":
            assert row["holm_p_value"] is None

    # Biting check: overall Holm p-value must reflect m_overall, not the combined 3-scope pool.
    overall_weighted = [
        row
        for row in effects
        if row["scope"] == "overall" and row["stratum"] == "" and row["status"] == "available"
    ]
    assert overall_weighted
    total_m = sum(family_sizes.values())
    assert total_m > family_sizes["overall"]
    min_overall_holm = min(float(row["holm_p_value"]) for row in overall_weighted)
    min_overall_raw = min(float(row["p_value"]) for row in overall_weighted)
    assert min_overall_holm < min(1.0, total_m * min_overall_raw) - 1e-9


def test_group_pooling_versus_unweighted_zone_mean(five_day_bundle: _SitingBundle) -> None:
    """Oracle 8: group estimates pool raw counts across member zones rather than averaging zones."""
    report = five_day_bundle.report
    expected_tm, expected_ef = _recompute_expected_tables(report)

    mixed_effects = [
        row
        for row in report["effects"]
        if row["scope"] == "group"
        and row["group_set"] == "corridor"
        and row["group"] == "mixed"
        and row["stratum"] == ""
    ]
    assert mixed_effects

    for row in mixed_effects:
        policy = str(row["policy"])
        age_ms = int(row["age_ms"])
        variant = str(row["variant"])
        outage = bool(row["outage"])
        plan = str(row["plan"])
        key = (plan, "group", "", "corridor", "mixed", "", policy, age_ms, variant, outage)
        pooled_expected = expected_ef[key]
        assert pooled_expected is not None and row["mean"] is not None
        assert math.isclose(float(row["mean"]), pooled_expected, rel_tol=1e-12, abs_tol=1e-12)

        z0_mean = expected_ef[(plan, "zone", "r00c00", "", "", "", policy, age_ms, variant, outage)]
        z1_mean = expected_ef[(plan, "zone", "r00c01", "", "", "", policy, age_ms, variant, outage)]
        assert z0_mean is not None and z1_mean is not None
        unweighted_zone_mean = 0.5 * (z0_mean + z1_mean)
        assert abs(float(row["mean"]) - unweighted_zone_mean) > 0.2

    mixed_tm = [
        row
        for row in report["trace_means"]
        if row["scope"] == "group" and row["group_set"] == "corridor" and row["group"] == "mixed"
    ]
    assert mixed_tm
    for row in mixed_tm:
        key_tm = (
            str(row["plan"]),
            "group",
            "",
            "corridor",
            "mixed",
            int(row["trace"]),
            str(row["policy"]),
            int(row["age_ms"]),
            str(row["variant"]),
            bool(row["outage"]),
        )
        expected_val = expected_tm[key_tm]
        assert expected_val is not None and row["mean"] is not None
        assert math.isclose(float(row["mean"]), expected_val, rel_tol=1e-12, abs_tol=1e-12)


def test_plan_deltas_recomputed_directly_from_v1_counts(
    example_bundle: _SitingBundle,
    five_day_bundle: _SitingBundle,
) -> None:
    """Oracle 9: v2 trace_means and effects match direct recomputation from v1 plan counts."""
    for bundle in (example_bundle, five_day_bundle):
        report = bundle.report
        reference = str(report["protocol"]["reference"])
        expected_tm, expected_ef = _recompute_expected_tables(report)

        assert len(report["trace_means"]) == len(expected_tm)
        for row in report["trace_means"]:
            assert row["reference"] == reference
            assert row["plan"] != reference
            scope = str(row["scope"])
            if scope == "group":
                assert row["group_set"] and row["group"]
                assert row["zone_id"] == ""
            else:
                assert row["group_set"] == "" and row["group"] == ""
                if scope == "overall":
                    assert row["zone_id"] == ""
                else:
                    assert row["zone_id"]
            key_tm = (
                str(row["plan"]),
                scope,
                str(row["zone_id"]),
                str(row["group_set"]),
                str(row["group"]),
                int(row["trace"]),
                str(row["policy"]),
                int(row["age_ms"]),
                str(row["variant"]),
                bool(row["outage"]),
            )
            expected_val = expected_tm[key_tm]
            if expected_val is None:
                assert row["mean"] is None
            else:
                assert row["mean"] is not None
                assert math.isclose(float(row["mean"]), expected_val, rel_tol=1e-12, abs_tol=1e-12)

        assert len(report["effects"]) == len(expected_ef)
        for row in report["effects"]:
            assert row["reference"] == reference
            assert row["plan"] != reference
            scope = str(row["scope"])
            if scope == "group":
                assert row["group_set"] and row["group"]
                assert row["zone_id"] == ""
            else:
                assert row["group_set"] == "" and row["group"] == ""
            key_ef = (
                str(row["plan"]),
                scope,
                str(row["zone_id"]),
                str(row["group_set"]),
                str(row["group"]),
                str(row["stratum"]),
                str(row["policy"]),
                int(row["age_ms"]),
                str(row["variant"]),
                bool(row["outage"]),
            )
            expected_val = expected_ef[key_ef]
            if expected_val is None:
                assert row["mean"] is None
            else:
                assert row["mean"] is not None
                assert math.isclose(float(row["mean"]), expected_val, rel_tol=1e-12, abs_tol=1e-12)


def _tamper_one_byte(package_bytes: bytes, member_name: str) -> bytes:
    """Return a copy of the ZIP with exactly one byte flipped in member_name's data."""
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(package_bytes), mode="r") as src,
        zipfile.ZipFile(out, mode="w") as dst,
    ):
        names = src.namelist()
        assert member_name in names, f"{member_name} missing from siting package"
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == member_name:
                header, sep, body = data.partition(b"\n")
                assert body, f"{member_name} must contain at least one data row"
                pos = next(
                    (idx for idx, byte in enumerate(body) if ord("0") <= byte <= ord("9")),
                    0,
                )
                original = body[pos]
                replacement = ord("1") if original == ord("0") else ord("0")
                mutated_body = body[:pos] + bytes([replacement]) + body[pos + 1 :]
                mutated = header + sep + mutated_body
                assert len(mutated) == len(data)
                assert sum(a != b for a, b in zip(data, mutated, strict=True)) == 1
                data = mutated
            dst.writestr(info, data)
    return out.getvalue()


def test_package_site_load_one_byte_tamper_and_no_private_identifiers(
    example_bundle: _SitingBundle,
    five_day_bundle: _SitingBundle,
) -> None:
    """Oracle 10: site_load.csv one-byte tamper is refused; no span- or window_id leaks."""
    from traffictwin.urban.siting_package import verify_siting

    verified = example_bundle.verified
    assert verified["valid"] is True
    assert verified["report_sha256"] == example_bundle.report["report_sha256"]
    assert verified["protocol_sha256"] == example_bundle.protocol["protocol_sha256"]
    assert verified["evidence"] == "SIMULATED_EXPLORATORY"
    assert int(verified["plans"]) == len(example_bundle.report["studies"])
    assert int(verified["runs"]) == int(example_bundle.protocol["run_count"])
    assert isinstance(verified["format"], str) and verified["format"]

    tampered = _tamper_one_byte(example_bundle.package, "site_load.csv")
    with pytest.raises(ValueError):
        verify_siting(tampered)

    for bundle in (example_bundle, five_day_bundle):
        forbidden = ["span-", *_window_ids(bundle.files["windows.csv"])]
        report_text = json.dumps(bundle.report, sort_keys=True, allow_nan=False)
        for token in forbidden:
            assert token not in report_text, f"private token leaked in report: {token!r}"

        for name, raw in bundle.freeze_artifacts.items():
            for token in forbidden:
                assert token.encode("utf-8") not in raw, (
                    f"private token leaked in freeze artifact {name}: {token!r}"
                )

        with zipfile.ZipFile(io.BytesIO(bundle.package), mode="r") as archive:
            for member in archive.namelist():
                raw = archive.read(member)
                for token in forbidden:
                    assert token.encode("utf-8") not in raw, (
                        f"private token leaked in package member {member}: {token!r}"
                    )
