"""End-to-end integrity of matched urban site-plan studies on tiny synthetic inputs.

The real pipeline runs once on ``api.example_files``: one imported trace, two site
plans (``base`` and a leaner ``lean``), two ages (two conditions) and one zone
group set. Negative cases edit the aggregate report the way a careful forger
would, then re-hash every nested plan protocol, embedded v1 report, siting
protocol and outer report, so only the recomputed identities, ledgers, support
and statistics can refuse them. No private trajectories enter any package.
"""

from __future__ import annotations

import copy
import functools
import io
import json
import re
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from traffictwin.env.study_plan import canonical, digest, read_record
from traffictwin.urban import api, siting, siting_package
from traffictwin.urban.audit import audit_report
from traffictwin.urban.design import Settings
from traffictwin.urban.inference import CELL_KEYS, RUN_KEYS, TraceContext, blocked_effects
from traffictwin.urban.package import _zip, export_package, verify_package
from traffictwin.urban.siting import freeze_siting, run_siting, validate_siting_report
from traffictwin.urban.siting_package import export_siting, verify_siting
from traffictwin.urban.siting_plan import prepare_siting

pytest.importorskip("pyproj")  # Every manifest EPSG is checked with pyproj.

Row = dict[str, Any]
Edit = Callable[[Row], None]
EAST = b"east,500150,5900050,180,2,3,1000,4"
LEAN = b"east,500150,5900050,180,1,3,1000,1"
GROUPS = b"zone_id,group_set,group\nr00c00,side,w\nr00c01,side,e\n"
RUN = ("trace", "seed", "policy", "age_ms", "variant", "outage")
# Public labels and identifiers that must never appear inside a refusal message.
LABELS = ("base", "lean", "east", "west", "r00c0", "example-", "side")


@functools.cache
def _inputs() -> tuple[dict[str, bytes], bytes]:
    files = api.example_files()
    trace, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    return files, trace


def _freeze() -> Row:
    files, trace = _inputs()
    return freeze_siting(
        files["settings.json"],
        [trace],
        [("base", files["sites.csv"]), ("lean", files["sites.csv"].replace(EAST, LEAN))],
        classes=files["classes.csv"],
        groups=GROUPS,
        min_spans=1,
    )


@functools.cache
def _frozen() -> bytes:
    return canonical(_freeze())


@functools.cache
def _report_bytes() -> bytes:
    return canonical(run_siting(_frozen(), [_inputs()[1]]))


def _protocol() -> Row:
    return dict(json.loads(_frozen()))


def _report() -> Row:
    return dict(json.loads(_report_bytes()))


def _rehash(record: Row, field: str) -> None:
    record[field] = digest({key: value for key, value in record.items() if key != field})


def _seal(report: Row) -> Row:
    """Re-hash each plan protocol and v1 report, copy plans into the lock, then the rest."""
    lock = report["protocol"]
    for index, study in enumerate(report["studies"]):
        _rehash(study["report"]["protocol"], "protocol_sha256")
        _rehash(study["report"], "report_sha256")
        lock["plans"][index]["protocol"] = copy.deepcopy(study["report"]["protocol"])
    _rehash(lock, "protocol_sha256")
    _rehash(report, "report_sha256")
    return report


def _forged(edit: Edit) -> Row:
    report = _report()
    edit(report)
    return _seal(report)


def _key(row: Row) -> tuple[Any, ...]:
    return tuple(row[field] for field in RUN)


def _refit_v1(report: Row) -> None:
    """Refresh a plan's v1 effects, trace means and method so the v1 audit accepts it."""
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


def _refit_v2(report: Row) -> None:
    """Refresh the paired plan effects from the (edited) study tables."""
    first = report["studies"][0]["report"]["protocol"]
    settings = read_record(Settings, canonical(first["design"]["settings"]))
    report.update(siting._compare(report["studies"], report["protocol"], settings))


# Positive and preservation ----------------------------------------------------------


def test_matched_plans_round_trip_deterministically_with_aggregates_only() -> None:
    files, trace = _inputs()
    assert canonical(_freeze()) == _frozen()
    assert canonical(run_siting(_frozen(), [trace])) == _report_bytes()
    report = _report()
    validate_siting_report(report)
    assert [study["plan"] for study in report["studies"]] == ["base", "lean"]
    assert {row["group"] for row in report["protocol"]["groups"]} == {"e", "w", "outside"}
    assert report["protocol"]["resolution"]["min_p"] is None  # One block: no inference.
    raw = export_siting(report)
    assert export_siting(_report()) == raw
    summary = verify_siting(raw)
    assert summary["report_sha256"] == report["report_sha256"]
    assert summary["protocol_sha256"] == report["protocol"]["protocol_sha256"]
    assert (summary["plans"], summary["runs"], summary["reference"]) == (2, 16, "base")
    # The leaner plan really drops more, so the comparison has something to show.
    dropped = {s["plan"]: sum(r["dropped"] for r in s["report"]["runs"]) for s in report["studies"]}
    assert dropped["lean"] > dropped["base"]
    # Nothing private: no vehicle identifiers, trace bytes or raw position rows.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        blob = b"".join(archive.read(name) for name in archive.namelist())
    assert b"example-" not in blob
    assert trace not in blob and files["mobility.csv"].splitlines()[1] not in blob


def test_each_embedded_study_is_the_unchanged_v1_report_of_its_plan() -> None:
    files, trace = _inputs()
    report = _report()
    plain = api.freeze_urban(
        files["settings.json"], [trace], files["sites.csv"], classes=files["classes.csv"]
    )
    # The reference plan protocol keeps the v1 fingerprint exactly.
    assert report["protocol"]["plans"][0]["protocol"] == json.loads(canonical(plain))
    for plan, study in zip(report["protocol"]["plans"], report["studies"], strict=True):
        alone = api.run_urban(canonical(plan["protocol"]), [trace])
        assert canonical(study["report"]) == canonical(alone)
        assert export_package(study["report"]) == export_package(alone)
        assert verify_package(export_package(alone))["report_sha256"] == alone["report_sha256"]
        assert audit_report(study["report"])["valid"] is True


def test_table_row_order_does_not_change_validation() -> None:
    def shuffle(report: Row) -> None:
        report["site_load"].reverse()
        report["protocol"]["support"].reverse()

    validate_siting_report(_forged(shuffle))


# Execution gate ---------------------------------------------------------------------


def _replan(edit: Edit) -> Callable[[], tuple[bytes, list[bytes]]]:
    def build() -> tuple[bytes, list[bytes]]:
        protocol = _protocol()
        edit(protocol)
        for plan in protocol["plans"]:
            _rehash(plan["protocol"], "protocol_sha256")
        _rehash(protocol, "protocol_sha256")
        return canonical(protocol), [_inputs()[1]]

    return build


def _stale_trace() -> tuple[bytes, list[bytes]]:
    files, trace = _inputs()
    moved = files["mobility.csv"].replace(b"08:00:20Z,500200", b"08:00:20Z,500201")
    assert moved != files["mobility.csv"]
    return _frozen(), [api.import_local(moved, files["manifest.json"])[0]]


def _shift_clock(protocol: Row) -> None:
    for plan in protocol["plans"]:
        plan["protocol"]["traces"][0]["start_utc"] = "2026-01-05T08:00:01Z"


def _rename_site(protocol: Row) -> None:
    for site in protocol["plans"][1]["protocol"]["design"]["sites"]:
        if site["rsu_id"] == "east":
            site["rsu_id"] = "north"


def _uncover(protocol: Row) -> None:
    row = next(r for r in protocol["support"] if r["plan"] == "lean" and r["covered_s"])
    row["covered_s"] = 0.0


def _drop_groups(protocol: Row) -> None:
    protocol["groups"] = []


STALE: dict[str, Callable[[], tuple[bytes, list[bytes]]]] = {
    "stale_trace": _stale_trace,
    "missing_trace": lambda: (_frozen(), []),
    "extra_trace": lambda: (_frozen(), [_inputs()[1]] * 2),
    "v1_protocol": lambda: (canonical(_protocol()["plans"][0]["protocol"]), [_inputs()[1]]),
    "resealed_clock": _replan(_shift_clock),
    "resealed_site_identity": _replan(_rename_site),
    "resealed_support": _replan(_uncover),
    "resealed_groups": _replan(_drop_groups),
}


@pytest.mark.parametrize("case", sorted(STALE))
def test_stale_traces_or_protocols_stop_before_any_simulation(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    protocol, traces = STALE[case]()
    calls: list[object] = []
    monkeypatch.setattr(siting, "execute_prepared", lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError) as caught:
        run_siting(protocol, traces)
    with pytest.raises(ValueError):
        prepare_siting(protocol, traces)
    assert calls == []
    assert not any(label in str(caught.value) for label in LABELS)


# Resealed aggregate tampering --------------------------------------------------------


def _ledger_counts(report: Row) -> None:
    row = next(r for r in report["site_load"] if r["arrivals"])
    for field in ("arrivals", "admitted", "compute_completed"):
        row[field] += 1


def _ledger_site(report: Row) -> None:
    for row in report["site_load"]:
        if row["plan"] == "lean" and row["site_id"] == "east":
            row["site_id"] = "north"


def _ledger_bin(report: Row) -> None:
    report["site_load"][0]["bin_start_us"] += 1


def _ledger_malformed(report: Row) -> None:
    report["site_load"][0]["utilisation"] = "0"


def _ledger_precision(report: Row) -> None:
    report["site_load"][0]["busy_unit_s"] = 1e-9


def _ledger_repeat(report: Row) -> None:
    report["site_load"].append(copy.deepcopy(report["site_load"][0]))


def _service_split(report: Row) -> None:
    row = next(r for r in report["service"] if r["offered_v2i"])
    row["offered_v2i"] -= 1
    row["offered_local"] += 1


def _service_in_flight(report: Row) -> None:
    report["service"][0]["in_flight"] = 1


def _support_coverage(report: Row) -> None:
    _uncover(report["protocol"])


def _support_exposure(report: Row) -> None:
    row = next(r for r in report["protocol"]["support"] if r["plan"] == "lean" and r["spans"])
    row["spans"] += 1


def _support_flag(report: Row) -> None:
    row = report["protocol"]["support"][0]
    row["low_support"] = not row["low_support"]


def _group_swap(report: Row) -> None:
    groups = report["protocol"]["groups"]
    for row in groups:
        row["group"] = {"e": "w", "w": "e"}.get(row["group"], row["group"])
    groups.sort(key=lambda row: (row["group_set"], row["group"], row["zone_id"]))


def _effect_mean(report: Row) -> None:
    row = next(r for r in report["effects"] if r["mean"] is not None)
    row["mean"] += 0.01


def _trace_mean(report: Row) -> None:
    row = next(r for r in report["trace_means"] if r["mean"] is not None)
    row["mean"] = 0.5


def _plan_inputs(report: Row) -> None:
    design = report["studies"][1]["report"]["protocol"]["design"]
    design["classes"][0]["deadline_ms"] += 100


def _trace_clock(report: Row) -> None:
    for study in report["studies"]:
        study["report"]["protocol"]["traces"][0]["start_utc"] = "2026-01-05T08:00:01Z"


def _site_capacity(report: Row) -> None:
    protocol = report["studies"][1]["report"]["protocol"]
    for site in protocol["design"]["sites"]:
        if site["rsu_id"] == "east":
            site["units"] = 3
    for feature in protocol["sites_geojson"]["features"]:
        if feature["properties"]["site_id"] == "east":
            feature["properties"]["units"] = 3


def _min_spans(report: Row) -> None:
    report["protocol"]["min_spans"] = 3


def _swap_studies(report: Row) -> None:
    report["studies"].reverse()


def _fleet_source(report: Row) -> None:
    report["mobility_source_class"] = "vendor"


TAMPER: dict[str, tuple[Edit, str]] = {
    "ledger_counts": (_ledger_counts, "Site load arrivals differs from its origin cells"),
    "ledger_site_identity": (_ledger_site, "Unknown or repeated site load entry"),
    "ledger_bin_clock": (_ledger_bin, "Unknown or repeated site load entry"),
    "ledger_malformed": (_ledger_malformed, "capacity or utilisation"),
    "ledger_precision": (_ledger_precision, "microsecond precision"),
    "ledger_repeat": (_ledger_repeat, "Incomplete site load table"),
    "service_split": (_service_split, "service table disagrees"),
    "service_in_flight": (_service_in_flight, "service table disagrees"),
    "support_coverage": (_support_coverage, "incompatible with nominal coverage"),
    "support_exposure": (_support_exposure, "Zone exposure changed between plans"),
    "support_flag": (_support_flag, "Inconsistent support or coverage counts"),
    "support_threshold": (_min_spans, "Inconsistent support or coverage counts"),
    "group_relabel": (_group_swap, "Plan effects differ"),
    "effect_mean": (_effect_mean, "Plan effects differ"),
    "trace_mean": (_trace_mean, "Plan trace_means differ"),
    "plan_inputs": (_plan_inputs, "Only the site table may change"),
    "trace_clock": (_trace_clock, "bin clock differs"),
    "site_capacity": (_site_capacity, "capacity or utilisation"),
    "plan_order": (_swap_studies, "protocol table disagrees"),
    "fleet_source": (_fleet_source, "disagree on the fleet source"),
}


@pytest.mark.parametrize("case", sorted(TAMPER))
def test_resealed_tampering_is_refused_by_validation_and_export(case: str) -> None:
    edit, reason = TAMPER[case]
    forged = _forged(edit)
    with pytest.raises(ValueError, match=re.escape(reason)) as caught:
        validate_siting_report(forged)
    with pytest.raises(ValueError):
        export_siting(forged)
    assert not any(label in str(caught.value) for label in LABELS)


def test_forger_who_refits_every_v1_layer_is_caught_by_the_service_ledger() -> None:
    def improve(report: Row) -> None:
        study = report["studies"][1]["report"]
        cell = next(c for c in study["cells"] if c["ingress"] and c["dropped_queue_full"])
        run = next(r for r in study["runs"] if _key(r) == _key(cell))
        kind = next(r for r in study["class_counts"] if _key(r) == _key(cell) and r["dropped"])
        for row, drops in ((cell, "dropped_queue_full"), (run, None), (kind, None)):
            row["on_time"] += 1
            row["dropped"] -= 1
            row["on_time_rate"] = row["on_time"] / row["offered"]
            if drops:
                row[drops] -= 1
        _refit_v1(study)
        _rehash(study["protocol"], "protocol_sha256")
        _refit_v2(report)

    forged = _forged(improve)
    for study in forged["studies"]:
        assert audit_report(study["report"])["valid"] is True  # Every v1 layer holds.
    with pytest.raises(ValueError, match="Site load rejected_queue_full differs"):
        validate_siting_report(forged)


def test_verify_refuses_a_canonically_encoded_package_of_a_forged_report() -> None:
    honest = export_siting(_report())
    for edit in (_ledger_counts, _support_exposure, _effect_mean):
        forged = _forged(edit)
        raw = _zip(siting_package._members(forged))  # Correct checksums, never validated.
        assert raw != honest
        with pytest.raises(ValueError):
            verify_siting(raw)


def test_malformed_report_shapes_raise_value_errors_only() -> None:
    def shapes(report: Row) -> list[Row]:
        broken = []
        for path, value in (
            (("service", 0), None),
            (("site_load",), {}),
            (("studies", 1, "report", "runs"), "runs"),
            (("protocol", "support", 0, "span_s"), -1.0),
            (("protocol", "groups"), [{"zone_id": 1}]),
        ):
            item = copy.deepcopy(report)
            target: Any = item
            for step in path[:-1]:
                target = target[step]
            target[path[-1]] = value
            broken.append(item)
        return broken

    for item in shapes(_report()):
        with pytest.raises(ValueError):
            validate_siting_report(_seal(item))
