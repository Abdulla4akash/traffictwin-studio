"""Coverage of packaged Manchester records, with separate units and standing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict


class EvidenceMatrixError(RuntimeError):
    """The selected public record is unavailable or changed."""


class MatrixModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class SourceBinding(MatrixModel):
    path: str
    sha256: str

    def read(self, root: Path) -> bytes:
        path = root / self.path
        try:
            if path.resolve() != root.resolve() / self.path or not path.is_file():
                raise EvidenceMatrixError(f"Missing or linked record {self.path}")
            payload = path.read_bytes()
        except OSError as exc:
            raise EvidenceMatrixError(f"Cannot read {self.path}") from exc
        if hashlib.sha256(payload).hexdigest() != self.sha256:
            raise EvidenceMatrixError(f"Digest mismatch for {self.path}")
        return payload


CANDIDATES = SourceBinding(
    path="docs/integration/evidence/manchester_map_match_candidates_20260725.json",
    sha256="d6fd8f21c4f05084c1db42a3259d8755fbbf181a436601298ebf13766d4a2b28",
)
RECONCILIATION = SourceBinding(
    path="docs/integration/evidence/manchester_map_match_policy_v11_20260725.json",
    sha256="f73f9421f1029ffe9ff1db1fc6c0bb4b5ab2bd83a13b03b8b73e6dc5d4258d29",
)
SCHEDULE = SourceBinding(
    path="docs/platform/bods_schedule.json",
    sha256="663834a528e6b56011a8d16a3f69365d3afe06c7ac345683365018183902a8be",
)


class EvidenceMatrixRow(MatrixModel):
    record: str
    standing: Literal["exploratory candidate", "collection plan"]
    count: int
    unit: str
    scope: str
    source: SourceBinding


class EvidenceMatrix(MatrixModel):
    rows: tuple[EvidenceMatrixRow, ...]

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def build_evidence_matrix(repo_root: Path) -> EvidenceMatrix:
    initial = json.loads(CANDIDATES.read(repo_root))
    revised = json.loads(RECONCILIATION.read(repo_root))
    schedule = json.loads(SCHEDULE.read(repo_root))
    return EvidenceMatrix(
        rows=(
            EvidenceMatrixRow(
                record="DfT map matching 1.0",
                standing="exploratory candidate",
                count=initial["inputs"]["sites_matched"],
                unit="sites",
                scope="Clear candidates still require analyst review.",
                source=CANDIDATES,
            ),
            EvidenceMatrixRow(
                record="DfT map matching 1.1",
                standing="exploratory candidate",
                count=revised["reconciliation_v1_0_versus_v1_1"]["observations_total"],
                unit="sites",
                scope="Same sites as 1.0. Policy acceptance only, no human validation.",
                source=RECONCILIATION,
            ),
            EvidenceMatrixRow(
                record="BODS bus positions",
                standing="collection plan",
                count=sum(session["snapshots"] for session in schedule["sessions"]),
                unit="planned snapshots",
                scope="Bus-only schedule. Collection and general traffic coverage are unknown.",
                source=SCHEDULE,
            ),
        )
    )
