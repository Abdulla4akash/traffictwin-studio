"""Unit tests for the optional deep consistency audit of urban study reports.

Reports come from the real pipeline on tiny synthetic example inputs:
``api.example_files`` -> ``import_local`` -> ``freeze_urban`` -> ``run_urban``.
Negative cases edit a report and re-seal every digest, as a forger would, so
``verify_package`` accepts them and only the audit can refuse them.
"""

from __future__ import annotations

import copy
import functools
import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from traffictwin.env.study_plan import digest
from traffictwin.urban import api, audit
from traffictwin.urban.audit import LIMITATIONS, audit_package, audit_report
from traffictwin.urban.inference import CELL_KEYS, RUN_KEYS, TraceContext, blocked_effects
from traffictwin.urban.package import export_package, load_verified_report, verify_package

pytest.importorskip("pyproj")  # Every manifest EPSG is checked with pyproj.

DATES = ("2026-01-05", "2026-01-06", "2026-01-07")
REASON = re.compile(r"[A-Za-z_]+(?:\[[0-9]+\])?: [A-Za-z_ ,'-]+")
Edit = Callable[[dict[str, Any]], None]


def _run(files: dict[str, bytes], dates: tuple[str, ...]) -> dict[str, Any]:
    traces = []
    for shift, day in enumerate(dates):
        mobility = files["mobility.csv"].decode().replace(DATES[0], day)
        for y in (5_900_050, 5_900_052):  # Distinct days need distinct traces.
            mobility = mobility.replace(f",{y}", f",{y + 3 * shift}")
        manifest = files["manifest.json"].decode().replace(DATES[0], day)
        traces.append(api.import_local(mobility.encode(), manifest.encode())[0])
    protocol = api.freeze_urban(
        files["settings.json"], traces, files["sites.csv"], classes=files["classes.csv"]
    )
    return api.run_urban(json.dumps(protocol).encode(), traces)


@functools.cache
def _single() -> dict[str, Any]:
    """The shipped example: one trace, two policies, two ages, no outage."""
    return _run(api.example_files(), DATES[:1])


@functools.cache
def _blocks() -> dict[str, Any]:
    """Three independent days, three policies and an outage, so intervals are available."""
    files = api.example_files()
    settings = json.loads(files["settings.json"])
    settings.update(
        contexts=[
            {"recorded_date": day, "day_type": "weekday", "period": "AM", "block_id": f"day-{i}"}
            for i, day in enumerate(DATES, 1)
        ],
        ages_ms=[0],
        policies=["ingress", "least-loaded", "random"],
        outages=[{"rsu_id": "east", "start_us": 0, "end_us": 10_000_000}],
        repetitions=1000,
    )
    files["settings.json"] = json.dumps(settings).encode()
    return _run(files, DATES)


def _seal(report: dict[str, Any]) -> dict[str, Any]:
    """Re-hash the protocol, then the report."""
    frozen = report["protocol"]
    body = {key: value for key, value in frozen.items() if key != "protocol_sha256"}
    frozen["protocol_sha256"] = digest(body)
    body = {key: value for key, value in report.items() if key != "report_sha256"}
    return {**body, "report_sha256": digest(body)}


def _recompute(report: dict[str, Any]) -> None:
    """Refresh effects, trace means and method from the tables, as a careful forger would."""
    settings = report["protocol"]["design"]["settings"]
    report.update(
        blocked_effects(
            [{key: row[key] for key in RUN_KEYS} for row in report["runs"]],
            [{key: row[key] for key in CELL_KEYS} for row in report["cells"]],
            contexts=[TraceContext(**item) for item in settings["contexts"]],
            weights=settings["weights"],
            baseline=settings["policies"][0],
            repetitions=settings["repetitions"],
            seed=settings["resampling_seed"],
        )
    )


def _forged(edit: Edit, report: dict[str, Any] | None = None) -> dict[str, Any]:
    forged = copy.deepcopy(report if report is not None else _blocks())
    edit(forged)
    return _seal(forged)


def _rate(row: dict[str, Any]) -> None:
    row["on_time_rate"] = row["on_time"] / row["offered"] if row["offered"] else None
    if "status" in row:
        row["status"] = "complete" if row["offered"] else "no_offers"


def _busy(report: dict[str, Any], table: str) -> dict[str, Any]:
    return next(row for row in report[table] if row["offered"] >= 2 and row["on_time"] >= 1)


# Positive cases ---------------------------------------------------------------------


def test_fixtures_are_real_and_cover_the_interesting_branches() -> None:
    single, blocks = _single(), _blocks()
    assert _seal(copy.deepcopy(blocks)) == blocks  # Negatives fail only by their edit.
    assert {row["status"] for row in blocks["effects"]} >= {"available"}
    assert any(row["holm_p_value"] is not None for row in blocks["effects"])
    assert {row["outage"] for row in blocks["runs"]} == {False, True}
    assert any(row["dropped_rsu_unavailable"] for row in blocks["cells"])
    assert any(row["ingress"] == "" and row["offered"] == 0 for row in blocks["cells"])
    assert len(single["runs"]) == 8 and len(blocks["runs"]) == 36


@pytest.mark.parametrize("fixture", [_single, _blocks])
def test_real_reports_pass_with_a_compact_json_summary(
    fixture: Callable[[], dict[str, Any]],
) -> None:
    report = fixture()
    before = copy.deepcopy(report)
    summary = audit_report(report)
    assert report == before  # The audit never edits its input.
    assert summary == {
        "valid": True,
        "report_sha256": report["report_sha256"],
        "protocol_sha256": report["protocol"]["protocol_sha256"],
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "runs": len(report["runs"]),
        "cells": len(report["cells"]),
        "class_counts": len(report["class_counts"]),
        "effects": len(report["effects"]),
        "trace_means": len(report["trace_means"]),
        "checks": list(audit.CHECKS),
        "limitations": LIMITATIONS,
    }
    assert json.loads(json.dumps(summary, allow_nan=False)) == summary
    for claim in ("consistency", "authenticity", "truth", "no study is executed"):
        assert claim in summary["limitations"]


@pytest.mark.parametrize("fixture", [_single, _blocks])
def test_package_audit_uses_the_byte_exact_verified_report(
    fixture: Callable[[], dict[str, Any]],
) -> None:
    report = fixture()
    raw = export_package(report)
    rebuilt = load_verified_report(raw)
    assert rebuilt == report and json.dumps(rebuilt, sort_keys=True) == json.dumps(
        report, sort_keys=True
    )
    assert export_package(rebuilt) == raw
    assert audit_package(raw) == audit_report(report)
    identity = verify_package(raw)  # Standard verification is unchanged.
    assert identity["report_sha256"] == report["report_sha256"] and identity["valid"] is True


def test_load_verified_report_refuses_what_verify_refuses() -> None:
    raw = bytearray(export_package(_single()))
    raw[len(raw) // 2] ^= 1
    with pytest.raises(ValueError):
        verify_package(bytes(raw))
    with pytest.raises(ValueError):
        load_verified_report(bytes(raw))
    with pytest.raises(ValueError):
        audit_package(bytes(raw))


def test_row_order_does_not_change_the_audit() -> None:
    def shuffle(report: dict[str, Any]) -> None:
        for name in ("runs", "cells", "class_counts"):
            rows = report[name]
            rows[:] = rows[1::2][::-1] + rows[::2]  # Deterministic interleave and reversal.

    report = _forged(shuffle)
    assert audit_report(report)["valid"] is True


def test_a_consistent_fabrication_passes_so_the_audit_claims_no_authenticity() -> None:
    def fabricate(report: dict[str, Any]) -> None:
        run = next(r for r in report["runs"] if r["policy"] == "random" and r["on_time"] >= 1)
        key = {name: run[name] for name in audit.KEY}

        def lower(row: dict[str, Any]) -> bool:
            if all(row[name] == value for name, value in key.items()) and row["on_time"] >= 1:
                row["on_time"] -= 1
                _rate(row)
                return True
            return False

        lower(run)
        next(row for row in report["class_counts"] if lower(row))
        next(row for row in report["cells"] if lower(row))
        _recompute(report)

    forged = _forged(fabricate)
    assert forged["effects"] != _blocks()["effects"]
    assert audit_report(forged)["valid"] is True


# Negative cases ---------------------------------------------------------------------


def _effect_mean(report: dict[str, Any]) -> None:
    row = next(row for row in report["effects"] if row["mean"] is not None)
    row["mean"] = round(row["mean"] + 0.01, 6)


def _effect_status(report: dict[str, Any]) -> None:
    row = next(row for row in report["effects"] if row["status"] == "available")
    row.update(status="too_few_blocks", lower=None, upper=None, p_value=None, holm_p_value=None)


def _effect_missing(report: dict[str, Any]) -> None:
    report["effects"].pop()


def _trace_mean(report: dict[str, Any]) -> None:
    row = next(row for row in report["trace_means"] if row["mean"] is not None)
    row["mean"] = -row["mean"] if row["mean"] else 0.5


def _method(report: dict[str, Any]) -> None:
    report["method"]["complete_blocks"] = not report["method"]["complete_blocks"]


def _class_on_time(report: dict[str, Any]) -> None:
    row = _busy(report, "class_counts")
    row["on_time"] -= 1
    _rate(row)


def _class_moved(report: dict[str, Any]) -> None:
    """Move one task between classes: run totals hold but class denominators pair badly."""
    rows = report["class_counts"]
    first = next(row for row in rows if row["on_time"] + row["dropped"] < row["offered"])
    second = next(
        row
        for row in rows
        if row is not first
        and all(row[name] == first[name] for name in audit.KEY)
        and row["task_class"] != first["task_class"]
    )
    first["offered"] -= 1
    second["offered"] += 1
    _rate(first)
    _rate(second)


def _class_missing(report: dict[str, Any]) -> None:
    report["class_counts"].pop()


def _class_renamed(report: dict[str, Any]) -> None:
    rows = report["class_counts"]
    rows[1]["task_class"] = rows[0]["task_class"]


def _missing_run(report: dict[str, Any]) -> None:
    run = report["runs"].pop()
    key = {name: run[name] for name in audit.KEY}

    def other(row: dict[str, Any]) -> bool:
        return any(row[name] != value for name, value in key.items())

    report["cells"] = [row for row in report["cells"] if other(row)]
    report["class_counts"] = [row for row in report["class_counts"] if other(row)]
    report["protocol"]["run_count"] -= 1


def _run_seed(report: dict[str, Any]) -> None:
    for table in ("runs", "cells", "class_counts"):
        for row in report[table]:
            if row["seed"] == 1:
                row["seed"] = 99


def _run_offered(report: dict[str, Any]) -> None:
    run = next(row for row in report["runs"] if row["policy"] == "random")
    key = {name: run[name] for name in audit.KEY}
    for table in ("runs", "class_counts", "cells"):
        row = next(
            r for r in report[table] if all(r[n] == v for n, v in key.items()) and r["offered"]
        )
        row["offered"] += 1
        _rate(row)


def _run_tasks(report: dict[str, Any]) -> None:
    report["runs"][1]["tasks_sha256"] = "0" * 64


def _run_scenario(report: dict[str, Any]) -> None:
    report["runs"][0]["scenario_sha256"] = "0" * 64


def _run_rate(report: dict[str, Any]) -> None:
    row = _busy(report, "runs")
    row["on_time_rate"] = row["on_time_rate"] / 2


def _run_status(report: dict[str, Any]) -> None:
    _busy(report, "runs")["status"] = "no_offers"


def _run_overcount(report: dict[str, Any]) -> None:
    row = report["runs"][0]
    row["dropped"] = row["offered"] - row["on_time"] + 1


def _cell_moved(report: dict[str, Any]) -> None:
    """Move one task to another bin in one run: run totals hold, origin denominators break."""
    row = next(r for r in report["cells"] if r["on_time"] + r["dropped"] < r["offered"] >= 2)
    target = next(
        r
        for r in report["cells"]
        if all(r[name] == row[name] for name in audit.KEY)
        and (r["zone_id"], r["bin_start_us"]) != (row["zone_id"], row["bin_start_us"])
        and r["offered"] >= 1
    )
    row["offered"] -= 1
    target["offered"] += 1
    _rate(row)
    _rate(target)


def _cell_on_time(report: dict[str, Any]) -> None:
    row = _busy(report, "cells")
    row["on_time"] -= 1
    _rate(row)


def _cell_drops(report: dict[str, Any]) -> None:
    row = next(r for r in report["cells"] if r["dropped"])
    reason = next(name for name in audit.DROPS if row[name])
    other = next(name for name in audit.DROPS if name != reason)
    row[reason] -= 1
    row[other] += 2


def _cell_clock(report: dict[str, Any]) -> None:
    row = report["cells"][0]
    row["bin_start_utc"] = row["bin_start_utc"].replace(":00:", ":01:", 1)


def _cell_bin(report: dict[str, Any]) -> None:
    row = report["cells"][0]
    row["bin_start_us"] += 1


def _cell_missing(report: dict[str, Any]) -> None:
    index = next(i for i, row in enumerate(report["cells"]) if row["offered"] == 0)
    del report["cells"][index]


def _cell_split(report: dict[str, Any]) -> None:
    row = next(r for r in report["cells"] if r["offered"] and r["ingress"])
    zero = dict.fromkeys(("offered", "on_time", "dropped", *audit.DROPS), 0)
    report["cells"].append({**row, **zero, "ingress": "", "status": "no_offers"})
    report["cells"][-1]["on_time_rate"] = None


def _cell_empty_ingress(report: dict[str, Any]) -> None:
    row = next(r for r in report["cells"] if r["offered"] == 0)
    row["ingress"] = report["protocol"]["sites_geojson"]["features"][0]["properties"]["site_id"]


NEGATIVES: dict[str, tuple[Edit, str]] = {
    "effect mean": (_effect_mean, r"effects\[[0-9]+\]: differs"),
    "effect status": (_effect_status, r"effects\[[0-9]+\]: differs"),
    "effect coverage": (_effect_missing, r"effects: row coverage"),
    "trace mean": (_trace_mean, r"trace_means\[[0-9]+\]: differs"),
    "method": (_method, r"method: differs"),
    "class on time": (_class_on_time, r"class_counts: class rows do not add up"),
    "class moved": (_class_moved, r"class_counts: a task class has different offered"),
    "class missing": (_class_missing, r"class_counts: every run needs one row"),
    "class repeated": (_class_renamed, r"class_counts\[1\]: unknown run or repeated"),
    "missing run": (_missing_run, r"runs: keys differ from the declared"),
    "undeclared seed": (_run_seed, r"runs: keys differ from the declared"),
    "run offered": (_run_offered, r"runs: paired runs .* offered count"),
    "task digest": (_run_tasks, r"runs: paired runs .* task digest"),
    "scenario digest": (_run_scenario, r"runs: .* scenario digest"),
    "run rate": (_run_rate, r"runs\[[0-9]+\]: on_time_rate does not follow"),
    "run status": (_run_status, r"runs\[[0-9]+\]: status does not follow"),
    "run overcount": (_run_overcount, r"runs\[[0-9]+\]: on-time and dropped tasks exceed"),
    "cell moved": (_cell_moved, r"cells: offered counts per origin zone and bin differ"),
    "cell on time": (_cell_on_time, r"cells: cell rows do not add up"),
    "cell drops": (_cell_drops, r"cells\[[0-9]+\]: drop reasons do not add up"),
    "cell clock": (_cell_clock, r"cells\[0\]: bin clock differs"),
    "cell bin": (_cell_bin, r"cells\[0\]: zone or time bin is outside"),
    "cell missing": (_cell_missing, r"cells: a run does not cover every"),
    "cell split": (_cell_split, r"cells: an empty zone and bin must have a single row"),
    "cell ingress": (_cell_empty_ingress, r"cells\[[0-9]+\]: an empty cell must have no ingress"),
}


@pytest.mark.parametrize("name", sorted(NEGATIVES))
def test_resealed_inconsistent_reports_are_refused_by_table(name: str) -> None:
    edit, reason = NEGATIVES[name]
    forged = _forged(edit)
    with pytest.raises(ValueError, match=reason) as caught:
        audit_report(forged)
    message = str(caught.value)
    assert REASON.fullmatch(message), message  # Short, names a table, quotes no value.
    assert forged["report_sha256"] not in message


@pytest.mark.parametrize("name", ["effect mean", "class moved", "cell moved", "missing run"])
def test_verify_accepts_but_the_package_audit_refuses(name: str) -> None:
    edit, reason = NEGATIVES[name]
    raw = export_package(_forged(edit))
    assert verify_package(raw)["valid"] is True  # Complementary, not a replacement.
    with pytest.raises(ValueError, match=reason):
        audit_package(raw)


def test_single_trace_report_edits_are_refused_too() -> None:
    with pytest.raises(ValueError, match=r"effects\[[0-9]+\]: differs"):
        audit_report(_forged(_effect_mean, _single()))
    with pytest.raises(ValueError, match="cells: offered counts per origin"):
        audit_report(_forged(_cell_moved, _single()))


def test_schema_and_digest_checks_still_apply() -> None:
    report = copy.deepcopy(_single())
    report["effects"][0]["mean"] = 0.125  # Not re-sealed.
    with pytest.raises(ValueError, match="Report digest does not match"):
        audit_report(report)
    with pytest.raises(ValueError, match="Report must be an object"):
        audit_report([])  # type: ignore[arg-type]


def test_oversized_tables_are_refused_before_any_work() -> None:
    report = {"runs": [None] * (audit.MAX_RUNS + 1)}
    with pytest.raises(ValueError, match="runs: more than 150,000 rows exceeds the audit budget"):
        audit_report(report)


def test_declared_work_beyond_the_budget_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit, "MAX_CONTRAST_WORK", 1000)
    with pytest.raises(ValueError, match="Protocol: declared design exceeds the audit"):
        audit_report(_single())
    monkeypatch.undo()
    monkeypatch.setattr(audit, "MAX_CELLS", 47)  # The example needs 48 cells.
    with pytest.raises(ValueError, match="Protocol: declared design exceeds the audit"):
        audit_report(_single())
