"""Check a clean install of the TrafficTwin wheel without the `studio` extra.

Install the wheel alone into a fresh environment, then run this script with that
environment's interpreter from any directory:

    uv venv /tmp/tt-core
    uv pip install --python /tmp/tt-core/bin/python dist/traffictwin-*.whl
    /tmp/tt-core/bin/python scripts/check_core_install.py

For a local editable install, pass --editable to verify the checkout's install metadata.

It confirms that no Studio package is installed, that `traffictwin.env` and
`traffictwin bench run` work and write valid run bundles, and that other commands
explain how to add Studio instead of failing with a traceback.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from contextlib import chdir
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory

CHECKOUT = Path(__file__).resolve().parents[1]
STUDIO = ("httpx", "plotly", "pyarrow", "pydeck", "pyproj", "pypdf", "reportlab", "streamlit")


def run(*args: str, expect: int = 0) -> subprocess.CompletedProcess[str]:
    command = Path(sys.executable).with_name("traffictwin")
    result = subprocess.run(  # noqa: S603 - fixed argv from this script
        [str(command), *args], capture_output=True, text=True, check=False, timeout=600
    )
    assert result.returncode == expect, (args, result.returncode, result.stdout, result.stderr)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--editable", action="store_true", help="check this checkout installed editable"
    )
    args = parser.parse_args()
    present = [name for name in STUDIO if importlib.util.find_spec(name) is not None]
    assert not present, f"Studio packages are installed: {present}"

    import traffictwin
    import traffictwin.env
    from traffictwin.ingestion.bundle import validate_bundle

    package = Path(traffictwin.__file__).resolve()
    if args.editable:
        origin = json.loads(distribution("traffictwin").read_text("direct_url.json") or "{}")
        assert origin.get("dir_info", {}).get("editable") is True, "expected an editable install"
        assert origin.get("url") == CHECKOUT.as_uri(), "installed from a different checkout"
        assert package == CHECKOUT / "src/traffictwin/__init__.py", package
    else:
        assert not package.is_relative_to(CHECKOUT), (
            f"checking the checkout, not an install: {package}"
        )
    loaded = sorted(name for name in STUDIO if name in sys.modules)
    assert not loaded, f"importing the core loaded {loaded}"

    assert run("--version").stdout.strip() == f"TrafficTwin {traffictwin.__version__}"
    help_text = run("--help").stdout
    assert "bench" in help_text and "[studio]" in help_text, help_text
    assert "dlr" in run("city", "list").stdout
    assert "prepare-sumo" in run("bench", "--help").stdout
    refused = run("start", expect=1).stderr
    assert "[studio]" in refused and "Traceback" not in refused, refused

    with TemporaryDirectory(prefix="tt-core-") as directory, chdir(directory):
        output = Path(directory) / "result"
        run("bench", "run", "--output", str(output), "--seeds", "2")
        report = json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
        assert report["evidence"] == "SIMULATED_EXPLORATORY", report.get("evidence")
        bundles = sorted(path.parent for path in (output / "runs").rglob("manifest.yaml"))
        assert len(bundles) == 6, bundles
        for bundle in bundles:
            assert validate_bundle(bundle).report.may_import, bundle

    loaded = sorted(name for name in STUDIO if name in sys.modules)
    assert not loaded, f"checking bundles loaded {loaded}"
    print(f"Core install of TrafficTwin {traffictwin.__version__} checked without Studio.")


if __name__ == "__main__":
    main()
