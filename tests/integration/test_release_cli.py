from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from traffictwin.cli import app

runner = CliRunner()


def test_release_static_site_cli(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    initialise = runner.invoke(app, ["demo", "initialise", str(workspace)])
    assert initialise.exit_code == 0

    output = tmp_path / "public"
    result = runner.invoke(
        app,
        ["release", "stage-demo-site", str(workspace), "--output", str(output)],
    )

    assert result.exit_code == 0
    assert "synthetic: true" in result.stdout
    assert (output / "index.html").exists()


def test_release_status_lists_no_producer_deployment_mode() -> None:
    result = runner.invoke(app, ["release", "status", "--format", "json"])

    assert result.exit_code == 0, result.output
    modes = json.loads(result.stdout)["deployment_modes"]
    assert "public_tos_atlas" not in modes
    assert modes["live_data"] == "unsupported"
