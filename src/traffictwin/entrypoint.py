"""Choose between the full command line and the core-only command line.

A plain install of the package contains the open simulation core
(`traffictwin.env`) and `traffictwin bench`. The Studio application and the other
commands need the `studio` extra. When that extra is missing, this entry point
still runs `traffictwin bench` and explains how to add the rest.

This module must import nothing outside the core install at module level.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, distribution
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

import typer

from traffictwin import __version__

# Top-level modules provided only by the `studio` extra in pyproject.toml.
STUDIO_MODULES = frozenset(
    {"httpx", "plotly", "pyarrow", "pydeck", "pyproj", "pypdf", "reportlab", "streamlit"}
)
CORE_COMMANDS = ("bench", "city")
PROG_NAME = "traffictwin"


def missing_studio_module(error: ModuleNotFoundError) -> str | None:
    """Return the Studio module whose absence caused `error`, or None for any other cause."""

    name = (error.name or "").partition(".")[0]
    if name not in STUDIO_MODULES:
        return None
    # A Studio package that is installed but broken is a real fault, not a core install.
    return None if _installed(name) else name


def _installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return True


def _load_full_cli() -> ModuleType:
    return importlib.import_module("traffictwin.cli")


def _direct_url() -> dict[str, Any] | None:
    try:
        text = distribution("traffictwin").read_text("direct_url.json")
    except PackageNotFoundError:
        return None
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("url"), str) else None


def _repository_url() -> str | None:
    try:
        urls = distribution("traffictwin").metadata.get_all("Project-URL") or []
    except PackageNotFoundError:
        return None
    for item in urls:
        label, _, url = str(item).partition(",")
        if label.strip().lower() == "repository" and url.strip().startswith("https://"):
            return url.strip()
    return None


def studio_requirement() -> tuple[str | None, bool]:
    """Return a requirement for this same TrafficTwin source with Studio, and if it is editable.

    The source is read from the installer's record (PEP 610). When there is no record the
    source is unknown, and None is returned rather than guessing a package index.
    """

    record = _direct_url()
    if record is None:
        return None, False
    url: str = record["url"]
    vcs = record.get("vcs_info")
    if isinstance(vcs, dict):
        commit = vcs.get("commit_id") or vcs.get("requested_revision")
        suffix = f"@{commit}" if isinstance(commit, str) and commit else ""
        return f"traffictwin[studio] @ {vcs.get('vcs', 'git')}+{url}{suffix}", False
    parts = urlsplit(url)
    if parts.scheme == "file":
        path = url2pathname(parts.path)
        directory = record.get("dir_info")
        editable = isinstance(directory, dict) and directory.get("editable") is True
        return f"{path}[studio]", editable
    return f"traffictwin[studio] @ {url}", False


def studio_install_hint(command: Sequence[str] = ()) -> str:
    """Return commands that add the Studio application to this install."""

    requirement, editable = studio_requirement()
    python = sys.executable or "python"
    if " " in python:
        python = f'"{python}"'
    shown = " ".join([PROG_NAME, *command]) if command else f"{PROG_NAME} start"
    if requirement is None:
        lines = [
            "Add the Studio application: reinstall from the same source with the studio extra:",
            f'  {python} -m pip install "<wheel file, folder or URL>[studio]"',
            "In a uv source checkout, run: uv sync",
        ]
        repository = _repository_url()
        if repository is not None:
            source = f"traffictwin[studio] @ git+{repository}.git"
            lines.append(f'Or run the latest source with uv: uvx --from "{source}" {shown}')
        return "\n".join(lines)
    flag = "-e " if editable else ""
    lines = [
        "Add the Studio application to this environment with:",
        f'  {python} -m pip install {flag}"{requirement}"',
    ]
    if editable:
        lines.append("In a uv source checkout, run: uv sync")
    else:
        lines.append(f'Or run it once with uv: uvx --from "{requirement}" {shown}')
    return "\n".join(lines)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"TrafficTwin {__version__}")
        raise typer.Exit()


def core_app() -> typer.Typer:
    """Build the command line for an install without the Studio extra."""

    from traffictwin.env.city_sources import register
    from traffictwin.env.cli import app as bench_app

    app = typer.Typer(
        no_args_is_help=True,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"]},
        help=(
            "TrafficTwin core: 'traffictwin bench' and 'traffictwin city'. "
            "This install does not include the Studio application or the other commands."
        ),
        # "\b" keeps the commands on their own unwrapped lines.
        epilog="\b\n" + studio_install_hint(),
    )

    @app.callback()
    def _main(
        version: bool = typer.Option(
            False,
            "--version",
            callback=_show_version,
            is_eager=True,
            help="Show the installed version and exit.",
        ),
    ) -> None:
        """Shared top-level CLI options."""

    app.add_typer(bench_app, name="bench")
    register(app)
    return app


def requested_command(args: Sequence[str]) -> str | None:
    """Return the first command word; the top-level options all take no value."""

    return next((item for item in args if not item.startswith("-")), None)


def unavailable_message(command: str, missing: str) -> str:
    """Explain that `command` needs Studio and how to add it."""

    available = ", ".join(f"{PROG_NAME} {item}" for item in CORE_COMMANDS)
    return (
        f"'{PROG_NAME} {command}' needs the full TrafficTwin application, which this core "
        f"install does not include (module '{missing}' is not installed).\n"
        f"{studio_install_hint([command])}\n"
        f"Available now: {available}."
    )


def main(args: Sequence[str] | None = None) -> None:
    """Run the full command line, or the core command line when Studio is not installed."""

    argv = list(sys.argv[1:] if args is None else args)
    # Even a full installation must be able to run the simulator without
    # paying the import cost of the Studio, projection and reporting stacks.
    if argv and argv[0] in CORE_COMMANDS:
        core_app()(args=argv, prog_name=PROG_NAME)
        return
    try:
        full = _load_full_cli()
    except ModuleNotFoundError as error:
        missing = missing_studio_module(error)
        if missing is None:
            raise
        command = requested_command(argv)
        if command is not None and command not in CORE_COMMANDS:
            typer.echo(unavailable_message(command, missing), err=True)
            raise SystemExit(1) from None
        core_app()(args=argv, prog_name=PROG_NAME)
        return
    full.app(args=argv, prog_name=PROG_NAME)
