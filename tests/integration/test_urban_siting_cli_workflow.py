"""The registered ``traffictwin`` CLI runs a three-plan siting study end to end.

Exercise both comparison designs with the synthetic inputs. ``siting example`` ->
``mobility window`` -> ``siting freeze --windows-dir`` -> ``siting run`` ->
``siting export`` -> ``siting verify`` -> the standalone reanalysis script. The
window audit then refuses swapped trace files and contexts that no longer match.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from traffictwin.cli import app

pytest.importorskip("pyproj")  # The example manifest EPSG is checked with pyproj.

REANALYSE = Path(__file__).resolve().parents[2] / "examples" / "reanalyse_siting.py"
RAW = ("shuttle-", "vehicle_id,t_utc", "5900032")  # Raw recording markers: ids, header, a y.
PLANS = ("baseline", "upgrade", "extension")


def _cli(*args: object) -> Result:
    return CliRunner().invoke(app, [str(arg) for arg in args])


def _ok(*args: object) -> str:
    result = _cli(*args)
    assert result.exit_code == 0, result.output
    assert not any(marker in result.output for marker in RAW)
    return result.stdout


def _freeze(root: Path, windows: Path, output: Path, *extra: object) -> Result:
    ex = root / "ex"
    sites = [arg for name in PLANS for arg in ("--sites", f"{name}={ex / name}.csv")]
    return _cli(
        *("siting", "freeze", "--settings", ex / "settings.json", "--windows-dir", windows),
        *(*sites, "--classes", ex / "classes.csv", "--groups", ex / "zone_groups.csv"),
        *("--output", output, *extra),
    )


@pytest.fixture(scope="module")
def study(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    root = tmp_path_factory.mktemp("siting-cli")
    ex, win = root / "ex", root / "win"
    out = {"example": _ok("siting", "example", "--output", ex)}
    out["window"] = _ok(
        *("mobility", "window", "--input", ex / "mobility.csv"),
        *("--manifest", ex / "manifest.json", "--windows", ex / "windows.csv"),
        *("--time-zone", "Europe/London", "--output", win),
    )
    frozen = _freeze(root, win, root / "frozen")
    assert frozen.exit_code == 0, frozen.output
    assert not any(marker in frozen.output for marker in RAW)
    out["freeze"] = frozen.stdout
    protocol = root / "frozen" / "protocol.json"
    out["run"] = _ok(
        "siting", "run", "--protocol", protocol, "--windows-dir", win, "--output", root / "r.json"
    )
    out["export"] = _ok("siting", "export", "--report", root / "r.json", "--output", root / "s.zip")
    out["verify"] = _ok("siting", "verify", root / "s.zip")
    return root, out


def test_window_freeze_run_export_verify_and_reanalyse(study: tuple[Path, dict[str, str]]) -> None:
    root, out = study
    audit = json.loads((root / "win" / "window-audit.json").read_bytes())
    counts = audit["counts"]
    assert counts["windows"] == 10 == len(audit["windows"])
    assert counts["input_rows"] == counts["window_rows"] + counts["outside_rows"] == 900
    for key in ("input_rows", "outside_rows", "window_rows", "edge_truncated_spans"):
        assert f"{key}: {counts[key]}\n" in out["window"]
    traces = sorted(path.name for path in (root / "win").glob("trace-*.json"))
    assert traces == [f"trace-{index:02d}.json" for index in range(1, 11)]

    assert "plans: 3\n" in out["freeze"] and "support cells below min_spans:" in out["freeze"]
    protocol = json.loads((root / "frozen" / "protocol.json").read_bytes())
    sha = protocol["protocol_sha256"]
    assert [plan["plan"] for plan in protocol["plans"]] == list(PLANS)
    assert protocol["reference"] == "baseline" and protocol["evidence"] in out["verify"]
    for step in ("freeze", "run", "verify"):
        assert f"protocol_sha256: {sha}\n" in out[step]
    assert "plans: 3\n" in out["verify"]
    report = json.loads((root / "r.json").read_bytes())
    assert f"report_sha256: {report['report_sha256']}\n" in out["export"]

    with zipfile.ZipFile(root / "s.zip") as package:
        names = package.namelist()
        text = b"".join(package.read(name) for name in names).decode("utf-8", "replace")
    assert {"protocol.json", "cells.csv", "effects.csv"} <= set(names)
    assert not any(name.startswith(("trace-", "qa-")) for name in names)
    assert not any(marker in text for marker in RAW)

    done = subprocess.run(  # noqa: S603 - fixed argv, repository example script
        [sys.executable, "-I", "-S", str(REANALYSE), str(root / "s.zip")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("PASS: ") and "across 2 candidate plan(s)" in done.stdout


def test_all_pairs_uses_the_same_runs_and_corrects_the_full_family(
    study: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, _ = study
    standard = json.loads((root / "r.json").read_bytes())
    assert "pairwise" not in standard["protocol"]
    target = tmp_path / "all"
    freeze = _freeze(root, root / "win", target, "--pairwise")
    assert freeze.exit_code == 0, freeze.output
    protocol = target / "protocol.json"
    lock = json.loads(protocol.read_bytes())
    assert lock["pairwise"] is True and lock["run_count"] == 60
    assert lock["protocol_sha256"] != standard["protocol"]["protocol_sha256"]
    families = {f["scope"]: f for f in lock["resolution"]["families"]}
    assert {k: v["tests"] for k, v in families.items()} == {"overall": 6, "zone": 24, "group": 18}
    assert families["overall"]["min_holm_p"] == 0.375
    report = tmp_path / "all.json"
    _ok("siting", "run", "--protocol", protocol, "--windows-dir", root / "win", "--output", report)
    paired = json.loads(report.read_bytes())
    for name in ("studies", "service", "site_load"):
        assert paired[name] == standard[name]
    assert len(paired["effects"]) == 144
    assert len(paired["trace_means"]) == 480
    for table in ("trace_means", "effects"):
        grouped: dict[tuple[object, ...], dict[tuple[str, str], float | None]] = {}
        for row in paired[table]:
            key = tuple(
                row.get(k)
                for k in (
                    "scope",
                    "zone_id",
                    "group_set",
                    "group",
                    "stratum",
                    "trace",
                    "policy",
                    "age_ms",
                    "variant",
                    "outage",
                )
            )
            grouped.setdefault(key, {})[row["plan"], row["reference"]] = row["mean"]
        for comparisons in grouped.values():
            direct = comparisons["extension", "upgrade"]
            first = comparisons["upgrade", "baseline"]
            second = comparisons["extension", "baseline"]
            if first is None or second is None:
                assert direct is None
            else:
                assert direct == pytest.approx(second - first, abs=1e-12)

    archive = tmp_path / "pairs.zip"
    _ok("siting", "export", "--report", report, "--output", archive)
    assert paired["report_sha256"] in _ok("siting", "verify", archive)
    done = subprocess.run(  # noqa: S603 - isolated repository script, fixed arguments
        [sys.executable, "-I", "-S", str(REANALYSE), str(archive)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "144 effect rows" in done.stdout and "480 trace means" in done.stdout

    # Swapping the declaration after freeze invalidates the entire comparison design.
    lock.pop("pairwise")
    alternate = tmp_path / "alternate.json"
    alternate.write_text(json.dumps(lock))
    output = tmp_path / "retry.json"
    assert (
        _cli(
            "siting",
            "run",
            "--protocol",
            alternate,
            "--windows-dir",
            root / "win",
            "--output",
            output,
        ).exit_code
        == 1
    )
    assert not output.exists()


def test_disclosure_inventory_needs_a_verified_package(
    study: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, _ = study
    out = tmp_path / "screen.json"
    package = root / "s.zip"
    _ok("siting", "audit", package, "--min-offers", "7", "--output", out)
    result = json.loads(out.read_bytes())
    assert result["report_sha256"] == json.loads((root / "r.json").read_bytes())["report_sha256"]
    assert result["min_offers"] == 7
    assert len(result["reviews"]) == 3
    assert not any(marker in out.read_text() for marker in RAW)
    broken = tmp_path / "bad.zip"
    broken.write_bytes(package.read_bytes()[:-8])
    target = tmp_path / "partial.json"
    assert _cli("siting", "audit", broken, "--output", target).exit_code == 1
    assert not target.exists()


def _copy(root: Path, name: str) -> Path:
    target = root / name
    shutil.copytree(root / "win", target)
    return target


def _refused(result: Result, message: str, output: Path) -> None:
    assert result.exit_code == 1
    assert message in result.stderr
    assert not any(marker in result.output for marker in RAW)
    assert not output.exists()


def test_swapped_trace_files_are_refused_by_freeze_and_run(
    study: tuple[Path, dict[str, str]],
) -> None:
    root, _ = study
    swapped = _copy(root, "swapped")
    first, second = swapped / "trace-01.json", swapped / "trace-02.json"
    data = first.read_bytes()
    first.write_bytes(second.read_bytes())
    second.write_bytes(data)
    message = "Trace 1 does not match its window audit. Check file order."
    _refused(_freeze(root, swapped, root / "f-swapped"), message, root / "f-swapped")
    protocol = root / "frozen" / "protocol.json"
    result = _cli(
        "siting",
        "run",
        "--protocol",
        protocol,
        "--windows-dir",
        swapped,
        "--output",
        root / "r2.json",
    )
    _refused(result, message, root / "r2.json")


def test_mismatched_contexts_are_refused(study: tuple[Path, dict[str, str]]) -> None:
    root, _ = study
    mixed = _copy(root, "mixed")
    contexts = json.loads((mixed / "contexts.json").read_bytes())
    rows = contexts["contexts"]
    assert rows[0] != rows[1]
    rows[0], rows[1] = rows[1], rows[0]
    (mixed / "contexts.json").write_text(json.dumps(contexts), encoding="utf-8")
    message = "The contexts do not match the window audit. Check file order."
    _refused(_freeze(root, mixed, root / "f-mixed"), message, root / "f-mixed")

    given = _freeze(root, root / "win", root / "f-given", "--contexts", mixed / "contexts.json")
    _refused(given, "differs from contexts.json in --windows-dir", root / "f-given")
