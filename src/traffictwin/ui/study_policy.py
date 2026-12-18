"""Data-only learned placement inputs for the trace study view."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import streamlit as st

from traffictwin.env.holdout import TrainingManifest
from traffictwin.env.study_plan import FrozenStudy, PlacementTable, StudyPlan, digest, read_record


@dataclass(frozen=True)
class PolicyInputs:
    """Files on screen, compared with the exact identities in a frozen protocol."""

    artifact: bytes | None = None
    manifest: TrainingManifest | None = None
    ready: bool = True

    def matches(self, frozen: FrozenStudy) -> bool:
        policy_hash = hashlib.sha256(self.artifact).hexdigest() if self.artifact else None
        training_hash = digest(self.manifest.model_dump(mode="json")) if self.manifest else None
        return (
            self.ready
            and policy_hash == frozen.policy_sha256
            and training_hash == frozen.training_sha256
        )


def policy_inputs(plan: StudyPlan | str) -> PolicyInputs:
    if isinstance(plan, str) or "learned" not in plan.policies:
        return PolicyInputs()

    st.markdown("**Learned placement**")
    st.caption(
        "Use the placement table from examples/held_out_placement.py or supply your own. "
        "The table maps each ingress to one destination. Only JSON data is accepted."
    )
    left, right = st.columns(2)
    table = left.file_uploader(
        "Placement table JSON", type="json", key="trace_study_table", max_upload_size=1
    )
    history = right.file_uploader(
        "Training manifest JSON (optional)",
        type="json",
        key="trace_study_history",
        max_upload_size=4,
    )
    if table is None:
        st.info("Add a placement table to freeze a design that includes the learned rule.")
        return PolicyInputs(ready=False)
    artifact = table.getvalue()
    try:
        read_record(PlacementTable, artifact)
    except ValueError:
        st.error("Check the table format. Use traffictwin.placement.v1 and an actions object.")
        return PolicyInputs(ready=False)
    if history is None:
        st.warning("Training overlap will be unverified. Add a manifest to check the split.")
        return PolicyInputs(artifact=artifact)
    try:
        manifest = read_record(TrainingManifest, history.getvalue())
    except ValueError:
        st.error("Check the training manifest. Use JSON from build_training_manifest.")
        return PolicyInputs(ready=False)
    if manifest.artifact_sha256 != hashlib.sha256(artifact).hexdigest():
        st.error("The training manifest refers to a different placement table.")
        return PolicyInputs(ready=False)
    references = (*manifest.training_traces, *(manifest.tuning_traces or ()))
    tracks = sum(len(ref.vehicles) for ref in references)
    if tracks * plan.vehicles * len(plan.mobility_seeds) > 2_000_000:
        st.error(
            "This overlap check is too large for Studio. Use the command line or fewer traces."
        )
        return PolicyInputs(ready=False)
    st.caption(
        f"Training history supplied for {len(manifest.training_traces)} traces. "
        "Freezing checks for shared workload seeds and matching journeys."
    )
    return PolicyInputs(artifact=artifact, manifest=manifest)


def show_holdout(check: dict[str, Any] | None) -> None:
    """Display the coverage of a declaration alongside the descriptive gap."""

    if not check:
        return
    st.markdown("**Training overlap**")
    if check["status"] == "unverified":
        st.warning("Unverified. No training history was supplied with this policy.")
        return
    st.write("No overlap detected with the declared training data.")
    st.caption(check["scope"])
    gap = check["generalisation_gap"]
    if gap["status"] == "available":
        cells = st.columns(3)
        cells[0].metric("Training on time", f"{gap['training_mean_on_time_rate']:.2%}")
        cells[1].metric("Evaluation on time", f"{gap['evaluation_mean_on_time_rate']:.2%}")
        cells[2].metric(
            "Evaluation minus training", f"{100 * gap['gap_evaluation_minus_training']:+.2f} pp"
        )
        if gap["ci95"]:
            low, high = gap["ci95"]
            st.caption(
                f"95% interval from {100 * low:+.2f} to {100 * high:+.2f} percentage points. "
                "The bootstrap resamples training and evaluation traces separately."
            )
        elif gap["uncertainty_note"]:
            st.caption(gap["uncertainty_note"])
    else:
        st.caption(gap["reason"])
    if check["notes"]:
        largest = max(item["matched_fraction"] for item in check["notes"])
        st.warning(
            f"Some journeys match. The largest partial match covers {largest:.1%} "
            "of vehicles. See the report JSON for details."
        )
    for warning in check["unchecked"]:
        st.warning(warning)
    rule = check["segment_check"]
    st.caption(
        f"Tuning history · {check['declared']['tuning'].replace('_', ' ')}. "
        "Scenario fingerprints are self-reported and unverified. "
        f"Segment matching uses {rule['window_samples']} samples per hash, "
        f"winnowing width {rule['winnow_window']}, {rule['min_shared_samples']} samples "
        f"per shared run and a {rule['min_shared_fraction']:.1%} vehicle threshold."
    )
