"""Regressions for the product-completion review residuals R-1 and R-2 (2026-08-08).

R-1: with ``TRAFFICTWIN_WORKSPACE_PATH`` pointing at an invalid workspace, Guided Demo
must fall back to the in-browser demo workspace exactly as Home does.
R-2: ``inspect_demo_workspace`` reports a missing or corrupt workspace by its reason code.
R-3 (legacy Home calling ``workspace_status`` directly) is accepted as-is by that review.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.demo.workspace import initialise_workspace
from traffictwin.ui.demo_workspace_service import inspect_demo_workspace
from traffictwin.ui.state import default_session_state

TIMEOUT = 60


@pytest.fixture(autouse=True)
def _isolate_traffictwin_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "TRAFFICTWIN_WORKSPACE_PATH",
        "TRAFFICTWIN_REGISTRY_PATH",
        "TRAFFICTWIN_TOS_DATA_PATH",
        "TRAFFICTWIN_FIXTURE_PATH",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def demo_workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    workspace = tmp_path_factory.mktemp("regression") / "demo"
    initialise_workspace(workspace, starter=True)
    return workspace


def _track_status() -> None:
    from pathlib import Path

    import streamlit as st

    from traffictwin.ui.guided import DemoTrack
    from traffictwin.ui.pages.guided_demo import _render_track_status
    from traffictwin.ui.state import UiConfig

    configured = st.session_state["_test_configured_workspace"]
    config = UiConfig(workspace_path=Path(configured) if configured else None)
    _render_track_status(config, DemoTrack.STANDALONE)


def _guided_status(configured: Path | None, session_workspace: Path | None) -> AppTest:
    app = AppTest.from_function(_track_status, default_timeout=TIMEOUT)
    app.session_state["_test_configured_workspace"] = str(configured) if configured else ""
    if session_workspace is not None:
        app.session_state["_active_demo_workspace_path"] = str(session_workspace)
    app.run()
    assert not app.exception
    return app


def _markdown(app: AppTest) -> str:
    return "\n".join(str(item.value) for item in app.markdown)


def test_guided_demo_falls_back_to_session_workspace_when_configured_one_is_invalid(
    tmp_path: Path, demo_workspace: Path
) -> None:
    invalid = tmp_path / "not-a-workspace"
    invalid.mkdir()
    (invalid / "notes.txt").write_text("not a workspace", encoding="utf-8")

    app = _guided_status(invalid, demo_workspace)
    assert "**Workspace:** Ready" in _markdown(app)
    assert "**Scenarios:** 0 " not in _markdown(app)

    # Without the in-browser workspace the invalid configuration stays unavailable.
    missing = _guided_status(invalid, None)
    assert any("No standalone workspace" in str(w.value) for w in missing.warning)


def test_home_and_guided_demo_agree_on_the_effective_workspace(
    tmp_path: Path, demo_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    invalid = tmp_path / "invalid-env-workspace"
    invalid.mkdir()
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(invalid))

    home = AppTest.from_file("src/traffictwin/ui/app_pages/home.py", default_timeout=TIMEOUT)
    for key, value in deepcopy(default_session_state()).items():
        home.session_state[key] = value
    home.session_state["_v07_navigation_active"] = True
    home.session_state["_active_demo_workspace_path"] = str(demo_workspace)
    home.run()
    assert not home.exception
    assert "Create demo workspace" not in [button.label for button in home.button]

    guided = _guided_status(invalid, demo_workspace)
    assert "**Workspace:** Ready" in _markdown(guided)


def test_inspect_names_the_reason_for_missing_and_corrupt_workspaces(tmp_path: Path) -> None:
    missing = inspect_demo_workspace(tmp_path / "does-not-exist")
    assert (missing.status, missing.reason) == ("failed", "unexpected_error")
    assert not missing.workspace_valid

    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / "workspace.yaml").write_text("not: [valid", encoding="utf-8")
    broken = inspect_demo_workspace(corrupt)
    assert (broken.status, broken.reason) == ("failed", "unexpected_error")
    assert not broken.workspace_valid
    assert "manifest" in broken.message.lower()
