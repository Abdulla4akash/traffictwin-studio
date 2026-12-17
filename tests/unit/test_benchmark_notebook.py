"""Run the checked-in tutorial with ordinary Python and no notebook server."""

import json
import subprocess
import sys
from pathlib import Path

NOTEBOOK = Path(__file__).resolve().parents[2] / "examples" / "first_benchmark.ipynb"


def test_first_benchmark_notebook(tmp_path: Path) -> None:
    notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    assert notebook["nbformat"] == 4
    cells = notebook["cells"]
    assert len({cell["id"] for cell in cells}) == len(cells)

    # Keep optional packages unavailable even when testing in a full development install.
    program = [
        """import sys
for package in ("streamlit", "pyarrow", "numpy", "plotly", "typer", "yaml", "gymnasium"):
    sys.modules[package] = None
"""
    ]
    for cell in cells:
        if cell["cell_type"] == "markdown":
            continue
        assert cell["cell_type"] == "code"
        assert cell["execution_count"] is None and cell["outputs"] == []
        source = "".join(cell["source"])
        compile(source, f"{NOTEBOOK.name}#{cell['id']}", "exec")
        program.append(source)

    program.append("""
assert reopened == report
assert not path.parent.exists()
assert report["evidence"] == "SIMULATED_EXPLORATORY"
assert report["seeds"] == [1, 2, 3, 4, 5]
assert reference["placement"] == "ingress" and trial["placement"] == "try-idle"
assert paired["status"] == "available" and paired["pairs"] == len(report["seeds"])
assert -1 <= low <= high <= 1
assert original.task == forwarded.task
assert original.target == original.ingress == forwarded.ingress
assert forwarded.target is not None and forwarded.target != forwarded.ingress
""")
    result = subprocess.run(  # noqa: S603 - only the repository's fixed tutorial
        [sys.executable, "-I", "-"],
        input="\n\n".join(program),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "95% paired bootstrap interval" in result.stdout
    assert not list(tmp_path.iterdir())
