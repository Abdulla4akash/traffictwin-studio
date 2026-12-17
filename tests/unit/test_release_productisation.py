from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from traffictwin.demo.workspace import initialise_workspace
from traffictwin.release.deployment import stage_synthetic_demo_site

FIXED_NOW = datetime(2026, 7, 18, 12, 0, tzinfo=UTC)


def test_static_demo_site_contains_only_precomputed_synthetic_outputs(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    initialise_workspace(workspace)

    first = stage_synthetic_demo_site(workspace, tmp_path / "site-a")
    second = stage_synthetic_demo_site(workspace, tmp_path / "site-b")

    assert first == second
    assert first.synthetic is True
    assert first.live_data is False
    assert first.external_integration is False
    assert len(first.scenarios) == 6
    html = (tmp_path / "site-a/index.html").read_text(encoding="utf-8")
    assert "Synthetic-only demonstration" in html
    assert "task.completion.rate" in html
    assert "/Users/" not in html
    assert "NaN" not in html
    assert "Infinity" not in html


def test_static_site_overwrite_requires_a_valid_marker(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    initialise_workspace(workspace)
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir()
    (unsafe / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(PermissionError, match="unmarked"):
        stage_synthetic_demo_site(workspace, unsafe, overwrite=True)
    assert (unsafe / "keep.txt").read_text(encoding="utf-8") == "keep"

    safe = tmp_path / "safe"
    stage_synthetic_demo_site(workspace, safe)
    stage_synthetic_demo_site(workspace, safe, overwrite=True)
    assert (safe / "site-manifest.json").exists()
