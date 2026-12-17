"""Queue peaks, ties, missing/duplicate evidence and exact task windows."""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from traffictwin.canonical.records import InfrastructureRecord
from traffictwin.domain.enums import Decision
from traffictwin.evidence.availability import EvidenceStatus
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config
from traffictwin.ui.services import validate_bundle_for_ui
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.queue_investigation import (
    build_queue_investigation,
    nearby_samples,
    sample_rows,
    task_compact,
    tasks_near_sample,
    validate_window,
)


@pytest.fixture(scope="module")
def stressed(tmp_path_factory: pytest.TempPathFactory) -> BundleAnalysis:
    root = tmp_path_factory.mktemp("peaks")
    return validate_bundle_for_ui(
        write_synthetic_bundle(preset_config("stressed_demand"), root / "stressed_demand")
    )


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> BundleAnalysis:
    root = tmp_path_factory.mktemp("peaks_base")
    return validate_bundle_for_ui(
        write_synthetic_bundle(preset_config("baseline"), root / "baseline")
    )


def _with_infra(analysis: BundleAnalysis, rows: list[InfrastructureRecord]) -> BundleAnalysis:
    v = analysis.validation
    tables = v.canonical.model_copy(update={"infrastructure": rows})
    return replace(analysis, validation=replace(v, canonical=tables))


def test_known_fixture_peak_matches_the_maximum_queue_measurement(
    baseline: BundleAnalysis,
) -> None:
    inv = build_queue_investigation(baseline)
    assert inv.unavailable is None and inv.task_note is None
    assert inv.fingerprint == baseline.validation.fingerprint
    assert baseline.metrics is not None
    summary = baseline.metrics.by_key()["infra.rsu.summary"].value
    assert isinstance(summary, dict)
    for peak in inv.rsus:
        assert peak.maximum == summary[peak.rsu_id]["queue_length_max"]
    rsu = inv.rsu("rsu-1")
    assert rsu is not None and rsu.maximum == 3.0
    # Ties are kept, in time order, never collapsed into one "peak time".
    assert rsu.peak_times == (60.0, 90.0, 180.0, 210.0, 300.0)
    assert (rsu.recorded_rows, rsu.missing_rows, rsu.duplicate_times) == (11, 0, 0)
    assert inv.default_rsu is not None and inv.default_rsu.rsu_id == "rsu-1"


def test_known_fixture_window_lists_exact_tasks_at_the_unit(stressed: BundleAnalysis) -> None:
    inv = build_queue_investigation(stressed)
    window = tasks_near_sample(inv, "rsu-1", 120.0, 30.0, 0.0)
    assert (window.start_s, window.end_s) == (90.0, 120.0)
    assert [w.task.task_id for w in window.tasks] == [
        "task-stressed_demand-0017",
        "task-stressed_demand-0019",
    ]
    assert all(w.task.rsu_target == "rsu-1" and w.task.decision == "v2i" for w in window.tasks)
    assert window.other_rsu == 1 and window.unresolved == 0 and window.note is None
    assert window.tasks[0].offset_s == pytest.approx(90.156 - 120.0)
    text = task_compact(window.tasks[0])
    assert text.startswith("90.156 s (−29.844 s) · veh-017 · task-stressed_demand-0017")
    assert "Incomplete · latency not recorded / deadline 250 ms" in text
    # Inclusive bounds and an after-only window.
    after = tasks_near_sample(inv, "rsu-1", 90.0, 0.0, 0.156)
    assert [w.task.arrival_s for w in after.tasks] == [90.156]


def test_nearby_samples_are_recorded_rows_only(stressed: BundleAnalysis) -> None:
    peak = build_queue_investigation(stressed).rsu("rsu-1")
    assert peak is not None
    near = nearby_samples(peak, 120.0, 2)
    assert [s.time_s for s in near] == [60.0, 90.0, 120.0, 150.0, 180.0]
    assert [s.time_s for s in nearby_samples(peak, 0.0, 2)] == [0.0, 30.0, 60.0]
    rows = sample_rows(near, 120.0)
    assert [r["Selected"] for r in rows].count("◀ selected") == 1
    assert rows[2]["Queue length (tasks)"] == "4" and rows[2]["Status"] == "recorded"
    with pytest.raises(ValueError):
        nearby_samples(peak, 120.0, -1)


def test_missing_values_are_not_zero_and_duplicates_stay_separate(
    stressed: BundleAnalysis,
) -> None:
    base = stressed.validation.canonical.infrastructure[0]

    def row(t: float, n: int, q: float | None) -> InfrastructureRecord:
        return base.model_copy(update={"timestamp_s": t, "source_row": n, "queue_length": q})

    analysis = _with_infra(
        stressed,
        [
            row(0.0, 1, None),
            row(10.0, 2, 5.0),
            row(10.0, 3, 2.0),  # conflicting duplicate holding the maximum
            row(20.0, 4, 5.0),
            row(20.0, 5, 5.0),  # agreeing duplicate
            row(30.0, 6, math.nan),
            row(40.0, 7, 1.0),
        ],
    )
    inv = build_queue_investigation(analysis)
    peak = inv.rsu(base.rsu_id)
    assert peak is not None and peak.maximum == 5.0
    assert peak.peak_times == (10.0, 20.0)
    assert (peak.recorded_rows, peak.missing_rows, peak.duplicate_times) == (5, 2, 2)
    conflict = peak.sample_at(10.0)
    assert conflict is not None and conflict.conflicting and conflict.queue_length is None
    agree = peak.sample_at(20.0)
    assert agree is not None and agree.duplicate and agree.queue_length == 5.0
    rows = {r["Time (s)"]: r for r in sample_rows(peak.samples, 10.0)}
    assert rows[0.0]["Queue length (tasks)"] == "not recorded"
    assert rows[10.0]["Queue length (tasks)"] == "5 / 2"
    assert rows[10.0]["Status"] == "2 rows disagree"
    assert rows[20.0]["Source rows"] == "4, 5"
    # Times between samples are never filled.
    assert peak.sample_at(15.0) is None
    with pytest.raises(ValueError):
        tasks_near_sample(inv, base.rsu_id, 15.0, 5.0, 5.0)


def test_unavailable_evidence_and_all_missing_queues(stressed: BundleAnalysis) -> None:
    v = stressed.validation
    partial = replace(
        stressed,
        validation=replace(
            v, evidence=v.evidence.model_copy(update={"infrastructure": EvidenceStatus.PARTIAL})
        ),
    )
    inv = build_queue_investigation(partial)
    assert inv.rsus == () and inv.unavailable and "partial" in inv.unavailable
    empty = build_queue_investigation(_with_infra(stressed, []))
    assert empty.unavailable == "This run has no roadside queue records."
    blank = [r.model_copy(update={"queue_length": None}) for r in v.canonical.infrastructure]
    none = build_queue_investigation(_with_infra(stressed, blank))
    assert none.unavailable == "No roadside unit has a recorded queue length in this run."


def test_undeclared_target_contract_lists_no_tasks(stressed: BundleAnalysis) -> None:
    v = stressed.validation
    assert v.manifest is not None
    manifest = v.manifest.model_copy(update={"task_rsu_target_contract": None})
    analysis = replace(stressed, validation=replace(v, manifest=manifest))
    inv = build_queue_investigation(analysis)
    assert inv.unavailable is None and inv.task_note
    window = tasks_near_sample(inv, "rsu-1", 120.0, 300.0, 300.0)
    assert window.tasks == () and window.note == inv.task_note


def test_unresolved_targets_are_counted_not_assigned(stressed: BundleAnalysis) -> None:
    v = stressed.validation
    tasks = [
        t.model_copy(update={"target_id": "rsu-9"})
        if t.decision is Decision.V2I and t.target_id == "rsu-2"
        else t
        for t in v.canonical.tasks
    ]
    analysis = replace(
        stressed,
        validation=replace(v, canonical=v.canonical.model_copy(update={"tasks": tasks})),
    )
    inv = build_queue_investigation(analysis)
    window = tasks_near_sample(inv, "rsu-1", 120.0, 30.0, 0.0)
    assert window.unresolved == 1 and window.other_rsu == 0 and len(window.tasks) == 2


def test_no_matching_tasks_and_invalid_windows(stressed: BundleAnalysis) -> None:
    inv = build_queue_investigation(stressed)
    window = tasks_near_sample(inv, "rsu-1", 0.0, 0.0, 0.0)
    assert window.tasks == () and window.unresolved == 0
    for before, after in ((-1.0, 0.0), (0.0, math.inf), (math.nan, 0.0), (0.0, 1e9)):
        with pytest.raises(ValueError):
            validate_window(before, after)
    with pytest.raises(ValueError):
        tasks_near_sample(inv, "rsu-unknown", 0.0, 1.0, 1.0)


def test_unaccepted_run_is_refused(stressed: BundleAnalysis) -> None:
    v = stressed.validation
    refused = replace(stressed, validation=replace(v, manifest=None))
    inv = build_queue_investigation(refused)
    assert inv.unavailable and inv.rsus == () and inv.default_rsu is None
