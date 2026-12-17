"""Reconcile two exploratory map-matching policies on the same Manchester sites."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from traffictwin.platform.evidence_matrix import CANDIDATES, RECONCILIATION, EvidenceMatrixError


class Transition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    origin: str = Field(alias="from")
    destination: str = Field(alias="to")
    path: str | None
    observations: int = Field(gt=0)


class ObservatoryBundle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    total: int
    queued: int
    override_edges: int
    transitions: tuple[Transition, ...]

    def select(self, destination: str | None = None) -> tuple[Transition, ...]:
        return tuple(
            row for row in self.transitions if destination is None or row.destination == destination
        )

    @property
    def override_sites(self) -> int:
        return sum(
            row.observations
            for row in self.transitions
            if row.path == "exact_reference_family_override"
        )


def build_observatory_bundle(repo_root: Path) -> ObservatoryBundle:
    original = json.loads(CANDIDATES.read(repo_root))
    revised = json.loads(RECONCILIATION.read(repo_root))
    comparison = revised["reconciliation_v1_0_versus_v1_1"]
    queue = comparison["manual_review_queue"]
    counts = revised["readmission_versus_application"]["denominators"]
    bundle = ObservatoryBundle(
        total=comparison["observations_total"],
        queued=queue["queued_total"],
        override_edges=counts["override_applied_candidate_edges"],
        transitions=tuple(Transition.model_validate(row) for row in comparison["transitions"]),
    )
    before: Counter[str] = Counter()
    after: Counter[str] = Counter()
    for row in bundle.transitions:
        before[row.origin] += row.observations
        after[row.destination] += row.observations
    if not (
        original["inputs"]["observations"] == revised["inputs"]["observations"]
        and before == comparison["v1_0"] == original["outcomes"]["confidence"]
        and after == Counter(comparison["v1_1"])
        and before.total()
        == bundle.total
        == bundle.queued + after["owner_policy_accepted_candidate"]
        and bundle.override_sites == counts["override_accepted_rows"]
    ):
        raise EvidenceMatrixError("Map-matching site counts or source identities disagree")
    return bundle
