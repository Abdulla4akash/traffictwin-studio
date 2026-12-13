"""Package the public reference files used by the read-only Studio views."""

from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "src/traffictwin/resources/studio_records.zip"

# Keep the input list explicit. Never include a workspace or a whole research directory.
PUBLIC_RECORDS = (
    "docs/evaluation/actor_crossover_results_20260730.md",
    "docs/evaluation/baseline_invariance_results_20260728.md",
    "docs/evaluation/bbus_sparse64_clean_rerun_owner_admission_20260802.json",
    "docs/evaluation/bbus_sparse64_clean_rerun_results_20260730.md",
    "docs/evaluation/bbus_sparse64_homecoming_results_20260730.md",
    "docs/evaluation/capacity_confirmatory_results_20260728.md",
    "docs/evaluation/capacity_grid_results_20260728.md",
    "docs/evaluation/capacity_pilot_results_20260727.md",
    "docs/evaluation/capacity_study_detailed_findings.md",
    "docs/evaluation/capacity_sweep_completion_results_20260728.md",
    "docs/evaluation/ceiling_law_prediction_results_20260729.md",
    "docs/evaluation/experiment_catalogue_20260730.md",
    "docs/evaluation/latency_tail_analysis_20260728.md",
    "docs/evaluation/onset_scaling_prediction_results_20260730.md",
    "docs/evaluation/pilot_dynamics_analysis_20260728.md",
    "docs/evaluation/rsu_association_analysis_20260729.md",
    "docs/experiments_and_findings_20260728.md",
    "docs/integration/evidence/bdomain_full_campaign_preservation_20260728.json",
    "docs/integration/evidence/bmask_full_campaign_preservation_20260728.json",
    "docs/integration/evidence/manchester_chain_restoration_20260728.json",
    "docs/integration/evidence/manchester_dft_temporal_profile_20260725.json",
    "docs/integration/evidence/manchester_map_match_candidates_20260725.json",
    "docs/integration/evidence/manchester_map_match_policy_v11_20260725.json",
    "docs/integration/manchester_map_matching_decision_worksheet.md",
    "docs/platform/bods_schedule.json",
    "docs/platform/outcome_predictor_fit.json",
    "docs/producer_citation_requirements.md",
    "docs/research_directions_v2.md",
)


def pack_records(root: Path = ROOT) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for relative in PUBLIC_RECORDS:
            source = root / relative
            if source.resolve() != root.resolve() / relative or not source.is_file():
                raise ValueError(f"Missing or linked reference record {relative}")
            member = ZipInfo(relative)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, source.read_bytes())
    return output.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare with the installed archive.")
    args = parser.parse_args()
    payload = pack_records()
    if args.check:
        if ARCHIVE.read_bytes() != payload:
            raise SystemExit("Studio reference records differ from their sources.")
    else:
        ARCHIVE.write_bytes(payload)
    print(f"{len(PUBLIC_RECORDS)} records · SHA-256 {hashlib.sha256(payload).hexdigest()}")


if __name__ == "__main__":
    main()
