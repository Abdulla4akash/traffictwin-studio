"""Run the no-browser interaction probe for the offline explorer script."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from traffictwin.demo.workspace import initialise_workspace
from traffictwin.release.deployment import stage_synthetic_demo_site

ROOT = Path(__file__).parents[2]
RELEASE = ROOT / "src/traffictwin/release"
PROBE = ROOT / "tests/js/studio_interactions.mjs"
NODE = shutil.which("node")


def test_explorer_script_has_no_unsafe_or_network_calls() -> None:
    script = (RELEASE / "demo.js").read_text(encoding="utf-8")
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "fetch(",
        "XMLHttpRequest",
        "location.href",
        "location.search",
        "eval(",
        "new Function",
        "sendBeacon",
    ):
        assert forbidden not in script, forbidden


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_explorer_interactions_without_a_browser(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    initialise_workspace(workspace, starter=True)
    site = tmp_path / "site"
    stage_synthetic_demo_site(workspace, site)
    index = (site / "index.html").read_text(encoding="utf-8")
    payload = json.loads(index.split('id="payload">', 1)[1].split("</script>", 1)[0])
    data = tmp_path / "payload.json"
    data.write_text(json.dumps(payload), encoding="utf-8")
    assert NODE is not None
    result = subprocess.run(  # noqa: S603 - resolved node path, fixed argv
        [NODE, str(PROBE), str(RELEASE / "demo.html"), str(RELEASE / "demo.js"), str(data)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not ok" not in result.stdout
