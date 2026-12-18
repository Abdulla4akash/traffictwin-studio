"""Integration checks for ``examples/urban_corridor.py``.

The example generates tiny synthetic AM/PM traces in memory and writes one
study package. ``examples/reanalyse_urban_study.py`` (standard library only)
independently recomputes the published point estimates. Offline software
fixture only: no network, browser or research workload.
"""

from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import json
import math
import sys
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from traffictwin.urban import api

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
CONTRAST = ("least-loaded", 0, "independent", False)  # policy, age_ms, variant, outage


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


corridor = _load("urban_corridor")
reanalysis = _load("reanalyse_urban_study")


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    output = tmp_path_factory.mktemp("corridor") / "demo.zip"
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        assert corridor.main(["--output", str(output)]) == 0
    return output, stdout.getvalue()


def _member(raw: bytes, name: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return archive.read(name)


def _overall(raw: bytes) -> dict[str, dict[str, str]]:
    rows = io.StringIO(_member(raw, "effects.csv").decode())
    return {r["stratum"]: r for r in csv.DictReader(rows) if r["scope"] == "overall"}


def test_package_verifies_and_keeps_synthetic_simulated_labels(written: tuple[Path, str]) -> None:
    raw = written[0].read_bytes()
    result = api.verify_package(raw)
    assert result["valid"] is True
    assert result["mobility_source_class"] == "synthetic"
    assert result["evidence"] == "SIMULATED_EXPLORATORY"
    assert corridor.build_package()[0] == raw  # Deterministic, in memory.


def test_eight_windows_count_as_four_blocks_with_intervals(written: tuple[Path, str]) -> None:
    raw = written[0].read_bytes()
    protocol = json.loads(_member(raw, "protocol.json"))
    method = json.loads(_member(raw, "methods.json"))
    assert len(protocol["traces"]) == 8 and protocol["run_count"] == 16
    assert (method["n_blocks"], method["n_traces"], method["complete_blocks"]) == (4, 8, True)
    rows = _overall(raw)
    assert set(rows) == {"", "weekday/AM", "weekday/PM"}
    for row in rows.values():
        assert row["n_units"] == "4" and row["status"] == "available"
        assert float(row["lower"]) <= float(row["mean"]) <= float(row["upper"])
    # Distinct clocks and genuinely distinct trajectories in every window.
    for key in ("start_utc", "content_sha256", "execution_sha256"):
        assert len({t[key] for t in protocol["traces"]}) == 8
    settings = protocol["design"]["settings"]
    assert (settings["seeds_per_trace"], settings["ages_ms"], settings["duration_s"]) == (
        1,
        [0],
        20,
    )


def test_independent_reanalysis_recomputes_the_weighted_estimate(
    written: tuple[Path, str],
) -> None:
    raw = written[0].read_bytes()
    assert reanalysis.reanalyse(raw)["effects"] == 12
    members = reanalysis.read_members(raw)
    traces, weights, baseline = reanalysis.read_design(members["protocol.json"])
    assert weights == {"weekday/AM": 0.6, "weekday/PM": 0.4} and baseline == "ingress"
    assert len({block for _, block in traces}) == 4
    runs = reanalysis.read_runs(members["runs.csv"], len(traces))
    zones = reanalysis.read_zones(members["cells.csv"], runs, len(traces))
    _, effects = reanalysis.recompute(traces, weights, baseline, runs, zones)
    weighted, n_units = effects[("overall", "", "", *CONTRAST)]
    am, _ = effects[("overall", "", "weekday/AM", *CONTRAST)]
    pm, _ = effects[("overall", "", "weekday/PM", *CONTRAST)]
    assert weighted is not None and am is not None and pm is not None and n_units == 4
    assert math.isclose(weighted, 0.6 * am + 0.4 * pm, abs_tol=1e-12)
    assert math.isclose(float(_overall(raw)[""]["mean"]), weighted, abs_tol=1e-9)
    # Spatial variation: the two grid zones differ; the empty outside zone is missing, not zero.
    zone = {z: effects[("zone", z, "", *CONTRAST)][0] for z in zones}
    assert zone["outside"] is None
    assert zone["r00c00"] != zone["r00c01"]


def test_summary_prints_the_overall_paired_estimate(written: tuple[Path, str]) -> None:
    raw = written[0].read_bytes()
    text = written[1]
    mean = float(_overall(raw)[""]["mean"])
    assert f"Overall weighted estimate {mean:+.4f}, n_units 4 blocks, 95% interval" in text
    assert "zone outside: no estimate (zero_denominator)" in text
    assert "not a physical or transport result" in text


def test_existing_output_is_never_overwritten(
    written: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = written[0]
    before = output.read_bytes()
    assert corridor.main(["--output", str(output)]) == 1
    # Even if the fast pre-check is bypassed, exclusive creation still refuses.
    monkeypatch.setattr(corridor.os.path, "lexists", lambda _: False)
    assert corridor.main(["--output", str(output)]) == 1
    assert output.read_bytes() == before
    assert capsys.readouterr().err.count("already exists, not overwritten") == 2


def test_one_block_template_cannot_give_an_interval() -> None:
    files = api.example_files()
    trace, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    protocol = api.freeze_urban(
        files["settings.json"], [trace], files["sites.csv"], classes=files["classes.csv"]
    )
    report: dict[str, Any] = api.run_urban(json.dumps(protocol).encode(), [trace])
    overall = [r for r in report["effects"] if r["scope"] == "overall" and not r["stratum"]]
    assert overall and all(r["n_units"] == 1 for r in overall)
    assert all(r["status"] == "too_few_blocks" and r["lower"] is None for r in overall)
