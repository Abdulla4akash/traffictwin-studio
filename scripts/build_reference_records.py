"""Package the public reference files used by the read-only Studio views."""

from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "src/traffictwin/resources/manchester_records.zip"

# Keep the input list explicit. Never include a workspace or a whole research directory.
PUBLIC_RECORDS = (
    "docs/integration/evidence/manchester_chain_restoration_20260728.json",
    "docs/integration/evidence/manchester_dft_temporal_profile_20260725.json",
    "docs/integration/evidence/manchester_map_match_candidates_20260725.json",
    "docs/integration/evidence/manchester_map_match_policy_v11_20260725.json",
    "docs/integration/manchester_map_matching_decision_worksheet.md",
    "docs/platform/bods_schedule.json",
    "docs/xai_audit.md",
    "docs/xai_provenance.md",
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
