"""Opt-in, data-only downloads of selected public SUMO inputs."""

from __future__ import annotations

import hashlib
import json
from contextlib import ExitStack, closing
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from typing import Annotated, BinaryIO

import typer

_HOST = "raw.githubusercontent.com"
_SCOPE = "Selected third-party simulation inputs. No TrafficTwin calibration or ground truth."


@dataclass(frozen=True)
class Blob:
    path: str
    size: int
    git_sha1: str


@dataclass(frozen=True)
class Source:
    title: str
    repository: str
    revision: str
    licence: str
    files: tuple[Blob, ...]

    @property
    def licence_url(self) -> str:
        return f"https://github.com/{self.repository}/blob/{self.revision}/{self.files[0].path}"


# Each selection starts with its repository licence. Paths and IDs come from
# the Git tree at the given revision, never from a download response.
_SOURCES = {
    "lust": Source(
        "LuST",
        "lcodeca/LuSTScenario",
        "5edb7ecb9ad196c39172b6eb95d19ed789f4b1a6",
        "MIT",
        (
            Blob("LICENSE.md", 1134, "6619bb029a85064aef765ec09b1c9cbe2c5bbf85"),
            Blob(
                "scenario/DUARoutes/local.0.rou.xml",
                41213776,
                "2efcc5adff59e4ebaf3c27951d40a1be71ffbaf4",
            ),
            Blob("scenario/lust.net.xml", 10940662, "c507ce16eb340bede88ac0c8e74c19519e09409f"),
            Blob("scenario/vtypes.add.xml", 1707, "3a859fe8cb2a99b24dfe4a638275bdaedfe6568b"),
        ),
    ),
    "most": Source(
        "MoST",
        "lcodeca/MoSTScenario",
        "b29b2f65f1096a9c69a601ec62a724815cb4a43f",
        "GPL-3.0",
        (
            Blob("LICENSE.md", 35146, "20d40b6bceca3a6c0237d7455ebf1820aeff3680"),
            Blob(
                "scenario/in/add/basic.vType.xml", 4846, "d9aebbde5cfeb8dbee6203d6c5fdf3b1f4666a21"
            ),
            Blob(
                "scenario/in/add/most.parking.add.xml",
                137058,
                "ab18f91add70ce481e196b125c62003e212e4daf",
            ),
            Blob("scenario/in/most.net.xml", 13898821, "6ffae75cfe63992c04a6395fbbe86cc39166140c"),
            Blob(
                "scenario/in/route/most.commercial.rou.xml",
                2028711,
                "8395d7c3b4239b1d0c0ab7fb53ee1d1e6f5627a1",
            ),
        ),
    ),
    "intas": Source(
        "InTAS",
        "silaslobo/InTAS",
        "0f7951ba01dda8483f0a852f2c3e4ff0d8a1c0ee",
        "GPL-3.0",
        (
            Blob("LICENSE", 35149, "f288702d2fa16d3cdf0035b15a9fcbc552cd88e7"),
            Blob(
                "scenario/ingolstadt.net.xml", 16774082, "e197631b94769777d0e3e62de972ee16fde64aa3"
            ),
            Blob(
                "scenario/routes/InTAS_001.rou.xml",
                36439301,
                "b3cdf76254c4b13b7fe04ad881e416c5010314b8",
            ),
        ),
    ),
    "dlr": Source(
        "DLR Bologna Acosta",
        "DLR-TS/sumo-scenarios",
        "79d2e1837a9683617393c69aaf754c6bc812e3f8",
        "EPL-2.0",
        (
            Blob("LICENSE", 14199, "d3087e4c54047062ddcc0b6ecd606711bb246ab8"),
            Blob(
                "bologna/acosta/acosta.rou.xml", 1728966, "1c22351ccac09feac59593aadc9f21b064580de6"
            ),
            Blob(
                "bologna/acosta/acosta_buslanes.net.xml",
                256993,
                "136434153cb9086a4dfa30b1141fc4c4f54d802f",
            ),
            Blob(
                "bologna/acosta/acosta_vtypes.add.xml",
                2896,
                "fa79f626175b1fbf96b3972a5f2a60e815086574",
            ),
        ),
    ),
}


def _download(source: Source, blob: Blob, stream: BinaryIO) -> dict[str, str | int]:
    path = f"/{source.repository}/{source.revision}/{blob.path}"
    # Match the Git object ID, which hashes the object header as well as the bytes.
    git = hashlib.sha1(f"blob {blob.size}\0".encode(), usedforsecurity=False)
    sha256 = hashlib.sha256()
    remaining = blob.size
    with closing(HTTPSConnection(_HOST, timeout=30)) as connection:
        connection.request("GET", path)
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"{blob.path}: HTTP {response.status}")
            while chunk := response.read(min(65536, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError(f"{blob.path}: exceeds pinned size")
                git.update(chunk)
                sha256.update(chunk)
                stream.write(chunk)
    if remaining or git.hexdigest() != blob.git_sha1:
        raise ValueError(f"{blob.path}: content does not match pinned Git blob")
    return {
        "filename": Path(blob.path).name,
        "url": f"https://{_HOST}{path}",
        "bytes": blob.size,
        "git_blob_sha1": blob.git_sha1,
        "sha256": sha256.hexdigest(),
    }


def _fetch(name: str, output: Path) -> None:
    if name not in _SOURCES:
        raise ValueError("Choose one of " + ", ".join(_SOURCES))
    source = _SOURCES[name]
    if not output.name or ".." in output.parts or any(p.is_symlink() for p in output.parents):
        raise ValueError("Choose a new directory without traversal or symlink parents")
    # Reserve the destination exclusively. Roll back only files we created,
    # including on Ctrl-C. The card is written last.
    with ExitStack() as rollback:
        output.mkdir(mode=0o700)
        rollback.callback(output.rmdir)
        files = []
        for blob in source.files:
            target = output / Path(blob.path).name
            with target.open("xb") as stream:
                rollback.callback(target.unlink, missing_ok=True)
                files.append(_download(source, blob, stream))
        card = {
            "source": name,
            "title": source.title,
            "repository": f"https://github.com/{source.repository}",
            "revision": source.revision,
            "licence": source.licence,
            "licence_url": source.licence_url,
            "scope": _SCOPE,
            "files": files,
        }
        receipt = output / "scenario-card.json"
        with receipt.open("x", encoding="utf-8", newline="\n") as handle:
            rollback.callback(receipt.unlink, missing_ok=True)
            json.dump(card, handle, indent=2, sort_keys=True)
            handle.write("\n")
        rollback.pop_all()


def register(app: typer.Typer) -> None:
    """Attach the city subcommands to the caller's CLI."""

    city = typer.Typer(no_args_is_help=True, help="Inspect or fetch public SUMO example inputs.")
    app.add_typer(city, name="city")

    @city.command("list")
    def list_sources() -> None:
        """Show pinned selections and repository licences offline."""
        typer.echo(_SCOPE)
        for name, source in _SOURCES.items():
            size = sum(blob.size for blob in source.files)
            typer.echo(
                f"{name}  {source.title}  {size} bytes  {source.licence}  {source.licence_url}"
            )

    @city.command("fetch")
    def fetch(
        source: Annotated[str, typer.Argument(help="ID from city list.")],
        output: Annotated[Path, typer.Option("--output", "-o", help="New directory.")],
    ) -> None:
        """Download verified files and a scenario card without running SUMO."""
        try:
            _fetch(source, output)
        except (ValueError, OSError, HTTPException) as exc:
            typer.echo(f"City fetch failed: {exc}", err=True)
            raise typer.Exit(1) from exc
        typer.echo(f"Verified {_SOURCES[source].title} inputs. See {output / 'scenario-card.json'}")
