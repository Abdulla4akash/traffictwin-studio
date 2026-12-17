"""Offline tests for pinned city input downloads."""

import hashlib
import json
from dataclasses import asdict
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import typer
from typer.testing import CliRunner

from traffictwin.env import city_sources as city


@pytest.fixture
def app() -> typer.Typer:
    root = typer.Typer()
    city.register(root)
    return root


@pytest.fixture(autouse=True)
def https(monkeypatch: pytest.MonkeyPatch) -> Mock:
    factory = Mock(side_effect=AssertionError("unexpected network request"))
    monkeypatch.setattr(city, "HTTPSConnection", factory)
    return factory


def test_catalogue_pins_and_offline_list(app: typer.Typer) -> None:
    result = CliRunner().invoke(app, ["city", "list"])
    assert result.exit_code == 0
    # Snapshots include all revisions, repository names, licences, paths, sizes and blob IDs.
    pins = {
        "lust": "2cf719ab77010e950feb392d0a1e2f789eceb6b52929698c805b472664003bfa",
        "most": "0754fac28862d020f0205f8ab874813ed8b9aa1c4ff619b2845d76fc88686d37",
        "intas": "a6af404e678b4d115887fbcbb6953fe1a5e8fba91772a583a589653b9cb41409",
        "dlr": "f1715d822320e0c927379a231c02c0ac4235f393f1be4cb1d2c05c0f24f00e0a",
    }
    assert city._SOURCES.keys() == pins.keys()
    for name, source in city._SOURCES.items():
        data = json.dumps(asdict(source), sort_keys=True).encode()
        assert hashlib.sha256(data).hexdigest() == pins[name]
        assert source.licence_url in result.output
        assert source.licence in result.output
        assert source.files[0].path in {"LICENSE", "LICENSE.md"}
        names = {Path(blob.path).name for blob in source.files}
        assert len(names) == len(source.files)
        for suffix in (".net.xml", ".rou.xml"):
            assert any(n.endswith(suffix) for n in names)


class Response(BytesIO):
    def __init__(self, data: bytes, status: int = 200) -> None:
        super().__init__(data)
        self.status = status


_DATA = b"example" * 10000


def _blob(path: str, data: bytes) -> city.Blob:
    content = b"blob %d\0" % len(data) + data
    return city.Blob(path, len(data), hashlib.sha1(content, usedforsecurity=False).hexdigest())


@pytest.fixture
def sample(monkeypatch: pytest.MonkeyPatch, https: Mock) -> Mock:
    source = city.Source(
        "Fixture",
        "owner/sample",
        "a" * 40,
        "MIT",
        (
            _blob("LICENSE", b"terms"),
            _blob("nested/input.xml", _DATA),
        ),
    )
    monkeypatch.setitem(city._SOURCES, "fixture", source)
    https.side_effect = None
    connection = Mock()
    https.return_value = connection
    return connection


def test_verified_and_reproducible(
    app: typer.Typer, sample: Mock, https: Mock, tmp_path: Path
) -> None:
    cards = []
    for name in ("first", "second"):
        output = tmp_path / name
        sample.getresponse.side_effect = [Response(b"terms"), Response(_DATA)]
        result = CliRunner().invoke(app, ["city", "fetch", "fixture", "--output", str(output)])
        assert result.exit_code == 0, result.output
        assert (output / "input.xml").read_bytes() == _DATA
        assert (output / "LICENSE").read_bytes() == b"terms"
        cards.append((output / "scenario-card.json").read_bytes())
    assert cards[0] == cards[1]
    revision = "a" * 40
    base = f"/owner/sample/{revision}"
    assert https.call_args_list == [call("raw.githubusercontent.com", timeout=30)] * 4
    assert (
        sample.request.call_args_list
        == [call("GET", base + "/LICENSE"), call("GET", base + "/nested/input.xml")] * 2
    )
    card = json.loads(cards[0])
    assert card["repository"] == "https://github.com/owner/sample"
    assert card["revision"] == revision
    assert card["licence"] == "MIT"
    assert card["licence_url"] == f"https://github.com/owner/sample/blob/{revision}/LICENSE"
    assert "ground truth" in card["scope"]
    assert card["files"][1] == {
        "filename": "input.xml",
        "url": f"https://raw.githubusercontent.com{base}/nested/input.xml",
        "bytes": len(_DATA),
        "git_blob_sha1": _blob("nested/input.xml", _DATA).git_sha1,
        "sha256": hashlib.sha256(_DATA).hexdigest(),
    }


@pytest.mark.parametrize(
    "failure",
    [
        Response(_DATA[:-1]),
        Response(_DATA + b"x"),
        Response(b"x" * len(_DATA)),
        Response(_DATA, 302),
        Response(b"", 404),
        TimeoutError(),
        IncompleteRead(b"x"),
    ],
    ids=["short", "long", "corrupt", "redirect", "missing", "timeout", "incomplete"],
)
def test_failed_second_file_rolls_back(
    app: typer.Typer, sample: Mock, tmp_path: Path, failure: Response | BaseException
) -> None:
    sample.getresponse.side_effect = [Response(b"terms"), failure]
    result = CliRunner().invoke(app, ["city", "fetch", "fixture", "-o", str(tmp_path / "out")])
    assert result.exit_code == 1
    assert "City fetch failed" in result.output
    assert sample.request.call_count == 2
    assert sample.close.call_count == 2
    assert not list(tmp_path.iterdir())


def test_interrupted_transfer_rolls_back(sample: Mock, tmp_path: Path) -> None:
    sample.getresponse.side_effect = [Response(b"terms"), KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        city._fetch("fixture", tmp_path / "out")
    assert sample.close.call_count == 2
    assert not list(tmp_path.iterdir())


def test_refuse_unsafe_or_implicit_downloads(app: typer.Typer, https: Mock, tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    marker = existing / "LICENSE"
    marker.write_bytes(b"keep")
    link = tmp_path / "link"
    link.symlink_to(existing, target_is_directory=True)
    for args in (
        ["dlr"],
        ["https://example.org", "-o", str(tmp_path / "new")],
        ["dlr", "-o", str(existing)],
        ["dlr", "-o", str(marker)],
        ["dlr", "-o", str(link)],
        ["dlr", "-o", str(link / "out")],
        ["dlr", "-o", str(existing / ".." / "new")],
    ):
        result = CliRunner().invoke(app, ["city", "fetch", *args])
        assert result.exit_code in (1, 2)
        https.assert_not_called()
    assert marker.read_bytes() == b"keep"
    assert set(tmp_path.iterdir()) == {link, existing}
    assert list(existing.iterdir()) == [marker]
