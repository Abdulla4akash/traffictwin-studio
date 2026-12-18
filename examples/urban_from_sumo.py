"""Convert a completed SUMO FCD file into the private CSV of the urban mobility import.

    PYTHONPATH=src python examples/urban_from_sumo.py --fcd prepared/trace.xml \
        --manifest manifest.json --output private/positions.csv \
        --net-offset-x-m -523412.25 --net-offset-y-m -5931250.00

``--fcd`` is a finished ``<fcd-export>`` file, such as ``trace.xml`` from ``traffictwin
bench prepare-sumo``. ``--manifest`` is a ``MobilityManifest`` JSON file that declares
``source_class`` ``"simulated"``. Nothing is simulated, downloaded or inferred here.

**Time.** ``wall_clock_start_utc`` is simulation second 0. Every ``timestep`` keeps its
own ``time`` in seconds, so a file whose first frame is at 300 starts five minutes later.

**Position.** For ``coordinates`` ``"xy"`` give both numbers of the network's
``<location netOffset="X,Y">`` unchanged, even when they are 0. The output is
``x_m = x - X`` and ``y_m = y - Y``, in metres of the projected CRS the network was built
in. For ``"lonlat"`` give ``--geo`` and no offset: the file must have been written with
``--fcd-output.geo``, so that ``x`` is longitude and ``y`` is latitude in degrees.

**You must verify the mode and the CRS.** No network is read, so nothing here can check
that the offsets, ``--geo`` or the manifest ``epsg`` describe this file. A network with
no projection (``projParameter="!"``) is an arbitrary local grid. Do not convert it:
subtracting an offset and declaring an EPSG code does not make it georeferenced.

**Output.** One CSV, readable by its owner only and never written over an existing file.
Vehicles are renamed ``veh-000001`` onwards in order of first appearance; the file still
holds every position and is private. It is checked with ``import_mobility`` before it is
written. Errors carry counts and timestep numbers only.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from xml.etree.ElementTree import ParseError  # noqa: S405 - the exception type only

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import iterparse
from pydantic import ValidationError

from traffictwin.env.study_plan import read_record
from traffictwin.urban import mobility
from traffictwin.urban.mobility import MobilityManifest, import_mobility

MAX_FCD_BYTES = 256_000_000
MAX_MANIFEST_BYTES = 1_000_000
MAX_INPUT_SAMPLES = mobility.MAX_INPUT_SAMPLES
MAX_OFFSET_M = 100_000_000
_LEVELS = ("fcd-export", "timestep", "vehicle")
_SECONDS = re.compile(r"[0-9]{1,7}(\.[0-9]{1,6})?")
_NUMBER = re.compile(r"-?[0-9]{1,9}(\.[0-9]{1,9})?")


def convert(
    fcd: bytes,
    manifest: MobilityManifest,
    *,
    net_offset_m: tuple[Decimal, Decimal] | None = None,
    geo: bool = False,
) -> bytes:
    """Return the private position CSV, or raise ``ValueError`` and return nothing."""

    if manifest.source_class != "simulated":
        raise ValueError('SUMO output needs a manifest with source_class "simulated"')
    if manifest.coordinates == "xy":
        if geo or net_offset_m is None:
            raise ValueError("coordinates xy needs both net offsets, even when 0, and no --geo")
        if not all(v.is_finite() and abs(v) <= MAX_OFFSET_M for v in net_offset_m):
            raise ValueError(f"a net offset must be within ±{MAX_OFFSET_M:,} metres")
        header, (dx, dy) = "vehicle_id,t_utc,x_m,y_m", net_offset_m
    elif not geo or net_offset_m is not None:
        raise ValueError("coordinates lonlat needs --geo and no net offset")
    else:
        header, dx, dy = "vehicle_id,t_utc,lon,lat", Decimal(0), Decimal(0)
    if not 0 < len(fcd) <= MAX_FCD_BYTES:
        raise ValueError(f"the FCD file must be 1 to {MAX_FCD_BYTES:,} bytes")
    start = datetime.strptime(manifest.wall_clock_start_utc, "%Y-%m-%dT%H:%M:%SZ")
    lines = [header]
    names: dict[str, str] = {}
    depth = frames = 0
    last_us = -1
    try:
        for event, node in iterparse(io.BytesIO(fcd), events=("start", "end"), forbid_dtd=True):
            if event == "start":
                if depth >= len(_LEVELS) or node.tag != _LEVELS[depth]:
                    raise ValueError("expected fcd-export > timestep > vehicle and nothing else")
                depth += 1
                continue
            depth -= 1
            if depth != 1:
                continue
            frames += 1
            time = node.get("time", "")
            time_us = int(Decimal(time) * 1_000_000) if _SECONDS.fullmatch(time) else -1
            if not last_us < time_us <= mobility.MAX_HORIZON_S * 1_000_000:
                raise ValueError(
                    f"timestep {frames} needs a time in plain seconds, later than the one "
                    f"before and at most {mobility.MAX_HORIZON_S // 86_400} days"
                )
            last_us = time_us
            stamp = (start + timedelta(microseconds=time_us)).isoformat() + "Z"
            seen: set[str] = set()
            for vehicle in node:
                identifier, x, y = (vehicle.get(key, "") for key in ("id", "x", "y"))
                if not identifier or identifier in seen:
                    raise ValueError(f"timestep {frames} has a vehicle with no id or a repeated id")
                if not (_NUMBER.fullmatch(x) and _NUMBER.fullmatch(y)):
                    raise ValueError(f"timestep {frames} has an x or y that is not a plain decimal")
                seen.add(identifier)
                name = names.setdefault(identifier, f"veh-{len(names) + 1:06d}")
                lines.append(f"{name},{stamp},{Decimal(x) - dx:f},{Decimal(y) - dy:f}")
            if len(lines) - 1 > MAX_INPUT_SAMPLES:
                raise ValueError(f"the FCD file has more than {MAX_INPUT_SAMPLES:,} positions")
            node.clear()
    except (ParseError, DefusedXmlException):
        raise ValueError("the FCD file is not complete XML free of DTDs and entities") from None
    except OverflowError:
        raise ValueError("wall_clock_start_utc plus the simulation time passes year 9999") from None
    if len(lines) == 1:
        raise ValueError("the FCD file holds no vehicle positions")
    raw = "\n".join([*lines, ""]).encode()
    import_mobility(raw, manifest)
    return raw


def read_manifest(raw: bytes) -> MobilityManifest:
    """Read a ``MobilityManifest`` with errors that never quote the file."""

    try:
        return read_record(MobilityManifest, raw)
    except ValidationError as exc:
        problem = exc.errors(include_url=False, include_input=False)[0]
        fields = ".".join(str(k) for k in problem["loc"] if k in MobilityManifest.model_fields)
        raise ValueError(f"check manifest {fields or 'fields'}: {problem['msg']}") from None
    except ValueError as exc:
        raise ValueError(f"the manifest is not readable JSON ({type(exc).__name__})") from None


class _Once(argparse.Action):
    """Store a value, or ``True`` for a bare flag, and refuse a repeated flag."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest) is not None:
            parser.error(f"{option_string} was given more than once")
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def _metres(text: str) -> Decimal:
    if not _NUMBER.fullmatch(text):
        raise argparse.ArgumentTypeError("write metres as a plain decimal such as -523412.25")
    return Decimal(text)


def _read(path: Path, flag: str, limit: int) -> bytes:
    try:
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
    except OSError as exc:
        raise ValueError(f"cannot read {flag} ({type(exc).__name__})") from None
    if len(raw) > limit:
        raise ValueError(f"{flag} is larger than {limit:,} bytes")
    return raw


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0], allow_abbrev=False)
    for flag in ("--fcd", "--manifest", "--output"):
        parser.add_argument(flag, action=_Once, type=Path, required=True)
    for flag in ("--net-offset-x-m", "--net-offset-y-m"):
        parser.add_argument(flag, action=_Once, type=_metres, help="netOffset of the network")
    parser.add_argument("--geo", action=_Once, nargs=0, help="FCD written in lon and lat degrees")
    args = parser.parse_args(argv)
    x, y = args.net_offset_x_m, args.net_offset_y_m
    if (x is None) != (y is None):
        parser.error("give both --net-offset-x-m and --net-offset-y-m, even when one is 0")
    offset = None if x is None else (x, y)
    try:
        manifest = read_manifest(_read(args.manifest, "--manifest", MAX_MANIFEST_BYTES))
        fcd = _read(args.fcd, "--fcd", MAX_FCD_BYTES)
        raw = convert(fcd, manifest, net_offset_m=offset, geo=bool(args.geo))
        try:  # Exclusive creation: an existing file or link is never opened or replaced.
            handle = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as exc:
            raise ValueError(f"--output was not created ({type(exc).__name__})") from None
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
    except ValueError as exc:
        print(f"urban_from_sumo: {exc}", file=sys.stderr)
        return 1
    print(
        f"Wrote {len(raw.splitlines()) - 1:,} positions to a private CSV, checked by "
        "import_mobility. "
        f"Not checked: that this FCD really is in the declared mode and EPSG:{manifest.epsg}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
