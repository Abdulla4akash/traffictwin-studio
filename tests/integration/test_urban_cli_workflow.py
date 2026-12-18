"""Real CLI round trip and independent recomputation on a fabricated two-site corridor."""

from __future__ import annotations

import io
import json
import runpy
import zipfile
from pathlib import Path

from typer.testing import CliRunner

from traffictwin.urban import api


def test_corridor_from_input_templates_to_offline_reanalysis(tmp_path: Path) -> None:
    from traffictwin.cli import app

    def execute(*args: str, ok: bool = True) -> str:
        result = CliRunner().invoke(app, list(args))
        assert (result.exit_code == 0) == ok, (args, result.output, result.exception)
        return result.output

    folder = tmp_path / "inputs"
    execute("study", "example", "--output", str(folder))
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == api.example_files()
    imported = tmp_path / "private"
    execute(
        "mobility",
        "import",
        "--input",
        str(folder / "mobility.csv"),
        "--manifest",
        str(folder / "manifest.json"),
        "--output",
        str(imported),
    )
    trace = str(imported / "trace.json")
    qa = api.read_json((imported / "qa.json").read_bytes())
    assert qa["input_samples"] == 10 and qa["output_samples"] == 42
    fit = tmp_path / "fit.json"
    execute(
        "mobility",
        "check",
        "--trace",
        trace,
        "--observations",
        str(folder / "observations.csv"),
        "--duration",
        "20",
        "--gate-width-m",
        "10",
        "--output",
        str(fit),
    )
    check = api.read_json(fit.read_bytes())
    assert check["evidence"] == "DESCRIPTIVE_FIT"
    assert check["split"]["fit"]["mean_count_error_veh"] == 0
    assert check["split"]["check"]["mean_count_error_veh"] == 0.5
    lock = tmp_path / "lock.json"
    execute(
        "study",
        "freeze",
        "--settings",
        str(folder / "settings.json"),
        "--trace",
        trace,
        "--sites",
        str(folder / "sites.csv"),
        "--classes",
        str(folder / "classes.csv"),
        "--output",
        str(lock),
    )
    report = tmp_path / "report.json"
    execute("study", "run", "--protocol", str(lock), "--trace", trace, "--output", str(report))
    result = api.read_json(report.read_bytes())
    assert result["protocol"] == api.read_json(lock.read_bytes())
    assert result["evidence"] == "SIMULATED_EXPLORATORY"
    assert result["mobility_source_class"] == "synthetic"
    assert len(result["runs"]) == 8
    assert all(row["n_units"] == 1 and row["lower"] is None for row in result["effects"])
    assert {row["task_class"] for row in result["class_counts"]} == {"image", "location"}
    example = Path(__file__).resolve().parents[2] / "examples" / "reanalyse_urban_study.py"
    reanalyse = runpy.run_path(str(example))["reanalyse"]
    for portable in (False, True):
        package = tmp_path / ("release.zip" if portable else "analysis.zip")
        options = (
            ["--publication-date", "2026-01-20", "--license", "CC-BY-4.0", "--parquet"]
            if portable
            else []
        )
        execute("study", "export", "--report", str(report), "--output", str(package), *options)
        content = package.read_bytes()
        assert result["report_sha256"] in execute("study", "verify", str(package))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            assert ("ro-crate-metadata.json" in archive.namelist()) == portable
            assert ("cells.parquet" in archive.namelist()) == portable
            assert json.loads(archive.read("qa.json")) == [qa]
            assert "trace.json" not in archive.namelist()
            assert b"example-0" not in content
            if portable:
                graph = json.loads(archive.read("ro-crate-metadata.json"))["@graph"]
                root = next(entry for entry in graph if entry["@id"] == "./")
                assert root["datePublished"] == "2026-01-20" and root["license"] == "CC-BY-4.0"
        independent = reanalyse(content)
        assert independent["effects"] == len(result["effects"])
        assert independent["trace_means"] == len(result["trace_means"])
        assert independent["unavailable"] > 0  # outside has no offers
        package.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
        assert "Error" in execute("study", "verify", str(package), ok=False)
