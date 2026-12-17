"""Report the declared licences of the installed Python distributions.

Run with the interpreter of the environment under test, for example::

    .venv/bin/python scripts/dependency_licenses.py --output dependency-licenses.json

The report lists every distribution that the running interpreter can import
metadata for. Each entry records the normalised name, the installed version and
the licence evidence the distribution itself declares: ``License-Expression``,
a short ``License`` field and ``License ::`` classifiers. A distribution that
declares none of these is reported as ``unknown``; no licence is inferred or
looked up. When ``uv.lock`` is available each entry is matched against it.

The report reads local metadata only. It makes no network requests, records no
file-system locations and no timestamps, and is not legal clearance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from importlib import metadata
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SCHEMA = "traffictwin.dependency_licenses/v1"
NOTICE = (
    "Declared licence metadata of installed distributions only. This is an "
    "inventory, not legal clearance or a licence audit. Missing declarations are "
    "reported as unknown and are not inferred."
)
EVIDENCE_KINDS = ("license_expression", "license_field", "classifier", "unknown")
LOCK_STATUSES = ("matched", "version_mismatch", "not_in_lock")
# A longer or multi-line License field is the full licence text, not a short name.
MAX_LICENSE_FIELD = 200
_PLACEHOLDERS = {"", "unknown", "none", "n/a", "na"}
_NON_SPECIFIC_CLASSIFIERS = {"License :: OSI Approved"}
DEFAULT_LOCK = Path(__file__).resolve().parents[1] / "uv.lock"


def normalize_name(name: str) -> str:
    """Return the PEP 503 normalised project name."""

    return re.sub(r"[-_.]+", "-", name).strip().lower()


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return None if text.lower() in _PLACEHOLDERS else text


def _relative_file(value: str) -> str:
    """Keep licence file names without leaking an absolute location."""

    for flavour in (PurePosixPath, PureWindowsPath):
        path = flavour(value)
        if path.is_absolute():
            return path.name
    return value


def license_evidence(meta: metadata.PackageMetadata) -> dict[str, Any]:
    """Extract the licence declarations from one distribution's core metadata."""

    expression = _clean(meta.get("License-Expression"))
    field = _clean(meta.get("License"))
    field_omitted = None
    if field is not None and ("\n" in field or len(field) > MAX_LICENSE_FIELD):
        field, field_omitted = None, "full_text"
    classifiers = sorted(
        {c.strip() for c in meta.get_all("Classifier") or [] if c.strip().startswith("License ::")}
    )
    files = sorted({_relative_file(f.strip()) for f in meta.get_all("License-File") or [] if f})
    if expression:
        evidence = "license_expression"
    elif field:
        evidence = "license_field"
    elif any(c not in _NON_SPECIFIC_CLASSIFIERS for c in classifiers):
        evidence = "classifier"
    else:
        evidence = "unknown"
    return {
        "license_expression": expression,
        "license_field": field,
        "license_field_omitted": field_omitted,
        "license_classifiers": classifiers,
        "license_files": files,
        "evidence": evidence,
    }


def read_lock(path: Path) -> dict[str, list[str]]:
    """Return locked versions by normalised name from a uv lock file."""

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    packages = data.get("package")
    if not isinstance(packages, list):
        raise ValueError(f"{path.name} has no [[package]] entries")
    locked: dict[str, set[str]] = {}
    for package in packages:
        name = package.get("name") if isinstance(package, dict) else None
        if not isinstance(name, str) or not name:
            raise ValueError(f"{path.name} has a package without a name")
        version = package.get("version")
        versions = locked.setdefault(normalize_name(name), set())
        if isinstance(version, str) and version:
            versions.add(version)
    return {name: sorted(versions) for name, versions in sorted(locked.items())}


def build_report(
    distributions: Iterable[metadata.Distribution],
    lock: Mapping[str, Sequence[str]] | None = None,
    lock_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the deterministic licence inventory.

    Distributions are taken in import-path order. When a name appears twice the
    first entry is the one that is imported; it is reported and the duplicate is
    listed under ``duplicate_metadata`` instead of being dropped silently.
    """

    chosen: dict[str, tuple[str, str, metadata.PackageMetadata]] = {}
    seen_versions: dict[str, list[str]] = {}
    unreadable = 0
    for dist in distributions:
        meta = dist.metadata
        raw_name = meta.get("Name") if meta is not None else None
        version = meta.get("Version") if meta is not None else None
        if not raw_name or not version:
            unreadable += 1
            continue
        name = normalize_name(raw_name)
        seen_versions.setdefault(name, []).append(version)
        if name not in chosen:
            chosen[name] = (raw_name, version, meta)

    packages: list[dict[str, Any]] = []
    for name in sorted(chosen):
        raw_name, version, meta = chosen[name]
        entry: dict[str, Any] = {"name": name, "metadata_name": raw_name, "version": version}
        entry.update(license_evidence(meta))
        if lock is not None:
            locked = list(lock.get(name, []))
            if not locked:
                status = "not_in_lock"
            elif version in locked:
                status = "matched"
            else:
                status = "version_mismatch"
            entry["lock_status"] = status
            entry["locked_versions"] = locked
        packages.append(entry)

    unknown = [p["name"] for p in packages if p["evidence"] == "unknown"]
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "notice": NOTICE,
        "scope": "distributions visible to the running interpreter",
        "environment": {
            "implementation": platform.python_implementation().lower(),
            "python": platform.python_version(),
        },
        "package_count": len(packages),
        "unknown_count": len(unknown),
        "unknown_packages": unknown,
        "evidence_counts": {
            kind: sum(p["evidence"] == kind for p in packages) for kind in EVIDENCE_KINDS
        },
        "unreadable_distributions": unreadable,
        "duplicate_metadata": [
            {"name": name, "versions": versions}
            for name, versions in sorted(seen_versions.items())
            if len(versions) > 1
        ],
        "lock": dict(lock_info) if lock_info else {"status": "not_used"},
        "packages": packages,
    }
    if lock is not None:
        report["lock_match_counts"] = {
            status: sum(p["lock_status"] == status for p in packages) for status in LOCK_STATUSES
        }
        report["locked_not_installed"] = sorted(set(lock) - set(chosen))
    return report


def render(report: Mapping[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def summary(report: Mapping[str, Any]) -> str:
    counts = report["evidence_counts"]
    line = (
        f"dependency licences: {report['package_count']} packages, "
        f"{report['unknown_count']} unknown "
        f"(expression {counts['license_expression']}, field {counts['license_field']}, "
        f"classifier {counts['classifier']})"
    )
    if "lock_match_counts" in report:
        lock = report["lock_match_counts"]
        line += (
            f"; {report['lock']['file']}: {lock['matched']} matched, "
            f"{lock['version_mismatch']} version mismatch, {lock['not_in_lock']} not in lock"
        )
    else:
        line += "; no lock file used"
    if report["unknown_packages"]:
        line += "\nunknown: " + ", ".join(report["unknown_packages"])
    return line


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", type=Path, required=True, help="Write the JSON report here")
    lock = parser.add_mutually_exclusive_group()
    lock.add_argument(
        "--lock",
        type=Path,
        help="uv lock file to match against (default: the repository uv.lock if present)",
    )
    lock.add_argument("--no-lock", action="store_true", help="Do not match against a lock file")
    parser.add_argument(
        "--max-unknown",
        type=int,
        default=None,
        metavar="N",
        help="Exit with status 1 after writing the report if more than N packages are unknown",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    distributions: Iterable[metadata.Distribution] | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if args.max_unknown is not None and args.max_unknown < 0:
        print("--max-unknown must be zero or more", file=sys.stderr)
        return 2

    lock: dict[str, list[str]] | None = None
    lock_info: dict[str, Any] | None = None
    lock_path: Path | None = None
    if args.lock is not None:
        lock_path = args.lock
        if not lock_path.is_file():
            print(f"lock file not found: {lock_path.name}", file=sys.stderr)
            return 2
    elif not args.no_lock:
        lock_path = DEFAULT_LOCK if DEFAULT_LOCK.is_file() else None
        if lock_path is None:
            lock_info = {"status": "unavailable"}
    if lock_path is not None:
        content = lock_path.read_bytes()
        try:
            lock = read_lock(lock_path)
        except (ValueError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            print(f"cannot read {lock_path.name}: {exc}", file=sys.stderr)
            return 2
        lock_info = {
            "status": "used",
            "file": lock_path.name,
            "sha256": hashlib.sha256(content).hexdigest(),
            "package_count": len(lock),
        }

    found = metadata.distributions() if distributions is None else distributions
    report = build_report(found, lock, lock_info)
    write_atomic(args.output, render(report))
    print(summary(report))
    if args.max_unknown is not None and report["unknown_count"] > args.max_unknown:
        print(
            f"{report['unknown_count']} unknown licences exceed --max-unknown {args.max_unknown}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
