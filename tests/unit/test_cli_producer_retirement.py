"""Regressions for retiring the external producer's evaluator commands from the CLI."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from traffictwin.cli import app

CLI_SOURCE = Path("src/traffictwin/cli.py")
PRODUCER_TERMS = ("randy", "vec_env", "tos_data", "tos-data")


def _subcommands(command: object) -> dict[str, object]:
    commands = getattr(command, "commands", None)
    return dict(commands) if isinstance(commands, dict) else {}


def _command_paths(group: object, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    for name, command in _subcommands(group).items():
        path = (*prefix, name)
        paths.add(path)
        paths |= _command_paths(command, path)
    return paths


@pytest.fixture(scope="module")
def command_paths() -> set[tuple[str, ...]]:
    paths = _command_paths(typer.main.get_command(app))
    assert paths
    return paths


def test_vec_and_tos_command_groups_are_retired(command_paths: set[tuple[str, ...]]) -> None:
    integration = {path[1] for path in command_paths if path[0] == "integration" and len(path) > 1}

    assert "vec" not in integration
    assert "tos" not in integration
    assert {"external", "sumo", "manchester"} <= integration


@pytest.mark.parametrize("group", ["vec", "tos"])
def test_retired_command_groups_fail_as_unknown(group: str) -> None:
    result = CliRunner().invoke(app, ["integration", group, "--help"])

    assert result.exit_code != 0
    assert "No such command" in result.output


def test_producer_neutral_cli_surfaces_remain(command_paths: set[tuple[str, ...]]) -> None:
    assert {
        ("capabilities",),
        ("doctor",),
        ("integration", "external", "contract"),
        ("integration", "external", "discover"),
        ("integration", "external", "inspect"),
        ("integration", "sumo", "import"),
    } <= command_paths


def test_no_command_or_help_names_the_producer(command_paths: set[tuple[str, ...]]) -> None:
    root = typer.main.get_command(app)
    for path in command_paths:
        command: object = root
        for name in path:
            command = _subcommands(command)[name]
        help_text = getattr(command, "help", None) or ""
        short_help = getattr(command, "short_help", None) or ""
        text = " ".join([*path, help_text, short_help]).lower()
        for term in PRODUCER_TERMS:
            assert term not in text, (path, term)


def test_cli_source_imports_no_retired_producer_package() -> None:
    tree = ast.parse(CLI_SOURCE.read_text(encoding="utf-8"))
    modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }

    retired = sorted(
        module
        for module in modules
        if module.startswith(("traffictwin.integration.vec_", "traffictwin.integration.tos"))
        or module == "traffictwin.integration.manchester.randy"
    )
    assert retired == []
    assert "randy" not in CLI_SOURCE.read_text(encoding="utf-8").lower()


def test_capabilities_command_still_reports_the_import_only_manifest() -> None:
    result = CliRunner().invoke(app, ["capabilities"])

    assert result.exit_code == 0, result.output
    assert "adapter: generic_csv" in result.output
    assert "direct_launch: false" in result.output
