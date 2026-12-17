"""Locate the public records for read-only tools independently of the working directory."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

_ARCHIVE = Path(__file__).with_name("manchester_records.zip")
_ARCHIVE_SHA256 = "8da801ea8343fd3ed709b7c4316d99d75014ae9e92524a45c803845c6a6948f2"


class ReferenceRecordsError(RuntimeError):
    """The reference data supplied with this installation cannot be read."""


def _checkout() -> Path | None:
    # In a source tree, keep the original service checks against the actual
    # files. A damaged record must not silently fall back to its bundled copy.
    source = Path(__file__).resolve().parents[2]
    root = source.parent
    if source.name == "src" and (root / "pyproject.toml").is_file() and (root / "docs").is_dir():
        return root
    return None


def _unpack_records(root: Path) -> None:
    try:
        payload = _ARCHIVE.read_bytes()
        if hashlib.sha256(payload).hexdigest() != _ARCHIVE_SHA256:
            raise ReferenceRecordsError("Studio reference records changed. Reinstall TrafficTwin.")
        # Only the pinned installation archive can reach this point. The original
        # readers also check source digests, content and evidence standing.
        with ZipFile(BytesIO(payload)) as archive:
            for name in archive.namelist():
                target = root / name
                if not target.resolve().is_relative_to(root.resolve() / "docs"):
                    raise ReferenceRecordsError("Invalid Studio reference path.")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))
    except (OSError, BadZipFile) as error:
        raise ReferenceRecordsError(
            "Cannot open the installed reference records. Check temporary storage and installation."
        ) from error


@contextmanager
def reference_root() -> Iterator[Path]:
    """Give an existing path-based reader a private tree for the duration of one read."""

    checkout = _checkout()
    if checkout is not None:
        yield checkout
        return
    try:
        storage = TemporaryDirectory(prefix="traffictwin-records-")
    except OSError as error:
        raise ReferenceRecordsError(
            "A temporary folder for reference records is unavailable."
        ) from error
    with storage as directory:
        root = Path(directory)
        _unpack_records(root)
        yield root
