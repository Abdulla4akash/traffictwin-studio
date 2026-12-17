"""Adapter and service tests: exact Demo values, lineage, unavailable, E3 future-safe."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from traffictwin.research_registry.adapters import (
    build_demo_admission_policy,
    build_demo_records,
    build_demo_study_package,
    build_unavailable_index_records,
)
from traffictwin.research_registry.ingestion import (
    AdmissionPolicy,
    AdmissionPolicyEntry,
    ResearchIngestionError,
    ResearchStudyPackage,
    ingest_package,
)
from traffictwin.research_registry.models import (
    AdmissionStatus,
    EvidenceStanding,
    PerDrawValue,
    ResearchStudyRecord,
    StudyStatus,
)
from traffictwin.research_registry.service import RegistryService


def test_demo_standing_and_explicit_lineage() -> None:
    pkg = build_demo_study_package()
    assert [r.study for r in pkg.records] == ["DemoBase", "DemoExtended", "DemoUnique"]
    for record in pkg.records:
        assert record.evidence_standing == EvidenceStanding.AVAILABLE
        assert record.title.startswith("Synthetic demo")
        assert "placeholders" in (record.limitations or [""])[0]
        assert record.replication_unit == "sample_batch"
        assert record.draws == record.seeds == [1, 2]
        assert record.hypothesis is None
        assert {v.metric for v in record.per_draw_values or []} == set(record.primary_metrics or [])
    assert {(e.source_study, e.target_study, e.relationship.value) for e in pkg.lineage_edges} == {
        ("DemoBase", "DemoExtended", "EXTENDS"),
        ("DemoExtended", "DemoUnique", "CONSTRUCT_VALIDITY"),
        ("DemoBase", "DemoUnique", "ROBUSTNESS_CHECK"),
    }


def test_demo_policy_cannot_be_minted_from_rebuilt_package() -> None:
    pkg = build_demo_study_package()
    forged = ResearchStudyPackage.build(records=pkg.records, lineage_edges=[])
    with pytest.raises(ValueError, match="exact synthetic"):
        build_demo_admission_policy(forged)
    svc = RegistryService.with_demo()
    before = svc.snapshot()
    with pytest.raises(ResearchIngestionError, match="not in admission allowlist"):
        svc.ingest_package(forged)
    assert svc.snapshot() == before


def test_mutate_sha_manifest_value_seed_interval_admission_fails() -> None:
    recs = build_demo_records()
    base = next(r for r in recs if r.study == "DemoBase")
    # Mutate code_sha – model_copy bypass must be caught by canonical revalidation
    mutated = base.model_copy(update={"code_sha": "short"})  # bypasses immediate validation
    with pytest.raises(ValidationError):
        ResearchStudyRecord.model_validate(mutated.model_dump(mode="json"))
    pkg = build_demo_study_package()
    pol = build_demo_admission_policy(pkg)
    changed = base.model_copy(update={"manifest_hash": "0" * 64})
    rebuilt = ResearchStudyPackage.build(
        records=[changed, *pkg.records[1:]], lineage_edges=pkg.lineage_edges
    )
    with pytest.raises(ResearchIngestionError, match="not in admission allowlist"):
        ingest_package(rebuilt.to_json(), pol)
    obj = json.loads(pkg.to_json())
    # Mutate per_draw value
    obj["records"][0]["per_draw_values"][0]["value"] = 0.999
    # Keep old fingerprint to trigger drift
    bad = json.dumps(obj)
    with pytest.raises(ResearchIngestionError, match="drift|validation|not in admission"):
        ingest_package(bad, pol)
    # Mutate seed
    obj2 = json.loads(pkg.to_json())
    obj2["records"][1]["seeds"] = [9, 9, 9, 9]
    bad2 = json.dumps(obj2)
    with pytest.raises(ResearchIngestionError):
        ingest_package(bad2, pol)  # noqa: B017
    # Mutate interval
    obj3 = json.loads(pkg.to_json())
    # Find DemoExtended record
    for rec in obj3["records"]:
        if rec["study"] == "DemoExtended":
            rec["declared_summary"]["ci_lower"] = 999.0
    bad3 = json.dumps(obj3)
    with pytest.raises(ResearchIngestionError):
        ingest_package(bad3, pol)  # noqa: B017
    # Mutate admission receipt: tamper policy fingerprint via ingest? Instead test policy mismatch
    bad_pol = AdmissionPolicy(entries=[])
    with pytest.raises(ResearchIngestionError):
        ingest_package(pkg.to_json(), bad_pol)


def test_unavailable_examples_have_no_provenance_or_outcomes() -> None:
    snap = RegistryService.with_demo().snapshot()
    assert len(snap.unavailable_records) == 2
    for r in snap.unavailable_records:
        assert r.status == StudyStatus.UNAVAILABLE
        assert r.admission_status == AdmissionStatus.NOT_ADMITTED
        assert r.evidence_standing == EvidenceStanding.UNAVAILABLE
        assert r.code_sha is None and r.manifest_hash is None and r.product_links is None
        assert (
            r.declared_summary is None and r.per_draw_values is None and r.primary_metrics is None
        )
        assert all(n.study != r.study for n in snap.lineage.nodes)


def test_future_e3_absent_by_default_and_discriminating() -> None:
    # E3 should not be in admitted records
    recs = build_demo_records()
    assert all(r.study != "E3" for r in recs)
    unavailable = build_unavailable_index_records()
    assert all(r.study != "E3" for r in unavailable)
    # Build a syntactically valid E3 package
    e3_rec = ResearchStudyRecord(
        study="E3",
        version="1.0",
        title="E3 future",
        question="Future question with sufficient length to be valid for testing?",
        status=StudyStatus.COMPLETED,
        evidence_standing=EvidenceStanding.RESEARCH_EVIDENCE_FACT,
        admission_status=AdmissionStatus.ADMITTED,
        code_sha="b" * 40,
        manifest_hash="d" * 64,
        replication_unit="fleet_draw",
        seeds=[1],
        draws=[1],
        primary_metrics=["m"],
        per_draw_values=[PerDrawValue(draw=1, value=0.1, metric="m")],
    )
    e3_pkg = ResearchStudyPackage.build(records=[e3_rec], lineage_edges=[])
    # Default Demo policy should reject it
    demo_pkg = build_demo_study_package()
    demo_pol = build_demo_admission_policy(demo_pkg)
    with pytest.raises(Exception, match="not in admission allowlist"):
        ingest_package(e3_pkg.to_json(), demo_pol)
    # Only with exact E3 policy it passes
    e3_pol = AdmissionPolicy(
        entries=[
            AdmissionPolicyEntry(
                study="E3",
                version="1.0",
                code_sha="b" * 40,
                manifest_hash="d" * 64,
                package_fingerprint=e3_pkg.package_fingerprint,
            )
        ]
    )
    p, _ = ingest_package(e3_pkg.to_json(), e3_pol)
    assert p.records[0].study == "E3"
    # Ensure we never ship E3 policy in default adapters
    default_pol = build_demo_admission_policy()
    assert all(e.study != "E3" for e in default_pol.entries)


def test_service_snapshot_deterministic_and_conflict() -> None:
    pkg = build_demo_study_package()
    pol = build_demo_admission_policy(pkg)
    svc = RegistryService(pol)
    r1 = svc.ingest(pkg.to_json())
    snap1 = svc.snapshot()
    r2 = svc.ingest(pkg.to_json())
    assert r1.receipt_fingerprint == r2.receipt_fingerprint
    snap2 = svc.snapshot()
    assert snap1.snapshot_fingerprint == snap2.snapshot_fingerprint
    recs = build_demo_records()
    mutated = recs[0].model_copy(
        update={"title": "Different title for conflict test with sufficient length"}
    )
    bad_pkg = ResearchStudyPackage.build(
        records=[mutated] + recs[1:], lineage_edges=pkg.lineage_edges
    )
    bad_pol_entries = [
        AdmissionPolicyEntry(
            study=r.study,
            version=r.version,
            code_sha=r.code_sha or "",
            manifest_hash=r.manifest_hash or "",
            package_fingerprint=bad_pkg.package_fingerprint,
        )
        for r in bad_pkg.records
        if r.code_sha and r.manifest_hash
    ]
    bad_pol = AdmissionPolicy(entries=bad_pol_entries)
    combined_entries = list(pol.entries) + list(bad_pol.entries)
    combined_entries = sorted(
        {
            (e.study, e.version, e.code_sha, e.manifest_hash, e.package_fingerprint): e
            for e in combined_entries
        }.values(),
        key=lambda e: (e.study, e.version, e.code_sha, e.manifest_hash, e.package_fingerprint),
    )
    combined_pol = AdmissionPolicy(entries=combined_entries)
    svc2 = RegistryService(combined_pol)
    svc2.ingest(pkg.to_json())
    with pytest.raises(Exception, match="conflict"):
        svc2.ingest(bad_pkg.to_json())
    snap = svc.snapshot()
    assert snap.get_by_identity("DemoBase", "1.0") is not None
    assert snap.get_by_identity("E3", "1.0") is None
    assert len(snap.get_by_status(StudyStatus.COMPLETED)) == 3
    assert len(snap.get_by_admission(AdmissionStatus.ADMITTED)) == 3
    assert len(snap.product_links()) > 0
    assert len(snap.limitations()) > 0
    assert snap.get_by_identity("MissingData", "1.0") is None
    assert len(snap.unavailable_records) == 0
    for r in snap.records:
        assert r.admission_status == AdmissionStatus.ADMITTED
        assert r.evidence_standing == EvidenceStanding.AVAILABLE
    assert len(snap.lineage.edges) == 3


def test_demo_has_no_arbitrary_filesystem_access() -> None:
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    src = (root / "src" / "traffictwin" / "research_registry" / "adapters.py").read_text()
    tree = ast.parse(src)
    # No open/read of arbitrary paths
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "open":
                # Should not have open with variable path
                raise AssertionError("adapters must not use open with arbitrary path")
            if isinstance(node.func, ast.Attribute) and node.func.attr in {
                "read_bytes",
                "read_text",
                "open",
            }:
                raise AssertionError("demo must not read external files")
    # No subprocess
    assert "subprocess" not in src
    assert "eval_sumo" not in src


def test_zero_research_workload_and_no_external_retrieval() -> None:
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    for fname in [
        "src/traffictwin/research_registry/adapters.py",
        "src/traffictwin/research_registry/ingestion.py",
        "src/traffictwin/research_registry/service.py",
        "src/traffictwin/research_registry/lineage.py",
    ]:
        src = (root / fname).read_text()
        assert "traffictwin.experiments" not in src
        assert "eval_sumo" not in src
        assert "httpx" not in src or "import httpx" not in src
        assert "requests" not in src or "import requests" not in src
        assert "urllib" not in src


def test_generic_zero_edge_stays_zero_and_unrelated_gains_nothing() -> None:
    from traffictwin.research_registry.models import PerDrawValue

    rec = ResearchStudyRecord(
        study="DemoBase",
        version="1.0",
        title="DemoBase-like zero edge study",
        question="Does custom question with sufficient length pass validation?",
        status=StudyStatus.COMPLETED,
        evidence_standing=EvidenceStanding.RESEARCH_EVIDENCE_FACT,
        admission_status=AdmissionStatus.ADMITTED,
        code_sha="a" * 40,
        manifest_hash="c" * 64,
        replication_unit="fleet_draw",
        seeds=[0],
        draws=[0],
        primary_metrics=["offered_task_deadline_attainment"],
        per_draw_values=[
            PerDrawValue(draw=0, value=0.5, metric="offered_task_deadline_attainment")
        ],
    )
    pkg = ResearchStudyPackage.build(records=[rec], lineage_edges=[])
    pol = AdmissionPolicy(
        entries=[
            AdmissionPolicyEntry(
                study="DemoBase",
                version="1.0",
                code_sha="a" * 40,
                manifest_hash="c" * 64,
                package_fingerprint=pkg.package_fingerprint,
            )
        ]
    )
    svc = RegistryService(pol)
    svc.ingest(pkg.to_json())
    snap = svc.snapshot()
    assert len(snap.lineage.edges) == 0
    assert len(snap.lineage.nodes) == 1
    assert len(snap.unavailable_records) == 0
    assert svc.get("DemoExtended", "1.0") is None
    assert svc.get("MissingData", "1.0") is None


def test_explicit_default_demo_lineage_only() -> None:
    svc = RegistryService.with_demo()
    snap = svc.snapshot()
    assert len(snap.lineage.edges) == 3
    assert len(snap.records) == 3
    assert {e.relationship.value for e in snap.lineage.edges} == {
        "EXTENDS",
        "CONSTRUCT_VALIDITY",
        "ROBUSTNESS_CHECK",
    }


def test_generic_get_no_injection_for_unavailable_and_demo() -> None:
    from traffictwin.research_registry.models import PerDrawValue

    rec = ResearchStudyRecord(
        study="S-generic",
        version="1.0",
        title="Generic study",
        question="Generic question with sufficient length to be valid for testing purposes?",
        status=StudyStatus.COMPLETED,
        evidence_standing=EvidenceStanding.RESEARCH_EVIDENCE_FACT,
        admission_status=AdmissionStatus.ADMITTED,
        code_sha="b" * 40,
        manifest_hash="d" * 64,
        replication_unit="fleet_draw",
        seeds=[1],
        draws=[1],
        primary_metrics=["m"],
        per_draw_values=[PerDrawValue(draw=1, value=0.2, metric="m")],
    )
    pkg = ResearchStudyPackage.build(records=[rec], lineage_edges=[])
    pol = AdmissionPolicy(
        entries=[
            AdmissionPolicyEntry(
                study="S-generic",
                version="1.0",
                code_sha="b" * 40,
                manifest_hash="d" * 64,
                package_fingerprint=pkg.package_fingerprint,
            )
        ]
    )
    svc = RegistryService(pol)
    svc.ingest(pkg.to_json())
    assert svc.get("MissingData", "1.0") is None
    assert svc.get("MissingManifest", "1.0") is None
    assert svc.get("DemoBase", "1.0") is None
    snap = svc.snapshot()
    assert snap.get_by_identity("MissingData", "1.0") is None


def test_path_secret_model_copy_note_node_refusal() -> None:
    from traffictwin.research_registry.ingestion import ImportReceipt
    from traffictwin.research_registry.lineage import (
        LineageGraph,
        StudyVersionIdentity,
    )

    with pytest.raises((ValidationError, ValueError), match="private"):
        ResearchStudyRecord(
            study="S-001",
            version="1.0",
            title="see /Users/alice/data",
            question="Valid question with sufficient length for testing purposes?",
            status=StudyStatus.PLANNED,
            evidence_standing=EvidenceStanding.UNAVAILABLE,
            admission_status=AdmissionStatus.NOT_APPLICABLE,
        )
    with pytest.raises((ValidationError, ValueError), match="secret"):
        ResearchStudyRecord(
            study="S-002",
            version="1.0",
            title="api_key leak test",
            question="Valid question with sufficient length for testing purposes?",
            status=StudyStatus.PLANNED,
            evidence_standing=EvidenceStanding.UNAVAILABLE,
            admission_status=AdmissionStatus.NOT_APPLICABLE,
        )
    pkg = build_demo_study_package()
    pol = build_demo_admission_policy(pkg)
    _, receipt = pkg.to_json(), None
    _, receipt = __import__(
        "traffictwin.research_registry.ingestion", fromlist=["ingest_package"]
    ).ingest_package(pkg.to_json(), pol)
    mutated = receipt.model_copy(update={"note": "wrong note"})
    with pytest.raises(ValidationError):
        ImportReceipt.model_validate(mutated.model_dump(mode="json"))
    object.__setattr__(mutated, "note", "wrong note")
    with pytest.raises(ValidationError):
        ImportReceipt.model_validate(mutated.model_dump(mode="json"))
    n = StudyVersionIdentity(study="DemoBase", version="1.0")
    n2 = n.model_copy(deep=True)
    object.__setattr__(n2, "study", "/tmp/bad")  # noqa: S108
    with pytest.raises(ValidationError):
        LineageGraph.build([n2, StudyVersionIdentity(study="DemoExtended", version="1.0")], [])
