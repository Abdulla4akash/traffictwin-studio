"""Public record identity and coverage boundaries."""

from pathlib import Path

import pytest

from traffictwin.platform.evidence_matrix import (
    CANDIDATES,
    RECONCILIATION,
    SCHEDULE,
    EvidenceMatrixError,
    build_evidence_matrix,
)
from traffictwin.resources import studio

ROOT = Path(__file__).resolve().parents[2]


def test_installed_coverage_matches_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix = build_evidence_matrix(ROOT)
    monkeypatch.setattr(studio, "_checkout", lambda: None)
    with studio.reference_root() as records:
        assert build_evidence_matrix(records).digest() == matrix.digest()
    assert [(row.count, row.unit) for row in matrix.rows] == [
        (305, "sites"),
        (305, "sites"),
        (204, "planned snapshots"),
    ]
    assert matrix.rows[-1].standing == "collection plan"


@pytest.mark.parametrize("index", range(3))
def test_changed_missing_and_linked_record_refuse(tmp_path: Path, index: int) -> None:
    sources = (CANDIDATES, RECONCILIATION, SCHEDULE)
    for source in sources:
        path = tmp_path / source.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.read(ROOT))
    target = tmp_path / sources[index].path
    target.write_bytes(b"{}")
    with pytest.raises(EvidenceMatrixError, match="Digest mismatch"):
        build_evidence_matrix(tmp_path)
    target.unlink()
    with pytest.raises(EvidenceMatrixError, match="Missing"):
        build_evidence_matrix(tmp_path)
    target.symlink_to(ROOT / sources[index].path)
    with pytest.raises(EvidenceMatrixError, match="linked"):
        build_evidence_matrix(tmp_path)
