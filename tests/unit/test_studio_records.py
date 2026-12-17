"""Installed public references match the repository and ignore working-folder lookalikes."""

from __future__ import annotations

import hashlib
from pathlib import Path
from zipfile import ZipFile

import pytest
from scripts.build_reference_records import ARCHIVE, PUBLIC_RECORDS, pack_records

from traffictwin.resources import studio
from traffictwin.ui.manchester_gate_d_services import load_manchester_gate_d_console

ROOT = Path(__file__).resolve().parents[2]


def test_public_installation_contains_only_the_explicit_reference_files() -> None:
    assert ARCHIVE == studio._ARCHIVE
    assert ARCHIVE.read_bytes() == pack_records(ROOT)
    assert hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() == studio._ARCHIVE_SHA256
    with ZipFile(ARCHIVE) as archive:
        assert archive.namelist() == sorted(set(PUBLIC_RECORDS))
        for name in archive.namelist():
            assert name.startswith("docs/")
            assert (ROOT / name).resolve().is_relative_to(ROOT / "docs")
            assert archive.read(name) == (ROOT / name).read_bytes()


def test_checkout_and_installation_use_their_own_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    mock = tmp_path / PUBLIC_RECORDS[0]
    mock.parent.mkdir(parents=True)
    mock.write_text("An unrelated file with the same name.")
    with studio.reference_root() as source:
        assert source == ROOT
        expected = load_manchester_gate_d_console(source)

    monkeypatch.setattr(studio, "_checkout", lambda: None)
    with studio.reference_root() as installed:
        assert installed != ROOT
        assert installed != tmp_path
        assert load_manchester_gate_d_console(installed) == expected
        assert all((installed / k).read_bytes() == (ROOT / k).read_bytes() for k in PUBLIC_RECORDS)
    assert not installed.exists()
    assert mock.read_text() == "An unrelated file with the same name."


def test_missing_or_tampered_installation_cannot_read_an_alternative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(studio, "_checkout", lambda: None)
    archive = tmp_path / "records.zip"
    monkeypatch.setattr(studio, "_ARCHIVE", archive)
    with (
        pytest.raises(studio.ReferenceRecordsError, match="installed reference"),
        studio.reference_root(),
    ):
        pytest.fail("Read a missing archive")
    with ZipFile(archive, "w") as broken:
        broken.writestr("../should-not-exist", b"surprise")
    with pytest.raises(studio.ReferenceRecordsError, match="changed"), studio.reference_root():
        pytest.fail("Read a modified archive")
    monkeypatch.setattr(studio, "_ARCHIVE_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    with pytest.raises(studio.ReferenceRecordsError, match="Invalid Studio reference"):
        studio._unpack_records(tmp_path / "stage")
    assert not (tmp_path / "should-not-exist").exists()


def test_temporary_directory_failure_explains_the_record_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(*, prefix: str) -> None:
        raise OSError("blocked")

    monkeypatch.setattr(studio, "_checkout", lambda: None)
    monkeypatch.setattr(studio, "TemporaryDirectory", unavailable)
    with (
        pytest.raises(studio.ReferenceRecordsError, match="temporary folder"),
        studio.reference_root(),
    ):
        pytest.fail("Missing temporary storage should be visible")
