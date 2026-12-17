"""AppTests for the four additive read-only post-v1 Platform Console routes."""

from __future__ import annotations

import hashlib
from copy import deepcopy
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch

from traffictwin.platform.analytics_monitor import (
    AnalyticsOperationalPolicy,
    DataQualityReport,
    LocalQualityReportStore,
    QualityObservation,
)
from traffictwin.resources import studio
from traffictwin.ui.platform_console_services import ANALYTICS_REPORTS_RELATIVE
from traffictwin.ui.source_links import SOURCE_BASE
from traffictwin.ui.state import default_session_state, load_ui_config

REPO_ROOT = Path(__file__).resolve().parents[2]

_LABEL_KINDS = ("button", "checkbox", "selectbox", "multiselect", "text_input")


def _app(monkeypatch: MonkeyPatch, workspace: Path, script: str) -> Any:  # noqa: ANN401
    monkeypatch.setenv("TRAFFICTWIN_REGISTRY_PATH", str(workspace / "registry.sqlite"))
    monkeypatch.setenv("TRAFFICTWIN_WORKSPACE_PATH", str(workspace))
    app_test = vars(import_module("streamlit.testing.v1"))["AppTest"]
    app = app_test.from_file(f"src/traffictwin/ui/app_pages/{script}")
    for key, value in deepcopy(default_session_state(load_ui_config())).items():
        app.session_state[key] = value
    app.session_state["_v07_navigation_active"] = True
    return app


def _tables(app: Any) -> str:  # noqa: ANN401
    return " ".join(frame.value.to_csv(index=False) for frame in app.dataframe)


def _text(app: Any) -> str:  # noqa: ANN401
    collections = (
        app.title,
        app.subheader,
        app.markdown,
        app.caption,
        app.info,
        app.warning,
        app.success,
    )
    rendered = [str(item.value) for collection in collections for item in collection]
    rendered.extend(f"{item.label} {item.value}" for item in app.metric)
    rendered.extend(str(item.label) for item in app.expander)
    return " ".join(rendered)


def _assert_labels_unique(app: Any) -> None:  # noqa: ANN401
    for kind in _LABEL_KINDS:
        labels = [str(element.label).strip().lower() for element in getattr(app, kind)]
        assert all(labels)
        assert len(labels) == len(set(labels)), f"duplicate {kind} labels: {labels}"


def _snapshot(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _quality_report(*, unsafe_scope: str | None = None) -> DataQualityReport:
    policy = AnalyticsOperationalPolicy()
    return DataQualityReport(
        accepted=("safe-aggregate-001",),
        warned=(
            QualityObservation(
                rule="source_stale",
                rule_version="2.0",
                scope=unsafe_scope or "safe-aggregate-001",
                measured="35.0 minutes old >= 30-minute warning",
                severity="warning",
                source_sha256="a" * 64,
                support=15,
            ),
        ),
        refused=(
            QualityObservation(
                rule="session_overlap",
                rule_version="2.0",
                scope="safe-aggregate-002",
                measured="overlap retained as an operational refusal",
                severity="refusal",
                source_sha256="b" * 64,
            ),
        ),
        not_observed=("progression unavailable — no segments; not a zero",),
        informational=(
            QualityObservation(
                rule="session_completeness",
                rule_version="2.0",
                scope="safe-aggregate-001",
                measured="1.000 (15/15); missing=0",
                severity="info",
                source_sha256="a" * 64,
                support=15,
            ),
        ),
        standing_note=(
            "operational severity only, never scientific confidence; forecast-readiness is not "
            "forecast validity"
        ),
        generated_at_utc=datetime(2026, 8, 2, 12, 0, tzinfo=UTC),
        operational_policy_digest=policy.digest(),
        notification_surface=("local_dashboard", "local_report_receipt"),
        retention_policy="indefinite; no automatic deletion",
    )


def _publish_quality_report(workspace: Path, *, unsafe_scope: str | None = None) -> None:
    policy = AnalyticsOperationalPolicy()
    store = LocalQualityReportStore(workspace / ANALYTICS_REPORTS_RELATIVE)
    store.publish(_quality_report(unsafe_scope=unsafe_scope), policy)


def test_analytics_empty_state_is_explicit_and_writes_nothing(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    app = _app(monkeypatch, workspace, "platform_analytics.py").run(timeout=20)
    assert not app.exception
    rendered = _text(app)
    assert "Analytics Quality" in rendered
    assert "NOT SCIENTIFIC CONFIDENCE" in rendered
    assert "absent reports and observations are never displayed as zero" in rendered
    assert not workspace.exists()
    _assert_labels_unique(app)


def test_analytics_feed_renders_rules_support_digests_and_is_read_only(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    _publish_quality_report(workspace)
    before = _snapshot(workspace)
    app = _app(monkeypatch, workspace, "platform_analytics.py").run(timeout=20)
    assert not app.exception
    rendered = _text(app) + _tables(app)
    assert "Immutable report feed" in rendered
    assert "source_stale" in rendered
    assert "session_overlap" in rendered
    assert "support" in rendered
    assert "progression unavailable" in rendered
    assert "evidence" in rendered.lower()
    assert _snapshot(workspace) == before
    _assert_labels_unique(app)


def test_analytics_private_report_fails_closed_without_echoing_the_path(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    _publish_quality_report(workspace, unsafe_scope="/Users/private/source")
    app = _app(monkeypatch, workspace, "platform_analytics.py").run(timeout=20)
    assert not app.exception
    rendered = _text(app) + _tables(app)
    assert "Analytics quality unavailable" in rendered
    assert "/Users/private/source" not in rendered


def test_analytics_credential_token_fails_closed_without_echo(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    token = "-".join(("sk", "examplecredential123456789"))
    _publish_quality_report(workspace, unsafe_scope=token)
    app = _app(monkeypatch, workspace, "platform_analytics.py").run(timeout=30)
    assert not app.exception
    rendered = _text(app) + _tables(app)
    assert "PRIVATE_CONTENT_REFUSED" in rendered
    assert token not in rendered


@pytest.mark.parametrize(
    ("script", "title", "record"),
    (
        ("platform_evidence_matrix.py", "Evidence Matrix", "bods_schedule.json"),
        (
            "platform_observatory.py",
            "Mechanism Observatory",
            "manchester_map_match_policy_v11_20260725.json",
        ),
        ("platform_decision_safety.py", "Decision Safety", "bods_schedule.json"),
    ),
)
def test_installed_console(
    monkeypatch: MonkeyPatch, tmp_path: Path, script: str, title: str, record: str
) -> None:
    monkeypatch.setattr(studio, "_checkout", lambda: None)
    workspace = tmp_path / "workspace"
    app = _app(monkeypatch, workspace, script).run(timeout=30)
    assert not app.exception
    assert title in _text(app)
    assert app.dataframe
    assert any(
        SOURCE_BASE + "docs/" in item.value and record in item.value for item in app.markdown
    )
    assert not workspace.exists()
    _assert_labels_unique(app)


def test_matrix_selection_limits_links_and_rows(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path / "workspace", "platform_evidence_matrix.py").run(timeout=30)
    app.selectbox[0].select("collection plan").run(timeout=30)
    assert not app.exception
    assert "planned snapshots" in _tables(app)
    assert "map_match" not in _text(app)
    assert len(app.dataframe[0].value) == 1


def test_observatory_selection_retains_denominator(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path / "workspace", "platform_observatory.py").run(timeout=30)
    app.selectbox[0].select("owner_policy_accepted_candidate").run(timeout=30)
    assert not app.exception
    assert "131 of 305 sites" in _text(app)
    assert "NO CAUSAL DIAGNOSIS" in _text(app)
    assert "exact_reference_family_override" in _tables(app)


def test_decision_demo_exclusions_and_standing(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path / "workspace", "platform_decision_safety.py").run(timeout=30)
    assert not app.exception
    assert "Synthetic demonstration only" in _text(app)
    assert "8-slot blocks, 16-slot blocks" in _text(app)
    assert "SUPPORT_INSUFFICIENT" in _tables(app)
    assert "NO EXECUTION AUTHORITY" in _text(app)
    assert "No advisory" in _text(app)


def test_console_sources_have_no_mutation_or_external_call_surface() -> None:
    paths = (
        REPO_ROOT / "src" / "traffictwin" / "ui" / "platform_console_services.py",
        REPO_ROOT / "src" / "traffictwin" / "ui" / "pages" / "platform_analytics.py",
        REPO_ROOT / "src" / "traffictwin" / "ui" / "pages" / "platform_evidence_matrix.py",
        REPO_ROOT / "src" / "traffictwin" / "ui" / "pages" / "platform_observatory.py",
        REPO_ROOT / "src" / "traffictwin" / "ui" / "pages" / "platform_decision_safety.py",
    )
    source = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    for forbidden in (
        "subprocess",
        "urlopen",
        "requests.",
        "httpx.",
        ".write_text(",
        ".write_bytes(",
        "def run(",
        "def execute(",
        "def approve(",
        "def admit(",
    ):
        assert forbidden not in source
