"""Isolated tests for ``traffictwin.urban.cli`` with the urban services stubbed."""

from __future__ import annotations

import json
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

import pydantic
import pytest
import typer
from typer.testing import CliRunner, Result

from traffictwin.urban import api
from traffictwin.urban import cli as urban_cli

Imported = tuple[bytes, dict[str, Any]]
Check = dict[str, Any]

ROW_MARKER = "VEHICLE-ROW-MARKER-42"
TRACE_A = b'{"trace": "a"}\n'
TRACE_B = b'{"trace": "b"}\n'


def _app() -> typer.Typer:
    app = typer.Typer()
    urban_cli.register(app)
    return app


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(_app(), list(args))


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _no_scratch(folder: Path) -> None:
    """Nothing hidden (temporary or staging) is left behind."""
    assert not [entry.name for entry in folder.iterdir() if entry.name.startswith(".")]


def _fail(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("the service must not be called")


@pytest.fixture
def raw_csv(tmp_path: Path) -> Path:
    return _write(tmp_path / "raw.csv", f"vehicle,x,y\n{ROW_MARKER},1,2\n".encode())


@pytest.fixture
def manifest(tmp_path: Path) -> Path:
    return _write(tmp_path / "manifest.json", b'{"step_s": 1}')


def test_register_adds_two_groups_with_their_commands() -> None:
    mobility = _invoke("mobility", "--help")
    study = _invoke("study", "--help")
    assert mobility.exit_code == 0 and study.exit_code == 0
    for name in ("import", "check"):
        assert name in mobility.output
    for name in ("freeze", "run", "export", "verify"):
        assert name in study.output


def test_import_writes_private_trace_and_qa(
    tmp_path: Path, raw_csv: Path, manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def fake(raw: bytes, manifest_raw: bytes, *, parquet: bool = False) -> Imported:
        seen.update(raw=raw, manifest=manifest_raw, parquet=parquet)
        return TRACE_A, {"rows": 1, "evidence": "OBSERVED_LOCAL"}

    monkeypatch.setattr(api, "import_local", fake)
    out = tmp_path / "imported"
    result = _invoke(
        "mobility", "import", "--input", str(raw_csv), "--manifest", str(manifest),
        "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert seen == {"raw": raw_csv.read_bytes(), "manifest": b'{"step_s": 1}', "parquet": False}
    assert sorted(entry.name for entry in out.iterdir()) == ["qa.json", "trace.json"]
    assert (out / "trace.json").read_bytes() == TRACE_A
    assert json.loads((out / "qa.json").read_text()) == {"rows": 1, "evidence": "OBSERVED_LOCAL"}
    assert _mode(out) == 0o700
    assert _mode(out / "trace.json") == _mode(out / "qa.json") == 0o600
    assert urban_cli.PRIVACY_WARNING in result.output
    assert "evidence: OBSERVED_LOCAL" in result.output
    assert ROW_MARKER not in result.output
    _no_scratch(tmp_path)


def test_import_reads_parquet_by_suffix(
    tmp_path: Path, manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flags: list[bool] = []

    def fake(raw: bytes, manifest_raw: bytes, *, parquet: bool = False) -> Imported:
        flags.append(parquet)
        return TRACE_A, {}

    monkeypatch.setattr(api, "import_local", fake)
    source = _write(tmp_path / "raw.PARQUET", b"PAR1")
    result = _invoke(
        "mobility", "import", "--input", str(source), "--manifest", str(manifest),
        "--output", str(tmp_path / "out"),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert flags == [True]


def test_import_rejects_other_suffixes_and_existing_output(
    tmp_path: Path, raw_csv: Path, manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "import_local", _fail)
    text = _write(tmp_path / "raw.txt", b"x")
    result = _invoke(
        "mobility", "import", "--input", str(text), "--manifest", str(manifest),
        "--output", str(tmp_path / "out"),
    )  # fmt: skip
    assert result.exit_code == 1
    assert ".csv or .parquet" in result.output
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep.txt").write_text("keep")
    result = _invoke(
        "mobility", "import", "--input", str(raw_csv), "--manifest", str(manifest),
        "--output", str(existing),
    )  # fmt: skip
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert [entry.name for entry in existing.iterdir()] == ["keep.txt"]
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("qa", [{"bad": float("nan")}, ["not", "an", "object"]])
def test_failed_import_leaves_nothing_behind(
    tmp_path: Path, raw_csv: Path, manifest: Path, monkeypatch: pytest.MonkeyPatch, qa: object
) -> None:
    monkeypatch.setattr(api, "import_local", lambda *_a, **_k: (TRACE_A, qa))
    out = tmp_path / "out"
    result = _invoke(
        "mobility", "import", "--input", str(raw_csv), "--manifest", str(manifest),
        "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 1
    assert result.output.count("Error:") == 1
    assert "Traceback" not in result.output
    assert not out.exists()
    _no_scratch(tmp_path)


def test_validation_errors_do_not_echo_rejected_values(
    tmp_path: Path, raw_csv: Path, manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Row(pydantic.BaseModel):
        speed: int

    def fake(*_args: object, **_kwargs: object) -> NoReturn:
        Row.model_validate({"speed": ROW_MARKER})
        raise AssertionError("unreachable")

    monkeypatch.setattr(api, "import_local", fake)
    result = _invoke(
        "mobility", "import", "--input", str(raw_csv), "--manifest", str(manifest),
        "--output", str(tmp_path / "out"),
    )  # fmt: skip
    assert result.exit_code == 1
    assert "speed:" in result.output
    assert ROW_MARKER not in result.output
    assert not (tmp_path / "out").exists()


def test_service_errors_are_one_bounded_printable_line(
    tmp_path: Path, raw_csv: Path, manifest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(*_args: object, **_kwargs: object) -> NoReturn:
        raise ValueError("bad\nrow " + "x" * 5000)

    monkeypatch.setattr(api, "import_local", fake)
    result = _invoke(
        "mobility", "import", "--input", str(raw_csv), "--manifest", str(manifest),
        "--output", str(tmp_path / "out"),
    )  # fmt: skip
    assert result.exit_code == 1
    error = [line for line in result.output.splitlines() if line.startswith("Error:")]
    assert len(error) == 1 and "bad row" in error[0]
    assert len(error[0]) <= len("Error: ") + urban_cli.MAX_ERROR_CHARS


def test_check_passes_units_and_writes_private_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def fake(trace: bytes, observations: bytes, *, duration_s: int, gate_width_m: float) -> Check:
        seen.update(trace=trace, obs=observations, duration_s=duration_s, gate=gate_width_m)
        return {"evidence": "DESCRIPTIVE_FIT", "detectors": 2}

    monkeypatch.setattr(api, "check_mobility", fake)
    trace = _write(tmp_path / "trace.json", TRACE_A)
    obs = _write(tmp_path / "obs.csv", b"detector,count\nd1,3\n")
    out = tmp_path / "check.json"
    result = _invoke(
        "mobility", "check", "--trace", str(trace), "--observations", str(obs),
        "--duration", "900", "--gate-width-m", "12.5", "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert seen == {"trace": TRACE_A, "obs": obs.read_bytes(), "duration_s": 900, "gate": 12.5}
    assert json.loads(out.read_text()) == {"evidence": "DESCRIPTIVE_FIT", "detectors": 2}
    assert _mode(out) == 0o600
    assert "evidence: DESCRIPTIVE_FIT" in result.output
    _no_scratch(tmp_path)


@pytest.mark.parametrize(
    ("duration", "width", "message"),
    [
        ("0", "10", "--duration"),
        ("-5", "10", "--duration"),
        ("60", "nan", "--gate-width-m"),
        ("60", "inf", "--gate-width-m"),
        ("60", "0", "--gate-width-m"),
    ],
)
def test_check_rejects_bad_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, duration: str, width: str, message: str
) -> None:
    monkeypatch.setattr(api, "check_mobility", _fail)
    trace = _write(tmp_path / "trace.json", TRACE_A)
    obs = _write(tmp_path / "obs.csv", b"x")
    out = tmp_path / "check.json"
    result = _invoke(
        "mobility", "check", "--trace", str(trace), "--observations", str(obs),
        "--duration", duration, "--gate-width-m", width, "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 1
    assert message in result.output
    assert not out.exists()


def test_check_never_overwrites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "check_mobility", _fail)
    trace = _write(tmp_path / "trace.json", TRACE_A)
    obs = _write(tmp_path / "obs.csv", b"x")
    out = _write(tmp_path / "check.json", b"old")
    result = _invoke(
        "mobility", "check", "--trace", str(trace), "--observations", str(obs),
        "--duration", "60", "--gate-width-m", "5", "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 1
    assert out.read_bytes() == b"old"


def _freeze_args(tmp_path: Path, traces: Sequence[Path], *extra: str) -> list[str]:
    settings = _write(tmp_path / "settings.json", b"{}")
    sites = _write(tmp_path / "sites.csv", b"site,x,y\n")
    args = ["study", "freeze", "--settings", str(settings), "--sites", str(sites)]
    for trace in traces:
        args += ["--trace", str(trace)]
    return [*args, *extra, "--output", str(tmp_path / "protocol.json")]


def test_freeze_keeps_trace_order_and_optional_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def fake(
        settings: bytes,
        traces: Sequence[bytes],
        sites: bytes,
        *,
        classes: bytes | None = None,
        zones: bytes | None = None,
    ) -> dict[str, Any]:
        seen.append((settings, list(traces), sites, classes, zones))
        return {"protocol_sha256": "p" * 64, "evidence": "SIMULATED_EXPLORATORY"}

    monkeypatch.setattr(api, "freeze_urban", fake)
    second = _write(tmp_path / "b.json", TRACE_B)
    first = _write(tmp_path / "a.json", TRACE_A)
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [second, first]))
    assert result.exit_code == 0, result.output
    assert seen == [(b"{}", [TRACE_B, TRACE_A], b"site,x,y\n", None, None)]
    protocol = tmp_path / "protocol.json"
    assert json.loads(protocol.read_text())["protocol_sha256"] == "p" * 64
    assert _mode(protocol) == 0o600
    assert f"protocol_sha256: {'p' * 64}" in result.output
    assert "evidence: SIMULATED_EXPLORATORY" in result.output

    protocol.unlink()
    classes = _write(tmp_path / "classes.csv", b"class\n")
    zones = _write(tmp_path / "zones.geojson", b"{}")
    extra = ("--classes", str(classes), "--zones", str(zones))
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [first], *extra))
    assert result.exit_code == 0, result.output
    assert seen[1][3:] == (b"class\n", b"{}")


def test_traces_are_checked_before_the_service_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "freeze_urban", _fail)
    first = _write(tmp_path / "a.json", TRACE_A)
    copy = _write(tmp_path / "copy.json", TRACE_A)
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [first, copy]))
    assert result.exit_code == 1
    assert "--trace 2 repeats --trace 1" in result.output

    many = [_write(tmp_path / f"t{i}.json", b"%d" % i) for i in range(urban_cli.MAX_TRACES + 1)]
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, many))
    assert result.exit_code == 1
    assert f"at most {urban_cli.MAX_TRACES}" in result.output

    monkeypatch.setattr(urban_cli, "MAX_TRACE_BYTES", len(TRACE_A) + len(TRACE_B) - 1)
    second = _write(tmp_path / "b.json", TRACE_B)
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [first, second]))
    assert result.exit_code == 1
    assert "together" in result.output
    assert not (tmp_path / "protocol.json").exists()


def test_max_traces_matches_the_study_plan() -> None:
    from traffictwin.env.study_plan import MAX_TRACES

    assert urban_cli.MAX_TRACES == MAX_TRACES


def test_inputs_must_be_bounded_regular_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "freeze_urban", _fail)
    trace = _write(tmp_path / "a.json", TRACE_A)
    monkeypatch.setattr(urban_cli, "MAX_SMALL_BYTES", 1)
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [trace]))
    assert result.exit_code == 1
    assert "--settings" in result.output and "larger than 1 bytes" in result.output

    monkeypatch.setattr(urban_cli, "MAX_SMALL_BYTES", 16_000_000)
    folder = tmp_path / "folder.json"
    folder.mkdir()
    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [folder]))
    assert result.exit_code == 1
    assert "not a regular file" in result.output

    result = CliRunner().invoke(_app(), _freeze_args(tmp_path, [tmp_path / "missing.json"]))
    assert result.exit_code == 1
    assert "Traceback" not in result.output


def test_run_writes_report_and_reports_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    report = {
        "report_sha256": "r" * 64,
        "evidence": "SIMULATED_EXPLORATORY",
        "protocol": {"protocol_sha256": "p" * 64},
        "runs": [{"offered": 3}],
    }

    def fake(protocol: bytes, traces: Sequence[bytes]) -> dict[str, Any]:
        seen.append((protocol, list(traces)))
        return report

    monkeypatch.setattr(api, "run_urban", fake)
    protocol = _write(tmp_path / "protocol.json", b'{"p": 1}')
    first = _write(tmp_path / "a.json", TRACE_A)
    second = _write(tmp_path / "b.json", TRACE_B)
    out = tmp_path / "report.json"
    result = _invoke(
        "study", "run", "--protocol", str(protocol), "--trace", str(first),
        "--trace", str(second), "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert seen == [(b'{"p": 1}', [TRACE_A, TRACE_B])]
    assert json.loads(out.read_text()) == report
    assert _mode(out) == 0o600
    for line in (f"report_sha256: {'r' * 64}", f"protocol_sha256: {'p' * 64}"):
        assert line in result.output
    _no_scratch(tmp_path)


def test_run_requires_a_json_output_and_a_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "run_urban", _fail)
    protocol = _write(tmp_path / "protocol.json", b"{}")
    trace = _write(tmp_path / "a.json", TRACE_A)
    result = _invoke(
        "study", "run", "--protocol", str(protocol), "--trace", str(trace),
        "--output", str(tmp_path / "report.txt"),
    )  # fmt: skip
    assert result.exit_code == 1
    assert "must end in .json" in result.output
    result = _invoke(
        "study", "run", "--protocol", str(protocol), "--output", str(tmp_path / "r.json")
    )
    assert result.exit_code != 0
    assert not (tmp_path / "r.json").exists()


@pytest.mark.parametrize("parquet", [False, True])
def test_export_reads_report_with_large_limit_and_writes_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parquet: bool
) -> None:
    seen: list[Any] = []
    data = {"report_sha256": "r" * 64, "evidence": "SIMULATED_EXPLORATORY"}

    def read_json(raw: bytes, *, limit: int = 16_000_000) -> dict[str, Any]:
        seen.append(("read", raw, limit))
        return data

    def export(
        report: dict[str, Any],
        *,
        parquet: bool = False,
        publication_date: str | None = None,
        license_text: str | None = None,
    ) -> bytes:
        assert publication_date is None and license_text is None
        seen.append(("export", report, parquet))
        return b"PK\x05\x06zip"

    monkeypatch.setattr(api, "read_json", read_json)
    monkeypatch.setattr(api, "export_package", export)
    report = _write(tmp_path / "report.json", b'{"r": 1}')
    out = tmp_path / "package.zip"
    args = ["study", "export", "--report", str(report), "--output", str(out)]
    result = _invoke(*args, *(["--parquet"] if parquet else []))
    assert result.exit_code == 0, result.output
    assert seen == [("read", b'{"r": 1}', 160_000_000), ("export", data, parquet)]
    assert out.read_bytes() == b"PK\x05\x06zip"
    assert _mode(out) == 0o600
    assert f"report_sha256: {'r' * 64}" in result.output


def test_export_refuses_non_zip_and_existing_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "read_json", _fail)
    report = _write(tmp_path / "report.json", b"{}")
    result = _invoke(
        "study", "export", "--report", str(report), "--output", str(tmp_path / "p.json")
    )
    assert result.exit_code == 1
    assert "must end in .zip" in result.output
    old = _write(tmp_path / "p.zip", b"old")
    result = _invoke("study", "export", "--report", str(report), "--output", str(old))
    assert result.exit_code == 1
    assert old.read_bytes() == b"old"


def test_verify_reports_service_digests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bytes] = []

    def fake(raw: bytes) -> dict[str, Any]:
        seen.append(raw)
        return {"valid": True, "report_sha256": "r" * 64, "protocol_sha256": "p" * 64}

    monkeypatch.setattr(api, "verify_package", fake)
    package = _write(tmp_path / "package.zip", b"PKzip")
    result = _invoke("study", "verify", str(package))
    assert result.exit_code == 0, result.output
    assert seen == [b"PKzip"]
    assert f"report_sha256: {'r' * 64}" in result.output
    assert f"protocol_sha256: {'p' * 64}" in result.output
    assert "Verified" in result.output


@pytest.mark.parametrize(
    "outcome", [{"valid": False}, {"valid": "yes"}, {}, ValueError("digest mismatch")]
)
def test_verify_fails_unless_the_service_says_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: object
) -> None:
    def fake(raw: bytes) -> object:
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(api, "verify_package", fake)
    package = _write(tmp_path / "package.zip", b"PKzip")
    result = _invoke("study", "verify", str(package))
    assert result.exit_code == 1
    assert "Verified" not in result.output
    assert "Error:" in result.output


def test_private_write_cleanup_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(descriptor: int) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr("os.fsync", fail)
    with pytest.raises(OSError, match="disk failure"):
        urban_cli._publish_file(tmp_path / "study.json", b"test")
    assert list(tmp_path.iterdir()) == []
    original = tmp_path / "existing.json"
    original.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        urban_cli._write_private(original, b"do not write")
    assert original.read_bytes() == b"keep"
