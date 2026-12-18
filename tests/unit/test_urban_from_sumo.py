"""Contract tests for ``examples/urban_from_sumo.py`` on toy FCD strings.

Every input vehicle is named ``PLATE-…`` and every refusal is checked to carry no such
name, no coordinate and no file path.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pyproj")

from traffictwin.urban.mobility import MobilityManifest, import_mobility

SPEC = importlib.util.spec_from_file_location(
    "urban_from_sumo", Path(__file__).resolve().parents[2] / "examples/urban_from_sumo.py"
)
assert SPEC is not None and SPEC.loader is not None
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

BASE: dict[str, Any] = {
    "source_class": "simulated",
    "fleet_population": "toy vehicles of a toy network",
    "penetration": 1.0,
    "terms_reference": "first-party fixture, no licence needed",
    "wall_clock_start_utc": "2026-01-31T08:00:00Z",
    "gap_ceiling_s": 60,
    "speed_flag_mps": 40.0,
    "step_s": 1,
    "epsg": 27700,
    "coordinates": "xy",
}
OFFSET = (Decimal("-384000.25"), Decimal("-398000"))
ROOT = '<fcd-export xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'


def _fcd(*frames: tuple[str, str], root: str = ROOT) -> bytes:
    steps = "".join(f'<timestep time="{time}">{body}</timestep>' for time, body in frames)
    return f"<!-- header -->{root}{steps}</{root[1:].split()[0].rstrip('>')}>".encode()


def _veh(name: str, x: str, y: str) -> str:
    return f'<vehicle id="{name}" x="{x}" y="{y}" angle="90.00" speed="4.50" lane="e_0"/>'


def _manifest(**changes: object) -> MobilityManifest:
    return MobilityManifest.model_validate({**BASE, **changes})


# The first frame is five seconds after second 0 and vehicle B joins half a second late.
TOY = _fcd(
    ("5.00", _veh("PLATE-B", "4321.10", "7.50")),
    ("6.00", _veh("PLATE-A", "0.00", "0.00") + _veh("PLATE-B", "4326.10", "7.50")),
    ("6.50", _veh("PLATE-A", "-1.50", "2")),
)
EXPECTED = (
    "vehicle_id,t_utc,x_m,y_m\n"
    "veh-000001,2026-01-31T08:00:05Z,388321.35,398007.50\n"
    "veh-000002,2026-01-31T08:00:06Z,384000.25,398000.00\n"
    "veh-000001,2026-01-31T08:00:06Z,388326.35,398007.50\n"
    "veh-000002,2026-01-31T08:00:06.500000Z,383998.75,398002\n"
)


def _refused(
    match: str,
    fcd: bytes = TOY,
    manifest: MobilityManifest | None = None,
    *,
    net_offset_m: tuple[Decimal, Decimal] | None = OFFSET,
    geo: bool = False,
) -> None:
    with pytest.raises(ValueError, match=match) as caught:
        tool.convert(fcd, manifest or _manifest(), net_offset_m=net_offset_m, geo=geo)
    message = str(caught.value)
    assert "PLATE" not in message and "432" not in message and caught.value.__cause__ is None


def test_projected_fcd_keeps_simulation_time_and_subtracts_the_declared_offset() -> None:
    raw = tool.convert(TOY, _manifest(), net_offset_m=OFFSET)
    assert raw.decode() == EXPECTED and b"PLATE" not in raw
    item = import_mobility(raw, _manifest())
    assert item.qa["vehicles"] == 2 and item.qa["input_samples"] == 4
    # Time is not shifted to the first frame: the only grid positions are seconds 5 and 6.
    assert item.trace.times_us == {
        "span-000001": (5_000_000, 6_000_000),
        "span-000002": (6_000_000,),
    }
    assert item.trace.xs_m == {"span-000001": (388321.35, 388326.35), "span-000002": (384000.25,)}
    zero = tool.convert(TOY, _manifest(), net_offset_m=(Decimal(0), Decimal(0))).decode()
    assert zero.splitlines()[1] == "veh-000001,2026-01-31T08:00:05Z,4321.10,7.50"


def test_geographic_fcd_passes_degrees_through_only_with_the_geo_flag() -> None:
    lonlat = _manifest(coordinates="lonlat")
    fcd = _fcd(("0.00", _veh("PLATE-A", "-2.240000", "53.480000")))
    raw = tool.convert(fcd, lonlat, geo=True)
    assert raw.decode() == (
        "vehicle_id,t_utc,lon,lat\nveh-000001,2026-01-31T08:00:00Z,-2.240000,53.480000\n"
    )
    _refused("lonlat needs --geo", fcd, lonlat, net_offset_m=None)
    _refused("lonlat needs --geo", fcd, lonlat, geo=True)
    _refused("xy needs both net offsets", net_offset_m=None)
    _refused("xy needs both net offsets", geo=True)
    _refused("within", net_offset_m=(Decimal("NaN"), Decimal(0)))
    _refused('source_class "simulated"', manifest=_manifest(source_class="observed"))


@pytest.mark.parametrize(
    ("fcd", "match"),
    [
        (_fcd(("0", _veh("PLATE-A", "1", "2")), root="<net>"), "expected fcd-export"),
        (_fcd(("0", '<person id="PLATE-A" x="1" y="2"/>')), "expected fcd-export"),
        (_fcd(("0", '<vehicle id="PLATE-A" x="1" y="2"><param/></vehicle>')), "expected fcd"),
        (TOY.replace(b"<timestep", b"<vehicle", 1), "expected fcd-export"),
        (TOY[:-10], "not complete XML"),
        (b"", "1 to 256,000,000 bytes"),
        (b'<!DOCTYPE fcd-export SYSTEM "x">' + TOY, "DTDs and entities"),
        (b'<!DOCTYPE a [<!ENTITY e "4321">]>' + TOY, "DTDs and entities"),
        *(
            (_fcd(("1", ""), (time, _veh("PLATE-A", "4321", "2"))), "timestep 2 needs a time")
            for time in ("1", "0.5", "-3", "nan", "1e3", "00:00:02", "2.0000001", "2678401", "")
        ),
        (_fcd(("0", _veh("PLATE-A", "1", "2") * 2)), "timestep 1 has a vehicle with no id or a"),
        (_fcd(("0", _veh("", "1", "2"))), "no id"),
        (_fcd(("0", '<vehicle id="PLATE-A" x="4321"/>')), "x or y that is not a plain decimal"),
        *((_fcd(("0", _veh("PLATE-A", x, "2"))), "x or y") for x in ("nan", "inf", "1e3", " 1")),
        (_fcd(("0", ""), ("1", "")), "no vehicle positions"),
        (_fcd(("0", _veh("PLATE-A", "999999999", "4321"))), "1 samples have x_m or y_m outside"),
    ],
)
def test_malformed_or_unverifiable_fcd_is_refused_without_quoting_it(
    fcd: bytes, match: str
) -> None:
    _refused(match, fcd)


def test_sample_bound_and_manifest_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool, "MAX_INPUT_SAMPLES", 3)
    _refused("more than 3 positions")
    for raw, match in (
        (json.dumps({**BASE, "epsg": "PLATE"}), "check manifest epsg"),
        (json.dumps({**BASE, "PLATE": 1}), "check manifest fields"),
        ('{"PLATE": 1, "PLATE": 2}', "not readable JSON"),
    ):
        with pytest.raises(ValueError, match=match) as caught:
            tool.read_manifest(raw.encode())
        assert "PLATE" not in str(caught.value) and caught.value.__cause__ is None
    assert tool.read_manifest(json.dumps(BASE).encode()) == _manifest()


def test_command_writes_one_private_file_and_never_overwrites(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fcd, manifest, out = tmp_path / "trace.xml", tmp_path / "manifest.json", tmp_path / "out.csv"
    fcd.write_bytes(TOY)
    manifest.write_text(json.dumps(BASE))
    paths = ["--fcd", str(fcd), "--manifest", str(manifest), "--output", str(out)]
    good = [*paths, "--net-offset-x-m", "-384000.25", "--net-offset-y-m", "-398000"]

    def fails(argv: list[str], match: str, code: int = 2) -> None:
        if code == 1:
            assert tool.main(argv) == 1
        else:
            with pytest.raises(SystemExit) as stop:
                tool.main(argv)
            assert stop.value.code == 2
        captured = capsys.readouterr()
        assert match in captured.err and not captured.out
        assert "PLATE" not in captured.err and str(tmp_path) not in captured.err

    fails([*good, "--fcd", str(fcd)], "--fcd was given more than once")
    fails([*good, "--net-offset-y-m=0"], "--net-offset-y-m was given more than once")
    fails([*paths, "--geo", "--geo"], "--geo was given more than once")
    fails([*paths, "--net-offset-x-m", "0"], "give both")
    fails([*paths, "--net-offset-x-m", "nan", "--net-offset-y-m", "0"], "plain decimal")
    fails([*paths, "--net-offset-x", "0", "--net-offset-y-m", "0"], "unrecognized")
    fails(paths, "xy needs both net offsets", 1)
    fails([*paths, "--geo"], "xy needs both net offsets", 1)
    fails([*good[:1], str(tmp_path / "absent.xml"), *good[2:]], "cannot read --fcd", 1)
    fails([*good[:-1], "-99999999"], "outside", 1)
    assert not out.exists()

    previous = os.umask(0)  # The owner-only mode must not depend on the caller's umask.
    try:
        assert tool.main(good) == 0
    finally:
        os.umask(previous)
    assert out.read_text() == EXPECTED and stat.S_IMODE(out.stat().st_mode) == 0o600
    printed = capsys.readouterr().out
    assert "Wrote 4 positions" in printed and "EPSG:27700" in printed
    assert "PLATE" not in printed and str(tmp_path) not in printed
    out.write_text("kept")
    fails(good, "--output was not created (FileExistsError)", 1)
    assert out.read_text() == "kept" and sorted(p.name for p in tmp_path.iterdir()) == [
        "manifest.json",
        "out.csv",
        "trace.xml",
    ]
