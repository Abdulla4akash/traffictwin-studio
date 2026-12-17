"""Site counts remain separate from edge counts and human acceptance."""

from pathlib import Path

import pytest

from traffictwin.platform.evidence_matrix import CANDIDATES, RECONCILIATION, EvidenceMatrixError
from traffictwin.platform.observatory import build_observatory_bundle

ROOT = Path(__file__).resolve().parents[2]


def test_site_transitions_and_override_units() -> None:
    bundle = build_observatory_bundle(ROOT)
    assert bundle.total == sum(row.observations for row in bundle.select()) == 305
    assert bundle.queued == 174
    assert bundle.override_sites == 25
    assert bundle.override_edges == 51
    selected = bundle.select("owner_policy_accepted_candidate")
    assert {row.origin: row.observations for row in selected} == {
        "clear_candidate": 106,
        "no_suitable_candidate": 12,
        "review_required": 13,
    }
    assert bundle.select("unknown") == ()


def test_missing_or_changed_reconciliation_refuses(tmp_path: Path) -> None:
    path = tmp_path / CANDIDATES.path
    path.parent.mkdir(parents=True)
    path.write_bytes(CANDIDATES.read(ROOT))
    with pytest.raises(EvidenceMatrixError, match="Missing"):
        build_observatory_bundle(tmp_path)
    (tmp_path / RECONCILIATION.path).write_bytes(RECONCILIATION.read(ROOT) + b" ")
    with pytest.raises(EvidenceMatrixError, match="Digest mismatch"):
        build_observatory_bundle(tmp_path)
