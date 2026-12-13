"""Import pages can inspect evidence without mutating a proposed destination."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from copy import deepcopy
from importlib import import_module
from pathlib import Path

import pytest
from tests.tos_helpers import write_tos_package

from traffictwin.storage.migrations import (
    RegistryMigrationState,
    RegistrySchemaIntegrityError,
    migrate_registry,
    registry_read_snapshot,
)
from traffictwin.storage.registry import Registry
from traffictwin.ui.labels import UiPage
from traffictwin.ui.navigation_v07 import page_script_for
from traffictwin.ui.services import (
    ServiceError,
    import_bundle_batch_for_ui,
    import_bundle_streaming_for_ui,
    import_sumo_for_ui,
    import_tos_for_ui,
    inspect_tos_for_ui,
    safe_import_bundle_for_ui,
    validate_sumo_for_ui,
)
from traffictwin.ui.services.registry import RegistryDestination, registry_destination_for_ui
from traffictwin.ui.state import default_session_state, load_ui_config

BUNDLE = Path("tests/fixtures/bundles/baseline_valid")


@pytest.mark.parametrize("version", [None, 1, 2, 4, 5])
def test_listing_imports_never_creates_or_upgrades_the_registry(
    tmp_path: Path, version: int | None
) -> None:
    path = tmp_path / "résultats #1 %.sqlite"
    registry = Registry(path)
    assert registry.list_bundle_import_records() == []
    assert not path.exists()
    if version is not None:
        migrate_registry(path, target_version=version)
    else:
        path.touch()
    original = path.read_bytes()
    destination = registry_destination_for_ui(str(path))
    assert isinstance(destination, RegistryDestination)
    if version in (1, 2, 4):
        assert "upgrade" in (destination.notice or "")
    assert registry.list_bundle_import_records() == []
    with registry_read_snapshot(path) as (reader, _), pytest.raises(sqlite3.OperationalError):
        reader.execute("CREATE TABLE unexpected (name TEXT)")
    assert path.read_bytes() == original
    assert sorted(tmp_path.iterdir()) == [path]


def test_registry_validation_preserves_unknown_files_and_handles_write_errors(
    tmp_path: Path,
) -> None:
    invalid = tmp_path / "invalid.sqlite"
    with closing(sqlite3.connect(invalid)) as db:
        db.execute("CREATE TABLE unrelated (a TEXT)")
    original = invalid.read_bytes()
    for raw in ("", "  ", str(tmp_path), str(invalid), str(invalid / "child"), "x\x00y"):
        assert isinstance(registry_destination_for_ui(raw), ServiceError)
    with pytest.raises(RegistrySchemaIntegrityError):
        Registry(invalid).list_bundle_import_records()
    # Also cover changes to a destination after it passed the form's initial checks.
    source = Path("tests/fixtures/sumo/square_public")
    analysis = validate_sumo_for_ui(source)
    assert not isinstance(analysis, ServiceError)
    assert isinstance(import_sumo_for_ui(source, invalid, analysis), ServiceError)
    assert isinstance(safe_import_bundle_for_ui(BUNDLE, invalid), ServiceError)
    streamed = import_bundle_streaming_for_ui(BUNDLE, invalid, chunk_rows=12)
    assert isinstance(streamed, ServiceError)
    batch = import_bundle_batch_for_ui([str(BUNDLE)], invalid)
    assert batch.failed_count == 1 and batch.created_count == 0
    assert invalid.read_bytes() == original


def test_sumo_import_preserves_existing_trip_metrics_on_repeat(tmp_path: Path) -> None:
    app_test = vars(import_module("streamlit.testing.v1"))["AppTest"]
    app = app_test.from_file(f"src/traffictwin/ui/{page_script_for(UiPage.SUMO_IMPORT)}")
    for key, value in deepcopy(default_session_state(load_ui_config())).items():
        app.session_state[key] = value
    app.session_state["_v07_navigation_active"] = True
    previous = tmp_path / "previous.sqlite"
    Registry(previous).initialize()
    app.session_state["active_registry_path"] = str(previous)
    app.run(timeout=25)
    assert not app.exception
    destination = tmp_path / "view #1.sqlite"
    destination.touch()
    app.text_input(key="sumo_registry_path").set_value(str(destination)).run(timeout=25)
    assert not app.exception
    assert app.session_state["active_registry_path"] == str(previous)
    assert destination.read_bytes() == b""
    for first in (True, False):
        button = next(b for b in app.button if b.label == "Import SUMO Results")
        assert not button.disabled
        button.click().run(timeout=25)
        assert not app.exception and not app.error
        assert app.session_state["active_registry_path"] == str(destination)
        with registry_read_snapshot(destination) as (reader, status):
            assert status.state is RegistryMigrationState.CURRENT
            assert reader.execute("SELECT COUNT(*) FROM bundle_imports").fetchone()[0] == 1
            stored = reader.execute("SELECT * FROM metric_collections").fetchall()
            assert len(stored) == 1
            if first:
                original = tuple(stored[0])
                assert any("saved its trip metrics" in m.value for m in app.success)
            else:
                assert tuple(stored[0]) == original
                assert any("Existing metrics are unchanged" in m.value for m in app.info)
    assert not Registry(previous).list_bundle_import_records()


@pytest.mark.parametrize(
    ("page", "field", "button_label"),
    [
        (UiPage.SUMO_IMPORT, "sumo_registry_path", "Import SUMO Results"),
        (UiPage.BUNDLE_IMPORT, "bundle_registry_path", "Import Accepted Bundle"),
        (UiPage.TOS_DATA, "tos_registry_path", "Import Evaluation Summaries"),
    ],
)
def test_invalid_destination_preserves_selection_and_disables_only_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page: UiPage, field: str, button_label: str
) -> None:
    if page is UiPage.TOS_DATA:
        package = write_tos_package(tmp_path / "tos")
        monkeypatch.setenv("TRAFFICTWIN_TOS_DATA_PATH", str(package))
    app_test = vars(import_module("streamlit.testing.v1"))["AppTest"]
    app = app_test.from_file(f"src/traffictwin/ui/{page_script_for(page)}")
    for key, value in deepcopy(default_session_state(load_ui_config())).items():
        app.session_state[key] = value
    app.session_state["_v07_navigation_active"] = True
    app.session_state["selected_bundle_path"] = str(BUNDLE)
    active = tmp_path / "existing.sqlite"
    Registry(active).initialize()
    app.session_state["active_registry_path"] = str(active)
    app.run(timeout=30)
    assert not app.exception
    if page is UiPage.TOS_DATA:
        next(b for b in app.button if b.label == "Inspect Package").click().run(timeout=30)
        assert not app.exception
    invalid = tmp_path / "notes.txt"
    invalid.write_text("notes", encoding="utf-8")
    app.text_input(key=field).set_value(str(invalid)).run(timeout=30)
    assert not app.exception
    assert app.session_state["active_registry_path"] == str(active)
    assert any("Cannot read this registry" in item.value for item in app.warning)
    assert next(b for b in app.button if b.label == button_label).disabled
    assert invalid.read_bytes() == b"notes"
    if page is UiPage.SUMO_IMPORT:
        assert any(item.label == "Canonical trips" and item.value == "127" for item in app.metric)
    if page is UiPage.BUNDLE_IMPORT:
        assert next(b for b in app.button if b.label == "Import Accepted Batch").disabled
        assert not next(b for b in app.button if b.label == "Validate Batch").disabled
        app.toggle[0].set_value(True).run(timeout=30)
        assert next(b for b in app.button if b.label == "Stream Validate & Import").disabled
        assert not next(b for b in app.button if b.label == "Stream Validate").disabled
    new = tmp_path / "new folder" / "new registry.sqlite"
    app.text_input(key=field).set_value(str(new)).run(timeout=30)
    assert not app.exception
    assert not new.parent.exists()
    assert app.session_state["active_registry_path"] == str(active)

    if page is UiPage.TOS_DATA:
        directory = next(t for t in app.text_input if t.label == "TOS Data package directory")
        directory.set_value(str(tmp_path / "other")).run(timeout=30)
        assert not app.exception
        assert not any(b.label == button_label for b in app.button)
        assert not any(m.label == "Evaluation runs" for m in app.metric)
    if page is UiPage.BUNDLE_IMPORT:
        next(b for b in app.button if b.label == "Stream Validate & Import").click().run(timeout=30)
        assert not app.exception and new.is_file()
        assert app.session_state["active_registry_path"] == str(new)
        assert any("Imported the bundle metadata" in i.value for i in app.success)
        app.text_area(key="bundle_batch_inputs").set_value(str(BUNDLE)).run(timeout=30)
        next(b for b in app.button if b.label == "Import Accepted Batch").click().run(timeout=30)
        assert not app.exception
        assert app.session_state["bundle_batch_summary"].idempotent_count == 1
        assert app.session_state["streaming_bundle_result"].registry.created
        other = tmp_path / "other.sqlite"
        app.text_input(key=field).set_value(str(other)).run(timeout=30)
        assert not app.exception and not other.exists()
        assert "streaming_bundle_result" not in app.session_state
        assert "bundle_batch_summary" not in app.session_state
        assert not any("Imported the bundle metadata" in i.value for i in app.success)
        assert not any(i.value == "Per-bundle outcomes" for i in app.subheader)


def test_tos_import_rechecks_summary_files_before_writing(tmp_path: Path) -> None:
    package = write_tos_package(tmp_path / "simulation")
    view = inspect_tos_for_ui(package)
    assert not isinstance(view, ServiceError) and view.report.may_import_summaries
    with (package / "evals/eval_results_master.csv").open("ab") as f:
        f.write(b"\n")
    destination = tmp_path / "other.sqlite"
    result = import_tos_for_ui(package, destination, view.report)
    assert isinstance(result, ServiceError) and "changed" in result.message
    assert not destination.exists()
