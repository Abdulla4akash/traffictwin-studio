"""The core install runs the simulation core alone; the studio extra adds the full application."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any
from urllib.request import url2pathname

import pytest

import traffictwin
from traffictwin import entrypoint
from traffictwin.entrypoint import STUDIO_MODULES

ROOT = Path(__file__).resolve().parents[2]
PROJECT: dict[str, Any] = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _names(requirements: list[str]) -> set[str]:
    return {re.split(r"[\s\[<>=!~;@]", item, maxsplit=1)[0].lower() for item in requirements}


def test_the_base_install_is_the_core_and_studio_is_an_extra() -> None:
    project = PROJECT["project"]
    extras = project["optional-dependencies"]
    assert _names(extras["studio"]) == STUDIO_MODULES
    assert not _names(project["dependencies"]) & (STUDIO_MODULES | {"numpy", "gymnasium"})
    assert {"pydantic", "pyyaml", "typer", "defusedxml"} == _names(project["dependencies"])
    assert "pettingzoo>=1.24,<2" in extras["rl"]
    assert {"gymnasium", "numpy", "pettingzoo"} <= _names(extras["rl"])
    assert "traffictwin[studio,rl]" in extras["dev"]
    assert "pytest-xdist>=3.6,<4" in extras["dev"]
    assert project["scripts"] == {"traffictwin": "traffictwin.entrypoint:main"}
    # A uv checkout keeps the full application by default; the wheel does not see groups.
    assert PROJECT["dependency-groups"]["studio"] == ["traffictwin[studio]"]
    assert PROJECT["tool"]["uv"]["default-groups"] == ["studio"]


def test_the_container_installs_the_full_application() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert 'pip install --no-cache-dir ".[studio]"' in dockerfile
    assert "streamlit run /opt/venv/ui/workbench/app.py" in dockerfile


def test_doctor_describes_the_whole_studio_install() -> None:
    from traffictwin.doctor import doctor_contract

    contract = doctor_contract()
    project = PROJECT["project"]
    extras = project["optional-dependencies"]
    assert {name.lower() for name in contract.required_distributions} == (
        _names(project["dependencies"]) | _names(extras["studio"])
    )
    assert _names(extras["rl"] + extras["sumo"]) <= set(contract.optional_distributions)


# Runs in a child interpreter in which every Studio module is absent.
CORE_CHILD = """
import sys
for name in {modules!r}:
    sys.modules[name] = None
from traffictwin.entrypoint import main
try:
    main(sys.argv[1:])
finally:
    loaded = sorted(n for n in {modules!r} if sys.modules.get(n) is not None)
    print("STUDIO_LOADED=" + ",".join(loaded), file=sys.stderr)
"""


def _core(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    code = CORE_CHILD.format(modules=sorted(STUDIO_MODULES))
    return subprocess.run(  # noqa: S603 - fixed interpreter and arguments
        [sys.executable, "-c", code, *args],
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        timeout=300,
    )


def test_core_install_shows_version_help_and_actionable_hints(tmp_path: Path) -> None:
    version = _core("--version", cwd=tmp_path)
    assert version.returncode == 0, version.stderr
    assert version.stdout.strip() == f"TrafficTwin {traffictwin.__version__}"

    shown = _core("--help", cwd=tmp_path)
    assert shown.returncode == 0, shown.stderr
    assert "bench" in shown.stdout and "[studio]" in shown.stdout
    assert "-m pip install" in shown.stdout

    for command in ("start", "report", "doctor"):
        refused = _core(command, "--help", cwd=tmp_path)
        assert refused.returncode == 1
        assert f"'traffictwin {command}' needs the full TrafficTwin application" in refused.stderr
        assert "[studio]" in refused.stderr and "Traceback" not in refused.stderr
        assert "Available now: traffictwin bench, traffictwin city." in refused.stderr


def test_core_bench_run_writes_the_same_bundles_as_the_full_install(tmp_path: Path) -> None:
    core_output = tmp_path / "core"
    result = _core("bench", "run", "-o", str(core_output), "--seeds", "1", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "STUDIO_LOADED=\n" in result.stderr
    assert "SIMULATED_EXPLORATORY" in result.stdout

    from typer.testing import CliRunner

    from traffictwin.cli import app
    from traffictwin.ingestion.bundle import validate_bundle

    full_output = tmp_path / "full"
    full = CliRunner().invoke(app, ["bench", "run", "-o", str(full_output), "--seeds", "1"])
    assert full.exit_code == 0, full.output

    def files(root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    core_files = files(core_output)
    assert core_files == files(full_output)
    assert json.loads(core_files["benchmark.json"])["evidence"] == "SIMULATED_EXPLORATORY"
    bundles = sorted(path.parent for path in core_output.rglob("manifest.yaml"))
    assert len(bundles) == 3
    assert all(validate_bundle(bundle).report.may_import for bundle in bundles)


def test_complete_install_runs_the_full_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        entrypoint.main(["start", "--help"])
    assert stopped.value.code == 0
    assert "workspace" in capsys.readouterr().out


def test_python_dash_m_uses_the_same_routing(tmp_path: Path) -> None:
    result = subprocess.run(  # noqa: S603 - fixed interpreter and arguments
        [sys.executable, "-m", "traffictwin", "--version"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"TrafficTwin {traffictwin.__version__}"


def test_other_missing_modules_are_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> object:
        raise ModuleNotFoundError("No module named 'pydantic'", name="pydantic")

    monkeypatch.setattr(entrypoint, "_load_full_cli", broken)
    with pytest.raises(ModuleNotFoundError, match="pydantic"):
        entrypoint.main(["start", "--help"])
    monkeypatch.setattr(entrypoint, "core_app", broken)
    with pytest.raises(ModuleNotFoundError, match="pydantic"):
        entrypoint.main(["bench", "scenarios"])


@pytest.mark.parametrize(
    ("args", "marker"), [(["bench", "scenarios"], "grid-small"), (["city", "list"], "dlr")]
)
def test_core_commands_bypass_studio_imports(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    marker: str,
) -> None:
    def refuse() -> None:
        raise AssertionError("The full application was imported")

    monkeypatch.setattr(entrypoint, "_load_full_cli", refuse)
    with pytest.raises(SystemExit) as stopped:
        entrypoint.main(args)
    assert stopped.value.code == 0 and marker in capsys.readouterr().out


def test_installed_but_broken_studio_package_is_not_treated_as_core() -> None:
    # pyproj is installed in the development environment, so its absence is not the cause.
    assert entrypoint.missing_studio_module(ModuleNotFoundError(name="pyproj._internal")) is None
    assert entrypoint.missing_studio_module(ModuleNotFoundError(name="altair")) is None
    assert entrypoint.missing_studio_module(ModuleNotFoundError(name=None)) is None


def test_absent_studio_package_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(entrypoint, "_installed", lambda _name: False)
    error = ModuleNotFoundError(name="streamlit.web")
    assert entrypoint.missing_studio_module(error) == "streamlit"


@pytest.mark.parametrize(
    ("record", "requirement", "editable"),
    [
        (
            {
                "url": "https://github.com/example/traffictwin.git",
                "vcs_info": {"vcs": "git", "commit_id": "abc123", "requested_revision": "main"},
            },
            "traffictwin[studio] @ git+https://github.com/example/traffictwin.git@abc123",
            False,
        ),
        (
            {"url": "file:///work/traffictwin", "dir_info": {"editable": True}},
            url2pathname("/work/traffictwin") + "[studio]",
            True,
        ),
        (
            {"url": "file:///dist/traffictwin-0.7.0-py3-none-any.whl", "archive_info": {}},
            url2pathname("/dist/traffictwin-0.7.0-py3-none-any.whl") + "[studio]",
            False,
        ),
        (
            {"url": "https://example.org/traffictwin-0.7.0.tar.gz", "archive_info": {}},
            "traffictwin[studio] @ https://example.org/traffictwin-0.7.0.tar.gz",
            False,
        ),
    ],
)
def test_the_hint_reinstalls_from_the_recorded_source(
    monkeypatch: pytest.MonkeyPatch,
    record: dict[str, Any] | None,
    requirement: str,
    editable: bool,
) -> None:
    monkeypatch.setattr(entrypoint, "_direct_url", lambda: record)
    assert entrypoint.studio_requirement() == (requirement, editable)
    hint = entrypoint.studio_install_hint(["start"])
    assert f'-m pip install {"-e " if editable else ""}"{requirement}"' in hint
    if editable:
        assert "uv sync" in hint
    else:
        assert f'uvx --from "{requirement}" traffictwin start' in hint


def test_an_unrecorded_source_is_not_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(entrypoint, "_direct_url", lambda: None)
    monkeypatch.setattr(
        entrypoint, "_repository_url", lambda: "https://github.com/Abdulla4akash/traffictwin-studio"
    )
    assert entrypoint.studio_requirement() == (None, False)
    hint = entrypoint.studio_install_hint(["start"])
    assert "==" not in hint
    assert '-m pip install "<wheel file, folder or URL>[studio]"' in hint
    assert "uv sync" in hint
    assert (
        'uvx --from "traffictwin[studio] @ '
        'git+https://github.com/Abdulla4akash/traffictwin-studio.git" traffictwin start'
    ) in hint
    monkeypatch.setattr(entrypoint, "_repository_url", lambda: None)
    assert "uvx" not in entrypoint.studio_install_hint()
