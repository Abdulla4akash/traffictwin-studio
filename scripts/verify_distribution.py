"""Check the maintained tree and optional built wheels without network access."""

from __future__ import annotations

import hashlib
import re
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
HOLD = (
    "LANE_09 = BLOCKED_BY_RESEARCHER_EXECUTION_HOLD",
    "E3_SCIENTIFIC_EXECUTION_NOT_AUTHORIZED",
    "evidence_state = NOT_EXECUTED",
    "result_availability = NO_E3_RESEARCH_RESULTS_AVAILABLE",
    "research_workloads_launched = 0",
)
RECEIPTS = {
    "e3_release_receipt.json": "0a4f6fc16bbd3485ce99f2440698f67c93a1beabad5370f4c1193a8a13e74168",
    "e3_product_traceability.json": (
        "74ca0664128facbb9135ad60e6ccb59d770a1c6625b20c96933b9aa543fc3f73"
    ),
}
RETIRED = re.compile(
    rb"randy|vec_env|tos[-_]data|vec_jax|eval_sumo_stage1_mc|"
    rb"integration[./](?:tos\b|vec_)|resources/research/|studio_records\.zip|"
    rb"followup_results|joint_confirmation_results|e2_resource_strategy_v1\.json|"
    rb"e3_dynamic_resource_v2\.json|Provides-Extra: (?:tos|vec)(?:\s|-)",
    re.I,
)
RECORDS = "traffictwin/resources/manchester_records.zip"
RECORD_DIGEST = "8da801ea8343fd3ed709b7c4316d99d75014ae9e92524a45c803845c6a6948f2"


def check_member(name: str, data: bytes) -> None:
    if RETIRED.search(name.encode()) or RETIRED.search(data):
        raise ValueError(f"Retired material in {name}")
    if name == RECORDS:
        if hashlib.sha256(data).hexdigest() != RECORD_DIGEST:
            raise ValueError("Unreviewed reference bundle")
    elif data.startswith((b"PK\x03\x04", b"\x1f\x8b", b"\x93NUMPY")) or name.lower().endswith(
        (".zip", ".npy", ".npz", ".tar", ".gz", ".pkl")
    ):
        raise ValueError(f"Unexpected archive or binary dataset in {name}")


def check_tree(root: Path) -> None:
    for name in ("AGENTS.md", "CLAUDE.md", "CONTROLLER.md"):
        text = (root / name).read_text(encoding="utf-8")
        for marker in HOLD:
            if marker not in text:
                raise ValueError(f"Missing hold marker in {name}: {marker}")
    for name, digest in RECEIPTS.items():
        data = (root / "docs/quality/hold" / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Changed hold receipt: {name}")
    for name in (
        "gpu",
        "docs/dissertation",
        "docs/research",
        "docs/evaluation",
        "docs/closure",
        "docs/correspondence",
    ):
        if (root / name).exists():
            raise ValueError(f"Archived material returned: {name}")
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if {"vec", "vec-runner", "tos"}.intersection(project["optional-dependencies"]):
        raise ValueError("Retired extra")
    for folder in ("src/traffictwin", "docs/reference/generated"):
        for path in (root / folder).rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if folder.startswith("docs") and path.name.lower().startswith(("vec_", "tos_")):
                raise ValueError(f"Retired reference: {path.name}")
            check_member(
                path.relative_to(root / "src" if folder.startswith("src") else root).as_posix(),
                path.read_bytes(),
            )


def check_wheel(path: Path) -> None:
    with ZipFile(path) as wheel:
        required = {
            RECORDS,
            "traffictwin/env/__init__.py",
            "traffictwin/ui/pages/benchmarks.py",
            "traffictwin/integration/external/__init__.py",
        }
        if missing := required.difference(wheel.namelist()):
            raise ValueError(f"Missing wheel contents: {sorted(missing)}")
        for member in wheel.infolist():
            check_member(member.filename, wheel.read(member))


if __name__ == "__main__":
    check_tree(ROOT)
    for wheel_path in sys.argv[1:]:
        check_wheel(Path(wheel_path))
    print(f"Verified product tree, E3 hold and {len(sys.argv) - 1} wheel(s).")
