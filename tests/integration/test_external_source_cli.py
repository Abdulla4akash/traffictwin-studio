from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from traffictwin.cli import app
from traffictwin.integration.external import (
    ExternalAdapterContract,
    ExternalSourceAdapter,
    SumoExternalSourceAdapter,
)

SUMO_FIXTURE = Path("tests/fixtures/sumo/square_public")


class _SecondMarkerAdapter(SumoExternalSourceAdapter):
    """Neutral test-only adapter that deliberately shares the SUMO discovery marker."""

    adapter_id = "second_marker_adapter"

    def contract(self) -> ExternalAdapterContract:
        contract = SumoExternalSourceAdapter().contract()
        capabilities = contract.capabilities.model_copy(update={"adapter": self.adapter_id})
        return contract.model_copy(
            update={"adapter_id": self.adapter_id, "capabilities": capabilities}
        )


def _hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_external_cli_contract_discovery_and_sumo_inspection_are_portable(
    tmp_path: Path,
) -> None:
    package = tmp_path / "sumo"
    shutil.copytree(SUMO_FIXTURE, package)
    before = _hashes(package)
    runner = CliRunner()

    catalogue = runner.invoke(
        app,
        ["integration", "external", "contract", "--format", "json"],
    )
    contract = runner.invoke(
        app,
        [
            "integration",
            "external",
            "contract",
            "--adapter",
            "sumo_results_v1",
            "--format",
            "json",
        ],
    )
    discovery = runner.invoke(
        app,
        ["integration", "external", "discover", str(package), "--format", "json"],
    )
    inspection = runner.invoke(
        app,
        ["integration", "external", "inspect", str(package), "--format", "json"],
    )

    assert catalogue.exit_code == 0, catalogue.output
    assert contract.exit_code == 0, contract.output
    assert discovery.exit_code == 0, discovery.output
    assert inspection.exit_code == 0, inspection.output
    assert json.loads(catalogue.output)["capability_id"] == "OPS-05"
    assert json.loads(contract.output)["conversion"]["level"] == "partial_canonical"
    assert json.loads(discovery.output)["candidate_adapter_ids"] == ["sumo_results_v1"]
    payload = json.loads(inspection.output)
    assert payload["validation"]["outcome"] == "accepted_with_warnings"
    assert payload["validation"]["output_counts"]["canonical_trips"] == 127
    assert payload["conversion"]["level"] == "partial_canonical"
    assert str(package.resolve()) not in inspection.output
    assert before == _hashes(package)


def test_external_cli_rejects_retired_producer_adapter(tmp_path: Path) -> None:
    package = tmp_path / "evaluation-package"
    package.mkdir()
    (package / "evals").mkdir()
    (package / "evals/eval_results_master.csv").write_text("unparsed\n", encoding="utf-8")
    runner = CliRunner()

    catalogue = runner.invoke(app, ["integration", "external", "contract", "--format", "json"])
    discovery = runner.invoke(
        app,
        ["integration", "external", "discover", str(package), "--format", "json"],
    )
    inspection = runner.invoke(
        app,
        ["integration", "external", "inspect", str(package), "--adapter", "tos_data_read_only"],
    )

    assert catalogue.exit_code == 0, catalogue.output
    assert [item["adapter_id"] for item in json.loads(catalogue.output)["adapters"]] == [
        "sumo_results_v1"
    ]
    assert discovery.exit_code == 1
    assert json.loads(discovery.output)["status"] == "no_match"
    assert inspection.exit_code == 1
    assert "unknown external-source adapter 'tos_data_read_only'" in inspection.output


def test_external_cli_fails_closed_for_unknown_and_ambiguous_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown = tmp_path / "unknown"
    unknown.mkdir()
    runner = CliRunner()

    discovery = runner.invoke(
        app,
        ["integration", "external", "discover", str(unknown), "--format", "json"],
    )
    inspection = runner.invoke(
        app,
        ["integration", "external", "inspect", str(unknown), "--format", "json"],
    )

    assert discovery.exit_code == 1
    assert json.loads(discovery.output)["status"] == "no_match"
    assert inspection.exit_code == 1
    assert "no registered external-source adapter" in inspection.output

    ambiguous = tmp_path / "ambiguous"
    shutil.copytree(SUMO_FIXTURE, ambiguous)

    def two_marker_adapters() -> tuple[ExternalSourceAdapter, ...]:
        return (SumoExternalSourceAdapter(), _SecondMarkerAdapter())

    monkeypatch.setattr(
        "traffictwin.integration.external.service.external_source_adapters",
        two_marker_adapters,
    )
    result = runner.invoke(
        app,
        ["integration", "external", "inspect", str(ambiguous)],
    )
    assert result.exit_code == 1
    assert "multiple external-source adapters matched" in result.output
