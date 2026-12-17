"""The dependency licence report must record declared evidence and never invent it."""

from __future__ import annotations

import json
import tomllib
from importlib import metadata
from pathlib import Path

import pytest
from scripts.dependency_licenses import (
    SCHEMA,
    build_report,
    license_evidence,
    main,
    normalize_name,
    read_lock,
)

LOCK = """version = 1
requires-python = ">=3.11"

[[package]]
name = "alpha-pkg"
version = "1.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "beta"
version = "2.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "beta"
version = "2.1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "optional-extra"
version = "3.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "project"
version = "0.1.0"
source = { editable = "." }
"""


def make_dist(root: Path, name: str, version: str, *headers: str) -> None:
    info = root / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    lines = ["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}", *headers]
    (info / "METADATA").write_text("\n".join(lines) + "\n\n", encoding="utf-8")


def dists(root: Path) -> list[metadata.Distribution]:
    return sorted(
        metadata.distributions(path=[str(root)]),
        key=lambda d: d.metadata["Name"] or "",
    )


@pytest.fixture
def site(tmp_path: Path) -> Path:
    root = tmp_path / "site"
    make_dist(root, "Alpha_Pkg", "1.0", "License-Expression: MIT OR Apache-2.0")
    make_dist(root, "beta", "2.0", "License: BSD-3-Clause", "License-File: /abs/dir/LICENSE")
    make_dist(
        root,
        "gamma",
        "0.5",
        "License: UNKNOWN",
        "Classifier: License :: OSI Approved :: MIT License",
        "Classifier: Programming Language :: Python",
    )
    make_dist(root, "delta", "4.0", "Classifier: License :: OSI Approved")
    make_dist(root, "epsilon", "1.1", "License: Copyright (c) Someone\n        |\n        |Text")
    return root


def by_name(report: dict[str, object]) -> dict[str, dict[str, object]]:
    packages = report["packages"]
    assert isinstance(packages, list)
    return {p["name"]: p for p in packages}


def test_normalize_name_follows_pep_503() -> None:
    assert normalize_name("Foo.Bar__baz-Qux") == "foo-bar-baz-qux"


def test_declared_evidence_is_recorded_and_missing_is_unknown(site: Path) -> None:
    report = build_report(dists(site))
    packages = by_name(report)
    assert list(packages) == sorted(packages)
    alpha = packages["alpha-pkg"]
    assert alpha["metadata_name"] == "Alpha_Pkg"
    assert alpha["version"] == "1.0"
    assert alpha["license_expression"] == "MIT OR Apache-2.0"
    assert alpha["evidence"] == "license_expression"
    assert packages["beta"]["license_field"] == "BSD-3-Clause"
    assert packages["beta"]["evidence"] == "license_field"
    assert packages["beta"]["license_files"] == ["LICENSE"]
    gamma = packages["gamma"]
    assert gamma["license_field"] is None
    assert gamma["license_classifiers"] == ["License :: OSI Approved :: MIT License"]
    assert gamma["evidence"] == "classifier"
    # A bare "OSI Approved" classifier names no licence; it stays visible but unknown.
    assert packages["delta"]["license_classifiers"] == ["License :: OSI Approved"]
    assert packages["delta"]["evidence"] == "unknown"
    # Full licence text is not copied into the report and is not treated as a name.
    assert packages["epsilon"]["license_field"] is None
    assert packages["epsilon"]["license_field_omitted"] == "full_text"
    assert packages["epsilon"]["evidence"] == "unknown"
    assert report["schema"] == SCHEMA
    assert report["package_count"] == 5
    assert report["unknown_count"] == 2
    assert report["unknown_packages"] == ["delta", "epsilon"]
    assert report["evidence_counts"] == {
        "license_expression": 1,
        "license_field": 1,
        "classifier": 1,
        "unknown": 2,
    }
    assert "not legal clearance" in str(report["notice"])
    assert report["lock"] == {"status": "not_used"}
    assert "lock_match_counts" not in report


def test_lock_matching_counts_mismatch_absence_and_uninstalled(site: Path, tmp_path: Path) -> None:
    lock_file = tmp_path / "uv.lock"
    lock_file.write_text(LOCK, encoding="utf-8")
    lock = read_lock(lock_file)
    assert lock["beta"] == ["2.0", "2.1"]
    make_dist(tmp_path / "other", "optional-extra", "9.9")
    report = build_report(dists(site), lock, {"status": "used", "file": "uv.lock"})
    packages = by_name(report)
    assert packages["alpha-pkg"]["lock_status"] == "matched"
    assert packages["beta"]["lock_status"] == "matched"
    assert packages["gamma"]["lock_status"] == "not_in_lock"
    assert packages["gamma"]["locked_versions"] == []
    assert report["lock_match_counts"] == {
        "matched": 2,
        "version_mismatch": 0,
        "not_in_lock": 3,
    }
    # Optional dependencies that are locked but not installed are listed, not assumed.
    assert report["locked_not_installed"] == ["optional-extra", "project"]
    mismatched = build_report(dists(tmp_path / "other"), lock)
    assert by_name(mismatched)["optional-extra"]["lock_status"] == "version_mismatch"


def test_duplicates_and_unreadable_metadata_are_reported(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    make_dist(first, "same", "1.0", "License-Expression: MIT")
    make_dist(second, "Same", "2.0")
    broken = second / "broken-1.0.dist-info"
    broken.mkdir()
    (broken / "METADATA").write_text("Metadata-Version: 2.1\n\n", encoding="utf-8")
    found = list(metadata.distributions(path=[str(first), str(second)]))
    report = build_report(found)
    # The first entry on the import path wins, as it does for imports.
    assert by_name(report)["same"]["version"] == "1.0"
    assert report["package_count"] == 1
    assert report["duplicate_metadata"] == [{"name": "same", "versions": ["1.0", "2.0"]}]
    assert report["unreadable_distributions"] == 1


def test_license_evidence_prefers_expression_without_dropping_other_fields(site: Path) -> None:
    root = site.parent / "mixed"
    make_dist(
        root,
        "mixed",
        "1",
        "License-Expression: Apache-2.0",
        "License: Apache 2.0",
        "Classifier: License :: OSI Approved :: Apache Software License",
    )
    (dist,) = metadata.distributions(path=[str(root)])
    evidence = license_evidence(dist.metadata)
    assert evidence["evidence"] == "license_expression"
    assert evidence["license_field"] == "Apache 2.0"
    assert evidence["license_classifiers"] == ["License :: OSI Approved :: Apache Software License"]


def test_cli_writes_reproducible_report_without_paths(
    site: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lock_file = tmp_path / "uv.lock"
    lock_file.write_text(LOCK, encoding="utf-8")
    first, second = tmp_path / "out" / "a.json", tmp_path / "out" / "b.json"
    assert main(["--output", str(first), "--lock", str(lock_file)], dists(site)) == 0
    assert main(["--output", str(second), "--lock", str(lock_file)], dists(site)) == 0
    text = first.read_text(encoding="utf-8")
    assert text == second.read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    assert "/abs/dir" not in text
    report = json.loads(text)
    assert report["lock"]["file"] == "uv.lock"
    assert len(report["lock"]["sha256"]) == 64
    assert report["lock"]["package_count"] == 4
    out = capsys.readouterr().out
    assert "5 packages, 2 unknown" in out
    assert "unknown: delta, epsilon" in out
    assert sorted(p.name for p in first.parent.iterdir()) == ["a.json", "b.json"]


def test_cli_max_unknown_fails_after_writing(site: Path, tmp_path: Path) -> None:
    output = tmp_path / "report.json"
    assert main(["--output", str(output), "--no-lock", "--max-unknown", "1"], dists(site)) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["unknown_count"] == 2
    assert main(["--output", str(output), "--no-lock", "--max-unknown", "2"], dists(site)) == 0
    assert main(["--output", str(output), "--no-lock", "--max-unknown", "-1"], dists(site)) == 2


def test_cli_rejects_missing_or_invalid_lock(site: Path, tmp_path: Path) -> None:
    output = tmp_path / "report.json"
    missing = tmp_path / "absent.lock"
    assert main(["--output", str(output), "--lock", str(missing)], dists(site)) == 2
    invalid = tmp_path / "bad.lock"
    invalid.write_text("version = 1\n", encoding="utf-8")
    assert main(["--output", str(output), "--lock", str(invalid)], dists(site)) == 2
    assert not output.exists()


def test_real_environment_report_matches_repository_lock(tmp_path: Path) -> None:
    """The tested environment is reported in full and every entry carries evidence fields."""

    output = tmp_path / "env.json"
    assert main(["--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    names = [p["name"] for p in report["packages"]]
    assert report["package_count"] == len(names) == len(set(names)) > 0
    # The locked development environment includes the core and Studio.
    assert {"traffictwin", "defusedxml", "pydantic", "pyarrow", "typer", "pyyaml"} <= set(names)
    assert report["lock"]["status"] == "used"
    assert report["unknown_count"] == sum(p["evidence"] == "unknown" for p in report["packages"])
    assert sum(report["evidence_counts"].values()) == report["package_count"]
    # Compare installed metadata with the full distribution, including bundled assets.
    with (Path(__file__).resolve().parents[2] / "pyproject.toml").open("rb") as stream:
        declared = tomllib.load(stream)["project"]["license"]
    assert by_name(report)["traffictwin"]["license_expression"] == declared
    assert str(Path.home()) not in output.read_text(encoding="utf-8")
