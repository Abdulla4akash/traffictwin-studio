"""Integrity checks for the Phase-186 committed-input and handoff audit."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
RECORD = (
    ROOT / "docs" / "integration" / "evidence" / "v07_local_input_and_handoff_audit_20260802.json"
)
DECISION_PACK = ROOT / "docs" / "v07_external_decision_pack.md"
PYPROJECT = ROOT / "pyproject.toml"
CITATION = ROOT / "CITATION.cff"


def _record() -> dict[str, Any]:
    payload: object = json.loads(RECORD.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return cast(dict[str, Any], payload)


def test_all_bound_artifacts_match_exact_bytes_and_digests() -> None:
    artifacts = _record()["bound_artifacts"]
    assert len(artifacts) == 9
    assert len({artifact["path"] for artifact in artifacts}) == len(artifacts)
    assert sum((ROOT / item["path"]).parent == RECORD.parent for item in artifacts) == 3
    for artifact in artifacts:
        path = ROOT / artifact["path"]
        # Manuscript and deck integrity tests run with those files in the archive.
        if path.parent != RECORD.parent:
            assert not path.exists()
            continue
        content = path.read_bytes()
        assert len(content) == artifact["bytes"]
        assert hashlib.sha256(content).hexdigest() == artifact["sha256"]


def test_all_eight_programme_slices_are_distinct_and_ordered() -> None:
    slices = _record()["programme_slices"]
    assert [item["phase"] for item in slices] == list(range(173, 181))
    assert len({item["commit"] for item in slices}) == 8
    assert len({item["slice"] for item in slices}) == 8


def test_phase_186_release_boundary_remains_historical_and_fail_closed() -> None:
    record = _record()
    boundary = record["release_boundary"]
    external = record["external_state"]
    assert boundary == {
        "package_version": "0.6.0",
        "citation_version": "0.6.0",
        "final_v070_tag_present": False,
        "version_change_authorized": False,
        "tag_or_release_created_by_phase": False,
    }
    assert external["network_decision_missing"] is False
    assert external["producer_attestation_policy_missing"] is False
    for field, value in external.items():
        if field not in {"network_decision_missing", "producer_attestation_policy_missing"}:
            assert value is False
    assert record["capability_accepted"] is False
    assert record["scientific_evidence_created"] is False
    assert record["supervisor_or_ethics_approval_created"] is False
    # The immutable Phase-186 record must keep the exact state observed on 2 August.
    # The owner-authorised 0.7.0 integration happened later and updates only current
    # package metadata, not the historical evidence record above.
    assert re.search(r'^version = "0\.7\.0"$', PYPROJECT.read_text(), re.MULTILINE)
    assert re.search(r"^version: 0\.7\.0$", CITATION.read_text(), re.MULTILINE)


def test_audit_is_path_free_and_does_not_claim_private_inspection() -> None:
    text = RECORD.read_text(encoding="utf-8")
    record = _record()
    assert record["scope"] == "git_tracked_repository_inputs_only"
    assert record["ignored_or_private_workspace_inspected"] is False
    assert "/".join(("", "Users", "")) not in text
    assert "credential" not in text.lower()


def test_decision_pack_no_longer_calls_resolved_inputs_missing() -> None:
    text = DECISION_PACK.read_text(encoding="utf-8")
    assert "Five recorded decisions block" not in text
    assert "Resolved input: Manchester SUMO network" in text
    assert "Resolved policy: v0.6 producer attestation" in text
    assert "Decision needed (open question 15)" not in text
    assert "owner-policy v1.1 has frozen" in text
