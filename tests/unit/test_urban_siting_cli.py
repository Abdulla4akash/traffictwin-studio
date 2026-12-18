"""Isolated tests for ``traffictwin.urban.siting_cli`` with small fake services."""

from __future__ import annotations

import json
import stat
import sys
import types
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NoReturn

import pytest
import typer
from typer.testing import CliRunner, Result

import traffictwin.urban as urban
from traffictwin.urban import api, siting_cli
from traffictwin.urban import cli as urban_cli
from traffictwin.urban import package as study_package

TRACE_A = b'{"trace": "a"}\n'
TRACE_B = b'{"trace": "b"}\n'
CONTEXTS = b'{"contexts": [], "duration_s": 60, "time_zone": "Europe/London"}'
WINDOW_MARKER = "WINDOW-ID-MARKER-7"
ROW_MARKER = "VEHICLE-ROW-MARKER-42"
LAZY = ("windows", "siting", "siting_example", "siting_package", "audit", "disclosure")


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


def _fail(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("the service must not be called")


def _fake(monkeypatch: pytest.MonkeyPatch, name: str, **functions: Callable[..., Any]) -> None:
    """Install ``traffictwin.urban.<name>`` as a small fake module for this test."""

    module = types.ModuleType(f"traffictwin.urban.{name}")
    for key, function in functions.items():
        setattr(module, key, function)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(urban, name, module, raising=False)


def _window_files(count: int = 2) -> dict[str, bytes]:
    files = {"contexts.json": CONTEXTS, "window-audit.json": b""}
    files["window-audit.json"] = (
        b'{"input_rows": 9, "outside_rows": 2, "window_rows": 7, "note": "x"}'
    )
    for number in range(1, count + 1):
        files[f"trace-{number:02d}.json"] = b'{"trace": %d}' % number
        files[f"qa-{number:02d}.json"] = b'{"qa": %d}' % number
    return files


def _windows_dir(tmp_path: Path, count: int, name: str = "windows") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    for file_name, data in _window_files(count).items():
        # A hand-prepared folder can have nonpadded names and has no cutter audit.
        if file_name != "window-audit.json":
            _write(folder / file_name, data)
    return folder


# Registration and laziness -------------------------------------------------------------


def test_commands_are_registered_once_without_importing_services(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in LAZY:
        monkeypatch.delitem(sys.modules, f"traffictwin.urban.{name}", raising=False)
    app = _app()
    names = [group.name for group in app.registered_groups]
    assert names.count("siting") == names.count("mobility") == names.count("study") == 1
    groups = {group.name: group.typer_instance for group in app.registered_groups}
    commands = {
        name: [command.name for command in group.registered_commands]
        for name, group in groups.items()
        if name is not None and group is not None
    }
    assert commands["mobility"] == ["import", "check", "window"]
    assert commands["study"] == ["example", "freeze", "run", "export", "verify", "audit"]
    assert commands["siting"] == ["example", "freeze", "run", "export", "verify", "audit"]
    for args in (("siting", "--help"), ("siting", "freeze", "--help"), ("study", "--help")):
        assert _invoke(*args).exit_code == 0
    assert "study verify" in _invoke("siting", "verify", "--help").output
    assert not [name for name in LAZY if f"traffictwin.urban.{name}" in sys.modules]


# mobility window -------------------------------------------------------------------------


@pytest.fixture
def window_inputs(tmp_path: Path) -> list[str]:
    raw = _write(tmp_path / "raw.parquet", f"{ROW_MARKER}\n".encode())
    manifest = _write(tmp_path / "manifest.json", b'{"step_s": 1}')
    windows = _write(tmp_path / "windows.csv", f"window_id\n{WINDOW_MARKER}\n".encode())
    return [
        "mobility", "window", "--input", str(raw), "--manifest", str(manifest),
        "--windows", str(windows), "--time-zone", "Europe/London",
    ]  # fmt: skip


def test_window_writes_private_folder_and_aggregate_summary(
    tmp_path: Path, window_inputs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def cut_windows(
        raw: bytes, manifest: bytes, windows: bytes, *, time_zone: str, parquet: bool = False
    ) -> dict[str, bytes]:
        seen.append((raw, manifest, windows, time_zone, parquet))
        return _window_files(2)

    _fake(monkeypatch, "windows", cut_windows=cut_windows)
    out = tmp_path / "private"
    result = _invoke(*window_inputs, "--output", str(out))
    assert result.exit_code == 0, result.output
    assert seen == [
        (
            f"{ROW_MARKER}\n".encode(),
            b'{"step_s": 1}',
            f"window_id\n{WINDOW_MARKER}\n".encode(),
            "Europe/London",
            True,
        )
    ]
    assert {path.name: path.read_bytes() for path in out.iterdir()} == _window_files(2)
    assert _mode(out) == 0o700
    assert all(_mode(path) == 0o600 for path in out.iterdir())
    assert "PRIVATE" in result.output and "Wrote 2 private window traces" in result.output
    for line in ("input_rows: 9", "outside_rows: 2", "window_rows: 7"):
        assert line in result.output
    assert WINDOW_MARKER not in result.output and ROW_MARKER not in result.output
    assert "note" not in result.output


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda files: files.pop("contexts.json"), id="no-contexts"),
        pytest.param(lambda files: files.pop("window-audit.json"), id="no-audit"),
        pytest.param(lambda files: files.pop("trace-01.json"), id="gap"),
        pytest.param(lambda files: files.pop("qa-02.json"), id="missing-qa"),
        pytest.param(lambda files: files.update({"trace-2.json": b"x"}), id="duplicate-number"),
        pytest.param(lambda files: files.update({"../trace-03.json": b"x"}), id="path"),
        pytest.param(lambda files: files.update({f"{WINDOW_MARKER}.json": b"x"}), id="window-id"),
        pytest.param(lambda files: files.update({"trace-01.json": b""}), id="empty"),
    ],
)
def test_window_refuses_unexpected_cutter_output(
    tmp_path: Path,
    window_inputs: list[str],
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[dict[str, bytes]], object],
) -> None:
    files = _window_files(2)
    change(files)
    _fake(monkeypatch, "windows", cut_windows=lambda *_a, **_k: files)
    result = _invoke(*window_inputs, "--output", str(tmp_path / "private"))
    assert result.exit_code == 1
    assert "window cutter" in result.output
    assert WINDOW_MARKER not in result.output
    assert not (tmp_path / "private").exists()


def test_window_bounds_traces_and_checks_inputs_first(
    tmp_path: Path, window_inputs: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake(monkeypatch, "windows", cut_windows=lambda *_a, **_k: _window_files(3))
    monkeypatch.setattr(urban_cli, "MAX_TRACES", 2)
    result = _invoke(*window_inputs, "--output", str(tmp_path / "private"))
    assert result.exit_code == 1 and "more than 2 traces" in result.output
    assert not (tmp_path / "private").exists()

    _fake(monkeypatch, "windows", cut_windows=_fail)
    existing = tmp_path / "existing"
    existing.mkdir()
    result = _invoke(*window_inputs, "--output", str(existing))
    assert result.exit_code == 1 and "already exists" in result.output
    bad = [*window_inputs]
    bad[bad.index("--input") + 1] = str(_write(tmp_path / "raw.txt", b"x"))
    result = _invoke(*bad, "--output", str(tmp_path / "other"))
    assert result.exit_code == 1 and "must be a .csv or .parquet" in result.output


# siting example ----------------------------------------------------------------------------


def test_example_publishes_files_and_never_overwrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"mobility.csv": b"m\n", "settings.json": b"{}", "zone_groups.csv": b"z\n"}
    _fake(monkeypatch, "siting_example", siting_files=lambda: dict(files))
    out = tmp_path / "inputs"
    result = _invoke("siting", "example", "--output", str(out))
    assert result.exit_code == 0, result.output
    assert {path.name: path.read_bytes() for path in out.iterdir()} == files
    assert "synthetic" in result.output
    result = _invoke("siting", "example", "--output", str(out))
    assert result.exit_code == 1 and "already exists" in result.output


# siting freeze -----------------------------------------------------------------------------


class FreezeFakes:
    """Records the calls a freeze makes and returns small protocol files."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.combined: list[tuple[bytes, bytes]] = []
        self.frozen: list[tuple[Any, ...]] = []
        _fake(
            monkeypatch,
            "siting",
            combine_settings=self.combine_settings,
            freeze_siting=self.freeze_siting,
        )
        _fake(monkeypatch, "siting_package", freeze_files=self.freeze_files)

    def combine_settings(self, settings: bytes, contexts: bytes) -> bytes:
        self.combined.append((settings, contexts))
        return b'{"combined": true}'

    def freeze_siting(
        self,
        settings: bytes,
        traces: Sequence[bytes],
        sites: Sequence[tuple[str, bytes]],
        *,
        classes: bytes | None = None,
        zones: bytes | None = None,
        groups: bytes | None = None,
        min_spans: int | None = None,
        pairwise: bool = False,
    ) -> dict[str, Any]:
        self.frozen.append((settings, list(traces), list(sites), classes, zones, groups, min_spans))
        return {
            "format": "traffictwin.urban.protocol.v2",
            "protocol_sha256": "p" * 64,
            "evidence": "SIMULATED_EXPLORATORY",
            "reference": "now",
            "support": [{"low_support": True}, {"low_support": False}, {"low_support": True}],
        }

    def freeze_files(self, protocol: dict[str, Any]) -> dict[str, bytes]:
        return {
            "protocol.json": json.dumps(protocol).encode(),
            "support.csv": b"plan,trace\n",
            "resolution.json": b"{}",
        }


def _freeze_args(tmp_path: Path, *extra: str, plans: Sequence[str] = ("now", "more")) -> list[str]:
    settings = _write(tmp_path / "settings.json", b'{"format": "v1"}')
    args = ["siting", "freeze", "--settings", str(settings)]
    for name in plans:
        sites = _write(tmp_path / f"sites-{name or 'blank'}.csv", f"site,{name}\n".encode())
        args += ["--sites", f"{name}={sites}"]
    return [*args, *extra, "--output", str(tmp_path / "frozen")]


def test_freeze_with_traces_merges_contexts_and_keeps_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fakes = FreezeFakes(monkeypatch)
    second = _write(tmp_path / "b.json", TRACE_B)
    first = _write(tmp_path / "a.json", TRACE_A)
    contexts = _write(tmp_path / "contexts.json", CONTEXTS)
    groups = _write(tmp_path / "groups.csv", b"zone_id,group_set,group\n")
    extra = (
        "--trace", str(second), "--trace", str(first), "--contexts", str(contexts),
        "--groups", str(groups), "--min-spans", "3",
    )  # fmt: skip
    result = _invoke(*_freeze_args(tmp_path, *extra, plans=("now", "more", "most")))
    assert result.exit_code == 0, result.output
    assert fakes.combined == [(b'{"format": "v1"}', CONTEXTS)]
    assert fakes.frozen == [
        (
            b'{"combined": true}',
            [TRACE_B, TRACE_A],
            [("now", b"site,now\n"), ("more", b"site,more\n"), ("most", b"site,most\n")],
            None,
            None,
            b"zone_id,group_set,group\n",
            3,
        )
    ]
    out = tmp_path / "frozen"
    assert sorted(path.name for path in out.iterdir()) == [
        "protocol.json", "resolution.json", "support.csv",
    ]  # fmt: skip
    assert _mode(out) == 0o700 and _mode(out / "protocol.json") == 0o600
    for line in (f"protocol_sha256: {'p' * 64}", "reference: now", "plans: 3"):
        assert line in result.output
    assert "support cells below min_spans: 2 of 3" in result.output


def test_freeze_without_contexts_passes_settings_and_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fakes = FreezeFakes(monkeypatch)
    trace = _write(tmp_path / "a.json", TRACE_A)
    result = _invoke(*_freeze_args(tmp_path, "--trace", str(trace)))
    assert result.exit_code == 0, result.output
    assert fakes.combined == []
    assert fakes.frozen[0][0] == b'{"format": "v1"}'
    assert fakes.frozen[0][3:] == (None, None, None, None)


def test_freeze_reads_windows_dir_in_number_order_with_its_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fakes = FreezeFakes(monkeypatch)
    folder = _windows_dir(tmp_path, 10)
    for number in range(1, 10):  # Unpadded names must still sort by number: 2 before 10.
        (folder / f"trace-{number:02d}.json").rename(folder / f"trace-{number}.json")
    _write(folder / "notes.txt", b"ignored")
    result = _invoke(*_freeze_args(tmp_path, "--windows-dir", str(folder)))
    assert result.exit_code == 0, result.output
    assert fakes.frozen[0][1] == [b'{"trace": %d}' % number for number in range(1, 11)]
    assert fakes.combined == [(b'{"format": "v1"}', CONTEXTS)]

    # The same contexts given again, laid out differently, do not conflict.
    (tmp_path / "frozen").rename(tmp_path / "first")
    same = _write(tmp_path / "same.json", json.dumps(json.loads(CONTEXTS), indent=4).encode())
    result = _invoke(*_freeze_args(tmp_path, "--windows-dir", str(folder), "--contexts", str(same)))
    assert result.exit_code == 0, result.output


def _broken_dirs(tmp_path: Path) -> dict[str, tuple[list[str], str]]:
    """Folder arguments a freeze must refuse, with a part of the expected error."""

    gap = _windows_dir(tmp_path, 3, "gap")
    (gap / "trace-02.json").unlink()
    linked = _windows_dir(tmp_path, 2, "linked")
    (linked / "trace-02.json").unlink()
    (linked / "trace-02.json").symlink_to(tmp_path / "outside.json")
    _write(tmp_path / "outside.json", TRACE_B)
    alias = tmp_path / "alias"
    alias.symlink_to(_windows_dir(tmp_path, 2, "real"))
    no_contexts = _windows_dir(tmp_path, 2, "no-contexts")
    (no_contexts / "contexts.json").unlink()
    repeated = _windows_dir(tmp_path, 2, "repeated")
    _write(repeated / "trace-02.json", (repeated / "trace-01.json").read_bytes())
    empty = tmp_path / "empty"
    empty.mkdir()
    other = _write(tmp_path / "other.json", b'{"contexts": [1]}')
    trace = _write(tmp_path / "a.json", TRACE_A)
    return {
        "gap": (["--windows-dir", str(gap)], "without gaps"),
        "linked-trace": (["--windows-dir", str(linked)], "symbolic link"),
        "linked-folder": (["--windows-dir", str(alias)], "symbolic link"),
        "no-contexts": (["--windows-dir", str(no_contexts)], "no contexts.json"),
        "repeated": (["--windows-dir", str(repeated)], "give each trace once"),
        "empty": (["--windows-dir", str(empty)], "no trace-01.json"),
        "missing": (["--windows-dir", str(tmp_path / "nope")], "does not exist"),
        "file": (["--windows-dir", str(trace)], "not a folder"),
        "conflict": (
            ["--windows-dir", str(_windows_dir(tmp_path, 1, "ok")), "--contexts", str(other)],
            "--contexts differs",
        ),
        "both": (["--windows-dir", str(empty), "--trace", str(trace)], "not both"),
        "neither": ([], "--trace files in order or --windows-dir"),
    }


@pytest.mark.parametrize(
    "case",
    [
        "gap", "linked-trace", "linked-folder", "no-contexts", "repeated", "empty",
        "missing", "file", "conflict", "both", "neither",
    ],
)  # fmt: skip
def test_freeze_refuses_unsafe_or_conflicting_trace_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    _fake(monkeypatch, "siting", combine_settings=_fail, freeze_siting=_fail)
    args, expected = _broken_dirs(tmp_path)[case]
    result = _invoke(*_freeze_args(tmp_path, *args))
    assert result.exit_code == 1
    assert expected in result.output
    assert "Traceback" not in result.output
    assert not (tmp_path / "frozen").exists()


def test_windows_dir_traces_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake(monkeypatch, "siting", combine_settings=_fail, freeze_siting=_fail)
    folder = _windows_dir(tmp_path, 3)
    monkeypatch.setattr(urban_cli, "MAX_TRACES", 2)
    result = _invoke(*_freeze_args(tmp_path, "--windows-dir", str(folder)))
    assert result.exit_code == 1 and "more than 2 traces" in result.output
    monkeypatch.setattr(urban_cli, "MAX_TRACES", 40)
    monkeypatch.setattr(urban_cli, "MAX_TRACE_BYTES", 25)
    result = _invoke(*_freeze_args(tmp_path, "--windows-dir", str(folder)))
    assert result.exit_code == 1 and "would exceed" in result.output


@pytest.mark.parametrize(
    ("plans", "expected"),
    [
        (("now",), "give 2 to 4 --sites"),
        (("a", "b", "c", "d", "e"), "give 2 to 4 --sites"),
        (("now", "now"), "--sites 2 repeats a plan name"),
        (("now", ""), "--sites 2 must look like NAME=FILE"),
    ],
)
def test_freeze_checks_site_plans_before_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plans: tuple[str, ...], expected: str
) -> None:
    _fake(monkeypatch, "siting", combine_settings=_fail, freeze_siting=_fail)
    trace = _write(tmp_path / "a.json", TRACE_A)
    result = _invoke(*_freeze_args(tmp_path, "--trace", str(trace), plans=plans))
    assert result.exit_code == 1
    assert expected in result.output
    bare = ["siting", "freeze", "--settings", str(trace), "--trace", str(trace)]
    result = _invoke(*bare, "--sites", "a=x", "--sites", "plain", "--output", str(tmp_path / "o"))
    assert result.exit_code == 1 and "--sites 2 must look like NAME=FILE" in result.output


@pytest.mark.parametrize(
    "files",
    [
        {"protocol.json": b"{}", "support.csv": b"x"},
        {"protocol.json": b"{}", "support.csv": b"x", "resolution.json": b"{}", "../a.csv": b"x"},
        {"protocol.json": b"", "support.csv": b"x", "resolution.json": b"{}"},
    ],
)
def test_freeze_publishes_only_complete_flat_protocol_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes]
) -> None:
    FreezeFakes(monkeypatch)
    _fake(monkeypatch, "siting_package", freeze_files=lambda _protocol: files)
    trace = _write(tmp_path / "a.json", TRACE_A)
    result = _invoke(*_freeze_args(tmp_path, "--trace", str(trace)))
    assert result.exit_code == 1
    assert not (tmp_path / "frozen").exists()
    assert not [path.name for path in tmp_path.iterdir() if path.name.startswith(".")]


# siting run --------------------------------------------------------------------------------


def test_run_with_windows_dir_validates_and_writes_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    report = {
        "format": "traffictwin.urban.report.v2",
        "report_sha256": "r" * 64,
        "evidence": "SIMULATED_EXPLORATORY",
        "protocol": {"protocol_sha256": "p" * 64},
    }

    def run_siting(protocol: bytes, traces: Sequence[bytes]) -> dict[str, Any]:
        seen.append((protocol, list(traces)))
        return report

    def validate_siting_report(data: dict[str, Any]) -> None:
        seen.append(data)

    _fake(
        monkeypatch, "siting", run_siting=run_siting, validate_siting_report=validate_siting_report
    )
    protocol = _write(tmp_path / "protocol.json", b'{"p": 1}')
    folder = _windows_dir(tmp_path, 2)
    (folder / "contexts.json").unlink()  # A run does not need the contexts.
    out = tmp_path / "report.json"
    result = _invoke(
        "siting", "run", "--protocol", str(protocol), "--windows-dir", str(folder),
        "--output", str(out),
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert seen == [(b'{"p": 1}', [b'{"trace": 1}', b'{"trace": 2}']), report]
    assert json.loads(out.read_text()) == report and _mode(out) == 0o600
    for line in (f"report_sha256: {'r' * 64}", f"protocol_sha256: {'p' * 64}"):
        assert line in result.output


def test_run_writes_nothing_when_the_report_does_not_validate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def invalid(_data: dict[str, Any]) -> NoReturn:
        raise ValueError("report check failed")

    _fake(
        monkeypatch,
        "siting",
        run_siting=lambda *_a: {"report_sha256": "r" * 64},
        validate_siting_report=invalid,
    )
    protocol = _write(tmp_path / "protocol.json", b"{}")
    trace = _write(tmp_path / "a.json", TRACE_A)
    base = ["siting", "run", "--protocol", str(protocol), "--trace", str(trace), "--output"]
    result = _invoke(*base, str(tmp_path / "report.json"))
    assert result.exit_code == 1 and "report check failed" in result.output
    assert not (tmp_path / "report.json").exists()
    result = _invoke(*base, str(tmp_path / "report.txt"))
    assert result.exit_code == 1 and "must end in .json" in result.output


# siting export and verify ------------------------------------------------------------------


def test_export_and_verify_siting_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    data = {"report_sha256": "r" * 64, "evidence": "SIMULATED_EXPLORATORY"}

    def export_siting(report: dict[str, Any]) -> bytes:
        seen.append(report)
        return b"PK-zip"

    def verify_siting(raw: bytes) -> dict[str, Any]:
        seen.append(raw)
        return {
            "valid": True,
            "format": "traffictwin.urban.siting_package.v1",
            "report_sha256": "r" * 64,
            "protocol_sha256": "p" * 64,
            "evidence": "SIMULATED_EXPLORATORY",
            "plans": 3,
            "runs": 12,
        }

    _fake(monkeypatch, "siting_package", export_siting=export_siting, verify_siting=verify_siting)
    monkeypatch.setattr(api, "verify_package", _fail)
    report = _write(tmp_path / "report.json", json.dumps(data).encode())
    out = tmp_path / "siting.zip"
    result = _invoke("siting", "export", "--report", str(report), "--output", str(out))
    assert result.exit_code == 0, result.output
    assert out.read_bytes() == b"PK-zip" and _mode(out) == 0o600
    result = _invoke("siting", "verify", str(out))
    assert result.exit_code == 0, result.output
    assert seen == [data, b"PK-zip"]
    for line in ("plans: 3", "runs: 12", f"protocol_sha256: {'p' * 64}", "format: traffictwin"):
        assert line in result.output

    result = _invoke("siting", "export", "--report", str(report), "--output", str(out))
    assert result.exit_code == 1 and "already exists" in result.output
    result = _invoke(
        "siting", "export", "--report", str(report), "--output", str(tmp_path / "x.tar")
    )
    assert result.exit_code == 1 and "must end in .zip" in result.output


@pytest.mark.parametrize("answer", [{"valid": False}, {"valid": "yes"}, ["valid"]])
def test_siting_verify_fails_unless_valid_is_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    _fake(monkeypatch, "siting_package", verify_siting=lambda _raw: answer)
    package = _write(tmp_path / "siting.zip", b"PK")
    result = _invoke("siting", "verify", str(package))
    assert result.exit_code == 1 and "did not verify" in result.output


# study audit -------------------------------------------------------------------------------


@pytest.mark.parametrize("min_offers", [None, 7])
def test_study_audit_writes_audit_and_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, min_offers: int | None
) -> None:
    seen: list[Any] = []
    report = {"report_sha256": "r" * 64}

    def load_verified_report(raw: bytes) -> dict[str, Any]:
        seen.append(raw)
        return report

    def disclosure_review(data: dict[str, Any], **options: int) -> dict[str, Any]:
        assert data is report
        seen.append(options)
        return {"cells_below_min_offers": 1}

    monkeypatch.setattr(study_package, "load_verified_report", load_verified_report, raising=False)
    _fake(monkeypatch, "audit", audit_report=lambda data: {"checks": len(data)})
    _fake(monkeypatch, "disclosure", disclosure_review=disclosure_review)
    package = _write(tmp_path / "study.zip", b"PK-study")
    out = tmp_path / "audit.json"
    extra = [] if min_offers is None else ["--min-offers", str(min_offers)]
    result = _invoke("study", "audit", str(package), *extra, "--output", str(out))
    assert result.exit_code == 0, result.output
    assert seen == [b"PK-study", {} if min_offers is None else {"min_offers": min_offers}]
    assert json.loads(out.read_text()) == {
        "audit": {"checks": 1},
        "disclosure": {"cells_below_min_offers": 1},
    }
    assert _mode(out) == 0o600
    result = _invoke("study", "audit", str(package), "--output", str(out))
    assert result.exit_code == 1 and "already exists" in result.output


def test_study_audit_reports_unverified_packages_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_raw: bytes) -> NoReturn:
        raise ValueError("package digest mismatch\n" + "x" * 1000)

    monkeypatch.setattr(study_package, "load_verified_report", refuse, raising=False)
    _fake(monkeypatch, "audit", audit_report=_fail)
    _fake(monkeypatch, "disclosure", disclosure_review=_fail)
    package = _write(tmp_path / "study.zip", b"PK-study")
    out = tmp_path / "audit.json"
    result = _invoke("study", "audit", str(package), "--output", str(out))
    assert result.exit_code == 1
    error = [line for line in result.output.splitlines() if line.startswith("Error:")]
    assert len(error) == 1 and len(error[0]) <= urban_cli.MAX_ERROR_CHARS + len("Error: ")
    assert not out.exists()


def test_study_verify_still_uses_the_single_study_verifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake(monkeypatch, "siting_package", verify_siting=_fail)
    monkeypatch.setattr(api, "verify_package", lambda _raw: {"valid": True, "evidence": "E"})
    package = _write(tmp_path / "study.zip", b"PK")
    result = _invoke("study", "verify", str(package))
    assert result.exit_code == 0, result.output
    assert "evidence: E" in result.output


def test_siting_cli_constants_match_the_contract() -> None:
    assert (siting_cli.MIN_PLANS, siting_cli.MAX_PLANS) == (2, 4)
    assert siting_cli.FREEZE_FILES == ("protocol.json", "support.csv", "resolution.json")
