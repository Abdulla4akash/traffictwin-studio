from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from traffictwin.config.capabilities import CapabilitySupport, default_export_import_manifest
from traffictwin.integration.external import (
    ConversionLevel,
    DiscoveryReportStatus,
    DiscoveryStatus,
    ExternalAdapterContract,
    ExternalSourceAdapter,
    ExternalSourceError,
    SemanticStatus,
    SumoExternalSourceAdapter,
    ValidationOutcome,
    discover_external_sources,
    external_source_adapters,
    external_source_catalogue,
    inspect_external_source,
)
from traffictwin.integration.sumo import sumo_results_capability_manifest

SUMO_FIXTURE = Path("tests/fixtures/sumo/square_public")
PRODUCER_TERMS = ("randy", "vec_env", "tos_data", "tos-data")


class _SecondMarkerAdapter(SumoExternalSourceAdapter):
    """Neutral test-only adapter that deliberately shares the SUMO discovery marker."""

    adapter_id = "second_marker_adapter"

    def contract(self) -> ExternalAdapterContract:
        contract = SumoExternalSourceAdapter().contract()
        capabilities = contract.capabilities.model_copy(update={"adapter": self.adapter_id})
        return contract.model_copy(
            update={"adapter_id": self.adapter_id, "capabilities": capabilities}
        )


def _two_marker_adapters() -> tuple[ExternalSourceAdapter, ...]:
    return (SumoExternalSourceAdapter(), _SecondMarkerAdapter())


def _inventory(root: Path) -> dict[str, tuple[str, int, int]]:
    return {
        path.relative_to(root).as_posix(): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_size,
            path.stat().st_mtime_ns,
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_catalogue_publishes_closed_runtime_checkable_reference_adapters() -> None:
    adapters = external_source_adapters()
    catalogue = external_source_catalogue()

    assert [adapter.adapter_id for adapter in adapters] == ["sumo_results_v1"]
    assert all(isinstance(adapter, ExternalSourceAdapter) for adapter in adapters)
    assert [adapter.adapter_id for adapter in catalogue.adapters] == ["sumo_results_v1"]
    assert catalogue.capability_id == "OPS-05"
    assert catalogue.contract_version == "traffictwin-external-source-v1"
    assert len(catalogue.fingerprint()) == 64
    assert catalogue.fingerprint() == external_source_catalogue().fingerprint()
    assert "dynamic plugin discovery or uploaded adapter code" in catalogue.exclusions


def test_external_contract_is_producer_neutral() -> None:
    catalogue_text = external_source_catalogue().canonical_json().lower()

    for term in PRODUCER_TERMS:
        assert term not in catalogue_text
    assert "tos" not in {adapter.adapter_id for adapter in external_source_adapters()}


def test_reference_contract_keeps_conversion_and_semantics_explicit() -> None:
    sumo = SumoExternalSourceAdapter().contract()

    assert sumo.conversion.level is ConversionLevel.PARTIAL_CANONICAL
    assert sumo.conversion.canonical_outputs == ["TripRecord for departed valid tripinfo records"]
    assert sumo.capabilities.supports.run_bundle_import is CapabilitySupport.TRUE
    assert any(field.canonical_target for field in sumo.field_semantics)
    assert any(
        field.canonical_target is None and field.status is not SemanticStatus.CONFIRMED
        for field in sumo.field_semantics
    )


def test_ops05_capability_truth_is_visible_for_both_product_boundaries() -> None:
    assert (
        default_export_import_manifest().supports.generalised_external_source_contract
        is CapabilitySupport.TRUE
    )
    assert (
        sumo_results_capability_manifest().supports.generalised_external_source_contract
        is CapabilitySupport.TRUE
    )


def test_discovery_selects_sumo_by_exact_marker_without_deep_parsing() -> None:
    report = discover_external_sources(SUMO_FIXTURE)

    assert report.status is DiscoveryReportStatus.ONE_MATCH
    assert report.candidate_adapter_ids == ["sumo_results_v1"]
    assert report.results[0].status is DiscoveryStatus.MATCHED
    assert report.results[0].matched_markers == ["sumo-source.yaml"]
    assert len(report.results) == 1
    assert not report.mutations_performed
    assert "/Users/" not in report.canonical_json()


def test_unknown_ambiguous_and_symlinked_sources_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown = tmp_path / "unknown"
    unknown.mkdir()
    assert discover_external_sources(unknown).status is DiscoveryReportStatus.NO_MATCH
    with pytest.raises(ExternalSourceError, match="no registered"):
        inspect_external_source(unknown)

    ambiguous = tmp_path / "ambiguous"
    shutil.copytree(SUMO_FIXTURE, ambiguous)
    assert discover_external_sources(ambiguous).status is DiscoveryReportStatus.ONE_MATCH
    report = discover_external_sources(ambiguous, adapters=_two_marker_adapters())
    assert report.status is DiscoveryReportStatus.AMBIGUOUS
    assert report.candidate_adapter_ids == ["second_marker_adapter", "sumo_results_v1"]
    monkeypatch.setattr(
        "traffictwin.integration.external.service.external_source_adapters",
        _two_marker_adapters,
    )
    with pytest.raises(ExternalSourceError, match="multiple"):
        inspect_external_source(ambiguous)
    explicit = inspect_external_source(ambiguous, adapter_id="sumo_results_v1")
    assert explicit.adapter_id == "sumo_results_v1"
    monkeypatch.undo()

    symlink = tmp_path / "source-link"
    symlink.symlink_to(SUMO_FIXTURE.resolve(), target_is_directory=True)
    blocked = discover_external_sources(symlink)
    assert blocked.status is DiscoveryReportStatus.BLOCKED
    assert all(item.status is DiscoveryStatus.BLOCKED for item in blocked.results)
    with pytest.raises(ExternalSourceError, match="blocked"):
        inspect_external_source(symlink)

    marker_link = tmp_path / "marker-link"
    marker_link.mkdir()
    (marker_link / "sumo-source.yaml").symlink_to((SUMO_FIXTURE / "sumo-source.yaml").resolve())
    blocked_marker = discover_external_sources(marker_link)
    assert blocked_marker.status is DiscoveryReportStatus.BLOCKED
    sumo = next(item for item in blocked_marker.results if item.adapter_id == "sumo_results_v1")
    assert sumo.status is DiscoveryStatus.BLOCKED
    assert sumo.unsafe_markers == ["sumo-source.yaml"]


def test_explicit_adapter_must_exist_and_match_markers(tmp_path: Path) -> None:
    package = tmp_path / "unmarked"
    package.mkdir()
    (package / "evals").mkdir()
    (package / "evals/eval_results_master.csv").write_text("not,parsed\n", encoding="utf-8")

    with pytest.raises(ExternalSourceError, match="unknown external-source adapter"):
        inspect_external_source(package, adapter_id="invented")
    with pytest.raises(ExternalSourceError, match="unknown external-source adapter"):
        inspect_external_source(package, adapter_id="tos_data_read_only")
    with pytest.raises(ExternalSourceError, match="did not safely match"):
        inspect_external_source(package, adapter_id="sumo_results_v1")


def test_sumo_inspection_is_deterministic_path_free_and_non_mutating(tmp_path: Path) -> None:
    package = tmp_path / "public-sumo"
    shutil.copytree(SUMO_FIXTURE, package)
    before = _inventory(package)

    first = inspect_external_source(package)
    second = inspect_external_source(package)

    assert first.adapter_id == "sumo_results_v1"
    assert first.validation.outcome is ValidationOutcome.ACCEPTED_WITH_WARNINGS
    assert first.validation.accepted_for_declared_import
    assert first.validation.output_counts == {
        "canonical_trips": 127,
        "source_summary_steps": 1800,
        "source_trip_observations": 142,
    }
    assert first.conversion.level is ConversionLevel.PARTIAL_CANONICAL
    provenance = {item.key: item for item in first.observed_provenance}
    assert provenance["licence_spdx"].status is SemanticStatus.CONFIRMED
    assert provenance["redistribution_allowed"].value is True
    assert len(first.validation.source_fingerprint or "") == 64
    assert first.fingerprint() == second.fingerprint()
    assert first.canonical_json() == second.canonical_json()
    assert str(package.resolve()) not in first.canonical_json()
    assert before == _inventory(package)


def test_rejected_source_still_returns_typed_validation_without_conversion_claim(
    tmp_path: Path,
) -> None:
    package = tmp_path / "broken-sumo"
    shutil.copytree(SUMO_FIXTURE, package)
    (package / "tripinfo.xml").write_text("<broken>", encoding="utf-8")

    inspection = inspect_external_source(package)

    assert inspection.validation.outcome is ValidationOutcome.REJECTED
    assert not inspection.validation.accepted_for_declared_import
    assert inspection.validation.output_counts["canonical_trips"] == 0
    assert inspection.conversion.level is ConversionLevel.PARTIAL_CANONICAL
    assert "SUMO_FILE_CHECKSUM_MISMATCH" in inspection.validation.finding_codes
