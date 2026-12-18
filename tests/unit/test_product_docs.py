"""The maintained first-visit guides must work in a fresh checkout."""

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import yaml
from typer.main import get_command

from traffictwin.cli import app
from traffictwin.release.metadata import current_release_metadata
from traffictwin.ui.source_links import REPOSITORY_URL, SOURCE_BASE

ROOT = Path(__file__).resolve().parents[2]
GUIDES = [
    "README.md",
    "CONTRIBUTING.md",
    "THIRD_PARTY_NOTICES.md",
    "docs/index.md",
    "docs/reference-index.md",
    "docs/reference/generated/command_index.md",
    "docs/cli_reference.md",
    "docs/api_reference.md",
    "docs/metrics_catalogue.md",
    "docs/developer_guide.md",
    "docs/release_guide.md",
    "docs/report_export.md",
    "docs/doctor.md",
    "docs/data_contract.md",
    "docs/security_and_privacy.md",
    "docs/limitations_and_future_work.md",
    "docs/demo_quickstart.md",
    "docs/full_product_guide.md",
    "docs/cross_rule_reasoning.md",
    "docs/demo_script.md",
    "docs/demo_checklist.md",
    "deploy/README.md",
    "docs/history/handoffs/README.md",
    "docs/standalone_demo.md",
    "docs/deployment.md",
    "docs/user_guide.md",
    "docs/queue_planner.md",
    "docs/urban_studies.md",
    "docs/siting_studies.md",
    "docs/integration/sumo_output_adapter.md",
    "docs/integration/sumo_controlled_execution.md",
    "docs/v07_usage.md",
    "docs/v07_navigation.md",
    "examples/README.md",
    "examples/standalone/README.md",
    "examples/demo/README.md",
]


def _headings(path: Path) -> set[str]:
    # GitHub removes punctuation but keeps the spaces around an ampersand.
    titles = re.findall(r"^#+ (.+)$", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
    return {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles}


@pytest.mark.parametrize("guide", GUIDES)
def test_guide_references_exist(guide: str) -> None:
    path = ROOT / guide
    links = re.findall(r"\]\(([^()\s]+)\)", path.read_text(encoding="utf-8"))
    assert links
    for link in links:
        parts = urlsplit(link)
        if parts.scheme or parts.netloc:
            continue
        target = (path.parent / unquote(parts.path)).resolve() if parts.path else path
        assert target.is_relative_to(ROOT) and target.exists(), link
        if parts.fragment and target.suffix.lower() == ".md":
            assert unquote(parts.fragment) in _headings(target), link


def test_studio_installation_citation_and_app_links_share_one_repository() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    citation = yaml.safe_load((ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    assert project["urls"]["Repository"] == citation["repository-code"] == REPOSITORY_URL
    assert project["urls"]["Issues"] == f"{REPOSITORY_URL}/issues"
    assert project["urls"]["Documentation"] == f"{SOURCE_BASE}docs/index.md"
    assert project["urls"]["Changelog"] == f"{SOURCE_BASE}CHANGELOG.md"
    source = f"traffictwin[studio] @ git+{REPOSITORY_URL}.git"
    launch = f'uvx --python 3.12 --from "{source}" traffictwin start'
    for path in ("README.md", "docs/demo_quickstart.md", "docs/full_product_guide.md"):
        instructions = (ROOT / path).read_text(encoding="utf-8")
        assert launch in instructions, path
        assert "uv run --locked --python 3.12 traffictwin start" in instructions, path
    explorer = (ROOT / "src/traffictwin/release/demo.html").read_text(encoding="utf-8")
    assert f'<code id="launch-command" tabindex="0">{launch}</code>' in explorer
    owner, repo = urlsplit(REPOSITORY_URL).path.strip("/").split("/")
    demo = f"https://{owner.lower()}.github.io/{repo}/"
    for path in (
        "README.md",
        "docs/index.md",
        "docs/demo_quickstart.md",
        "docs/full_product_guide.md",
        "docs/deployment.md",
        "examples/README.md",
        "deploy/README.md",
    ):
        assert f"]({demo})" in (ROOT / path).read_text(encoding="utf-8"), path
    issue = (ROOT / ".github/ISSUE_TEMPLATE/bug_report.md").read_text(encoding="utf-8")
    assert f"{REPOSITORY_URL}/tree/main/examples" in issue


def test_licence_is_stated_once_and_consistently() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    citation = yaml.safe_load((ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    licence = "Apache-2.0"
    assert citation["license"] == licence
    assert project["license"] == f"{licence} AND (EPL-2.0 OR GPL-2.0-or-later) AND OGL-UK-3.0"
    assert project["license"] in (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert current_release_metadata().licence_status == licence
    assert project["license-files"] == ["LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"]
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0, January 2004" in text
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "CITATION.cff" in notice and "THIRD_PARTY_NOTICES.md" in notice
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "](LICENSE)" in readme and "](CITATION.cff)" in readme
    assert "](THIRD_PARTY_NOTICES.md)" in readme
    about = (ROOT / "src/traffictwin/ui/pages/about.py").read_text(encoding="utf-8")
    assert licence in about
    # No current source file or linked guide may still say that the licence is undecided.
    stale = re.compile(
        r"not yet (?:been )?specified|licence remains unspecified|no licence file is present"
        r"|unspecified-repository-licence|no selected licence",
        re.IGNORECASE,
    )
    current = [*sorted((ROOT / "src/traffictwin").rglob("*.py")), ROOT / "Dockerfile"]
    current += [ROOT / "README.md", ROOT / "deploy/README.md", *(ROOT / name for name in GUIDES)]
    current += [
        ROOT / "docs/limitations_and_future_work.md",
        ROOT / "docs/integration/sumo_controlled_execution.md",
        ROOT / "docs/assumption-register.md",
        ROOT / "docs/open-questions.md",
    ]
    for path in current:
        assert not stale.search(path.read_text(encoding="utf-8")), path
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for name in project["license-files"]:
        assert f"!{name}" in ignore and name in dockerfile, name
    # Every excepted location named in the notices must still exist.
    exceptions = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    locations = re.findall(r"`((?:src|tests|docs)/[^`]+)`", exceptions)
    assert {
        "src/traffictwin/integration/manchester/boundary_data/",
        "tests/fixtures/sumo/square_public/",
        "tests/fixtures/manchester/dft/",
        "tests/fixtures/manchester/tfgm/",
        "tests/fixtures/manchester/webtris/",
        "docs/integration/evidence/",
        "src/traffictwin/resources/examples/sumo/tripinfo.xml",
    } <= set(locations)
    for location in locations:
        assert (ROOT / location).exists(), location


def test_streamlit_usage_statistics_are_off_in_checkout_and_installed_workbench() -> None:
    # The original ui/app.py command reads the checkout config. The installed
    # workbench must also be self-contained when launched from a different folder.
    for base in (ROOT, ROOT / "src/traffictwin/ui/workbench"):
        config = base / ".streamlit/config.toml"
        settings = tomllib.loads(config.read_text(encoding="utf-8"))
        assert settings["browser"]["gatherUsageStats"] is False, config


def test_python_example_matches_documented_output(capsys: pytest.CaptureFixture[str]) -> None:
    runpy.run_path(str(ROOT / "examples/first_comparison.py"), run_name="__main__")
    output = capsys.readouterr().out.strip()
    assert output and output in (ROOT / "examples/README.md").read_text(encoding="utf-8")


def test_public_command_tree_is_fully_documented() -> None:
    directory = ROOT / "docs/reference/generated"
    entries = json.loads((directory / "cli_help.json").read_text(encoding="utf-8"))["commands"]
    index = (directory / "command_index.md").read_text(encoding="utf-8")
    names = set()
    pending: list[tuple[str, object]] = [("traffictwin", get_command(app))]
    while pending:
        name, node = pending.pop()
        names.add(name)
        for key, child in getattr(node, "commands", {}).items():
            if not child.hidden:
                pending.append((f"{name} {key}", child))
    assert {entry["command"] for entry in entries} == names
    assert len(entries) == len(names)
    assert all(f"`{name}`" in index for name in names if name != "traffictwin")


def test_generated_help_matches_console_with_long_usage_line() -> None:
    reference = ROOT / "docs/reference/generated/cli_help.json"
    entries = json.loads(reference.read_text(encoding="utf-8"))["commands"]
    entry = next(e for e in entries if e["args"] == ["provenance", "difference-contributors"])
    env = dict(
        os.environ,
        COLUMNS="100",
        NO_COLOR="1",
        TERM="dumb",
        TERMINAL_WIDTH="100",
        _TYPER_FORCE_DISABLE_TERMINAL="1",
    )
    result = subprocess.run(  # noqa: S603 - fixed module and read-only help
        [sys.executable, "-m", "traffictwin", "provenance", "difference-contributors", "--help"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.stdout == entry["stdout"]
    assert result.stderr == entry["stderr"] == ""
