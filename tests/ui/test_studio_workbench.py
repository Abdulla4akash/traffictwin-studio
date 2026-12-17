"""Scenario workbench: escaped identity, action priority, provenance access and offline styles."""

from __future__ import annotations

import re
import tomllib
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path

import pytest
from typer.testing import CliRunner

from traffictwin.cli import app
from traffictwin.demo.launcher import launch_workspace
from traffictwin.metrics.comparison import ComparisonReport
from traffictwin.ui.components.scenario_preview import comparison_table, identity_table
from traffictwin.ui.pages.home import workspace_context
from traffictwin.ui.services.examples import ExamplePair, example_pair

UI = Path(__file__).parents[2] / "src/traffictwin/ui"


@pytest.fixture(scope="module")
def starter(tmp_path_factory: pytest.TempPathFactory) -> Path:
    workspace = tmp_path_factory.mktemp("studio") / "<b>work & space</b>"
    result = CliRunner().invoke(app, ["start", str(workspace), "--prepare-only"])
    assert result.exit_code == 0, result.output
    return workspace


def test_comparison_table_escapes_label_and_keeps_missing_values() -> None:
    report = ComparisonReport(
        baseline_context={}, variation_context={}, generated_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    html = comparison_table(report, show_change=True, variation_label="<script>x</script>")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert html.count("Unavailable") == 12
    assert 'class="tt-key tt-key-baseline">Baseline' in html
    assert html.count('class="tt-var"') == 4
    # The original call shape keeps working for the Comparison page.
    assert "Change" not in comparison_table(report)


def test_identity_table_shows_full_ids_and_unrecorded_values(starter: Path) -> None:
    pair = example_pair(starter, "stressed_demand")
    assert isinstance(pair, ExamplePair)
    html = identity_table(pair)
    for context in (pair.comparison.baseline_context, pair.comparison.variation_context):
        assert f"<code>{context['run_id']}</code>" in html
        assert str(context["input_fingerprint"]) in html
    assert str(pair.variation.validation.fingerprint) in html
    # A missing checkpoint is shown as absent, never as a value.
    assert re.search(r"Checkpoint</th><td>Not recorded</td><td>Not recorded</td>", html)
    assert "Synthetic" in html
    # The workspace folder name contains markup; it must arrive escaped.
    assert "<b>" not in html and "&lt;b&gt;work &amp; space&lt;/b&gt;" in html


def test_workspace_context_escapes_paths() -> None:
    html = workspace_context(Path("work/<img src=x onerror=alert(1)>"), 1, 3)
    assert "<img" not in html and "&lt;img" in html
    assert "1 registered run<" in html and "3 comparisons" in html
    assert "Synthetic example workspace" in html


def test_styles_and_theme_are_scoped_offline_and_paired() -> None:
    css = (UI / "workspace.css").read_text(encoding="utf-8")
    assert not re.search(r"nth-(child|of-type|last)", css)
    assert "@import" not in css and "url(" not in css
    assert "display: none" not in css and "visibility: hidden" not in css
    config = tomllib.loads((UI / "workbench/.streamlit/config.toml").read_text(encoding="utf-8"))
    assert config["browser"]["gatherUsageStats"] is False
    assert config["client"]["showSidebarNavigation"] is False
    assert "http" not in str(config["theme"])
    light, dark = config["theme"]["light"], config["theme"]["dark"]
    assert set(light) == set(dark)
    assert set(light["sidebar"]) == set(dark["sidebar"])
    assert light["textColor"] == "#172b40" and light["primaryColor"] == "#006b64"


def test_workbench_actions_identity_and_provenance_route(
    starter: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in launch_workspace(starter, dry_run=True).environment.items():
        monkeypatch.setenv(key, value)
    at = vars(import_module("streamlit.testing.v1"))["AppTest"]
    ui = at.from_file("src/traffictwin/ui/workbench/app.py").run(timeout=40)
    assert not ui.exception
    assert ui.title[0].value == "Scenario workbench"
    assert ui.selectbox(key="tt_example").label == "Variation"
    actions = [button for button in ui.button if button.key.startswith("tt_preview_")]
    assert [button.label for button in actions] == [
        "Open comparison",
        "Replay variation",
        "Inspect variation",
        "Trace provenance",
    ]
    assert actions[0].proto.type == "primary"
    assert all(button.proto.type == "secondary" for button in actions[1:])
    assert ui.button(key="home_v07_whatif").proto.type == "secondary"
    bodies = " ".join(node.body for node in ui.get("html"))
    assert "&lt;b&gt;work &amp; space&lt;/b&gt;" in bodies and "<b>work" not in bodies
    assert "not Manchester observation" in bodies
    assert "Run identity, changed inputs and sources" in [e.label for e in ui.status]
    assert any(len(frame.value) == 9 for frame in ui.dataframe)
    captions = " ".join(str(item.value) for item in ui.caption)
    assert "Baseline: " in captions and "samples" in captions
    sidebar = [str(item.value) for item in ui.sidebar.caption]
    assert {"Workspace", "Analysis", "Explore"} <= set(sidebar)

    ui.selectbox(key="tt_example").select("partial_evidence").run(timeout=25)
    assert not ui.exception
    assert "Unavailable" in " ".join(node.body for node in ui.get("html"))
    # Previewing another example must not replace the working comparison.
    assert str(ui.session_state["selected_variation_run"]).endswith("stressed_demand")
    ui.button(key="tt_preview_PROVENANCE").click().run(timeout=25)
    assert not ui.exception
    chosen = str(starter / "bundles/partial_evidence")
    assert ui.session_state["selected_bundle_path"] == chosen
    assert ui.session_state["selected_variation_run"] == chosen
    assert str(ui.session_state["selected_baseline_run"]).endswith("baseline")
    assert ui.title[0].value == "Provenance Explorer"
