"""AppTest coverage for the campaigns page."""

from __future__ import annotations

from copy import deepcopy
from importlib import import_module
from pathlib import Path
from typing import Any

from pytest import MonkeyPatch

from traffictwin.ui.campaigns_services import EXAMPLE
from traffictwin.ui.state import default_session_state, load_ui_config


def _app(monkeypatch: MonkeyPatch, tmp_path: Path) -> Any:  # noqa: ANN401 - AppTest is loaded dynamically
    monkeypatch.setenv("TRAFFICTWIN_REGISTRY_PATH", str(tmp_path / "registry.sqlite"))
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(tmp_path / "workspace"))
    app_test = vars(import_module("streamlit.testing.v1"))["AppTest"]
    app = app_test.from_file("src/traffictwin/ui/app_pages/campaigns.py")
    for key, value in deepcopy(default_session_state(load_ui_config())).items():
        app.session_state[key] = value
    app.session_state["_v07_navigation_active"] = True
    return app


def test_csv_page(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    app = _app(monkeypatch, tmp_path).run(timeout=25)
    assert not app.exception
    assert not app.dataframe
    app.text_area(key="campaigns_csv").set_value(EXAMPLE).run()
    assert not app.exception
    assert app.dataframe
    assert any("Synthetic example" in item.value for item in app.text)

    assert len(app.get("plotly_chart")) == 1
    assert any(m.label == "Output bytes" and m.value == "Unavailable" for m in app.metric)

    app.text_area(key="campaigns_csv").set_value(EXAMPLE + "bad").run()
    assert app.error
    assert not app.exception
    assert not app.dataframe
    assert not app.get("plotly_chart")
