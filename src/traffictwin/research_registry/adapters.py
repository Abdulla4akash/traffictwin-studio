"""Synthetic registry fixtures. No study execution, observations or external data."""

from __future__ import annotations

from traffictwin.research_registry.ingestion import (
    AdmissionPolicy,
    AdmissionPolicyEntry,
    ResearchStudyPackage,
)
from traffictwin.research_registry.lineage import LineageEdge, RelationshipType
from traffictwin.research_registry.models import (
    AdmissionStatus,
    DeclaredSummary,
    EvidenceStanding,
    PerDrawValue,
    ResearchStudyRecord,
    StudyStatus,
)


def build_demo_records() -> list[ResearchStudyRecord]:
    """Illustrate an admitted package with synthetic values and placeholder hashes."""
    return [
        ResearchStudyRecord(
            study=study,
            version="1.0",
            title=f"Synthetic demo — {title}",
            question=question,
            status=StudyStatus.COMPLETED,
            admission_status=AdmissionStatus.ADMITTED,
            evidence_standing=EvidenceStanding.AVAILABLE,
            code_sha=digit * 40,
            manifest_hash=digit * 64,
            replication_unit="sample_batch",
            seeds=[1, 2],
            draws=[1, 2],
            primary_metrics=[metric],
            per_draw_values=[
                PerDrawValue(draw=1, metric=metric, value=low),
                PerDrawValue(draw=2, metric=metric, value=high),
            ],
            declared_summary=DeclaredSummary(
                metric=metric,
                estimate=(low + high) / 2,
                ci_lower=low,
                ci_upper=high,
                method="Synthetic example mean and range",
            )
            if study != "DemoBase"
            else None,
            limitations=["Synthetic demo only. All values and source hashes are placeholders."],
            non_claims=["No experiment was run. These examples provide no research evidence."],
            product_links=["README.md"],
        )
        for study, digit, title, question, metric, low, high in (
            (
                "DemoBase",
                "1",
                "Batch sizes",
                "How many rows are in each example batch?",
                "rows",
                8,
                12,
            ),
            (
                "DemoExtended",
                "2",
                "Larger batches",
                "How does the example range change with larger batches?",
                "rows",
                16,
                24,
            ),
            (
                "DemoUnique",
                "3",
                "Distinct rows",
                "How many distinct rows are in each larger batch?",
                "unique_rows",
                14,
                22,
            ),
        )
    ]


def build_unavailable_index_records() -> list[ResearchStudyRecord]:
    """Demonstrate missing inputs separately from the admitted package."""
    return [
        ResearchStudyRecord(
            study=study,
            version="1.0",
            title=f"Synthetic demo — missing {item}",
            question=f"Can this example be verified without its {item}?",
            status=StudyStatus.UNAVAILABLE,
            evidence_standing=EvidenceStanding.UNAVAILABLE,
            admission_status=AdmissionStatus.NOT_ADMITTED,
            limitations=[f"Synthetic demo only. No {item} was supplied."],
        )
        for study, item in (("MissingData", "dataset"), ("MissingManifest", "manifest"))
    ]


def build_demo_study_package() -> ResearchStudyPackage:
    edges = [
        LineageEdge.build(
            source_study=source,
            source_version="1.0",
            target_study=target,
            target_version="1.0",
            relationship=relationship,
            declared_source="Synthetic registry demo",
            provenance_identity="synthetic-demo-v1",
            rationale=rationale,
        )
        for source, target, relationship, rationale in (
            ("DemoBase", "DemoExtended", RelationshipType.EXTENDS, "Use larger example batches."),
            (
                "DemoBase",
                "DemoUnique",
                RelationshipType.ROBUSTNESS_CHECK,
                "Change both batch size and counting rule.",
            ),
            (
                "DemoExtended",
                "DemoUnique",
                RelationshipType.CONSTRUCT_VALIDITY,
                "Count distinct rows in the larger batches.",
            ),
        )
    ]
    return ResearchStudyPackage.build(records=build_demo_records(), lineage_edges=edges)


def build_demo_admission_policy(pkg: ResearchStudyPackage | None = None) -> AdmissionPolicy:
    """Only the built-in demo can supply the allowlist, never caller content."""
    demo = build_demo_study_package()
    if pkg is not None and ResearchStudyPackage.model_validate(pkg.model_dump(mode="json")) != demo:
        raise ValueError("expected the exact synthetic demo package")
    return AdmissionPolicy(
        entries=[
            AdmissionPolicyEntry(
                study=r.study,
                version=r.version,
                code_sha=r.code_sha,
                manifest_hash=r.manifest_hash,
                package_fingerprint=demo.package_fingerprint,
            )
            for r in demo.records
            if r.code_sha and r.manifest_hash
        ]
    )
