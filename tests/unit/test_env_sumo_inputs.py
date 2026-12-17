"""Local SUMO input boundary and benchmark handoff."""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from traffictwin.env import sumo_inputs as inputs
from traffictwin.env.cli import run
from traffictwin.env.mobility import load_fcd
from traffictwin.env.model import MobilityTrace

SQUARE = (
    Path(__file__).resolve().parents[2]
    / "src/traffictwin/integration/sumo_execution/scenario_synthetic_square"
)
NET = SQUARE / "square.net.xml"
ROUTES = SQUARE / "square.rou.xml"
FCD = (
    '<fcd-export><timestep time="0"><vehicle id="v" x="-4" y="0"/></timestep>'
    '<timestep time="1"><vehicle id="v" x="9" y="2"/></timestep></fcd-export>'
)


def _fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    program = tmp_path / "sumo"
    program.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nimport sys, time\n{body}\n")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))


def _prepare(path: Path) -> None:
    inputs.prepare_sumo(NET, ROUTES, path, source="square", terms="test", duration=2)


def test_cli_to_benchmark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    _fake(
        tmp_path,
        monkeypatch,
        f"""
assert sys.argv[1:5] == ['--net-file','net.xml','--route-files','routes.xml']
assert sys.argv[5:13] == ['--seed','7','--begin','0','--end','2','--step-length','1']
assert 'http' not in Path('net.xml').read_text()
assert 'square_loop' in Path('routes.xml').read_text()
Path('raw.xml').write_text('<!--' + str(time.time()) + '-->' + {FCD!r})
""",
    )
    app = typer.Typer()
    app.command("run")(run)
    inputs.configure_cli(app)
    runner = CliRunner()
    for name in ("local trace", "another"):
        copied = tmp_path / f"--{name},;input.xml"
        shutil.copyfile(NET, copied)
        result = runner.invoke(
            app,
            [
                "prepare-sumo",
                "--net",
                str(copied),
                "--routes",
                str(ROUTES),
                "--output",
                name,
                "--source",
                "square",
                "--terms",
                "test",
                "--seed",
                "7",
                "--duration",
                "2",
                "--auto-rsus",
                "2",
            ],
        )
        assert result.exit_code == 0, result.output
        assert (Path(name) / "trace.xml").read_text() == FCD
        card = (Path(name) / "provenance.json").read_text()
        assert str(tmp_path) not in card
        assert card == Path("local trace/provenance.json").read_text()
        record = json.loads(card)
        assert record["net_sha256"] == hashlib.sha256(NET.read_bytes()).hexdigest()
        assert record["routes_sha256"] == hashlib.sha256(ROUTES.read_bytes()).hexdigest()
        assert record["fcd_sha256"] == hashlib.sha256(FCD.encode()).hexdigest()
        assert record["source"] == "square" and record["terms"] == "test"
        assert record["mobility_sha256"] == load_fcd(Path(name) / "trace.xml").fingerprint()
        if name == "local trace":
            args = shlex.split(result.output.splitlines()[-1])
            assert "--rsu=-4.0,0.0" in args
            bench = runner.invoke(app, [*args[2:], "--seeds", "1", "--no-bundles", "--rate", "5"])
            assert bench.exit_code == 0, bench.output
            assert Path("benchmark/benchmark.json").is_file()


@pytest.mark.parametrize(
    "xml",
    [
        "<configuration/>",
        "<routes>",
        "<routes><include href='secret'/></routes>",
        "<routes><vehicle file='x'/></routes>",
        "<routes><vehicle id='x'><param key='device.output' value='x'/></vehicle></routes>",
        "<routes><route edges='&#36;{HOME}'/></routes>",
        "<routes><x:include xmlns:x='http://www.w3.org/2001/XInclude'/></routes>",
        "<!DOCTYPE routes SYSTEM 'file:///secret'><routes/>",
        "<net><tlLogic><param key='file' value='x'/></tlLogic></net>",
        "<net><location projParameter='+init=/secret'/></net>",
        "<net><edge output='secret'/></net>",
    ],
)
def test_reject_before_launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, xml: str) -> None:
    marker = tmp_path / "ran"
    _fake(tmp_path, monkeypatch, f"Path({str(marker)!r}).touch()")
    path = tmp_path / "bad.xml"
    path.write_text(xml)
    net, routes = (path, ROUTES) if xml.startswith("<net") else (NET, path)
    with pytest.raises(ValueError):
        inputs.prepare_sumo(net, routes, tmp_path / "out", source="square", terms="test")
    assert not marker.exists() and not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("sys.exit(1)", "failed"),
        ("pass", "missing"),
        ("time.sleep(10)", "timed out"),
        ("Path('raw.xml').write_text('<fcd-export/>')", "time steps"),
        (f"Path('raw.xml').write_text({FCD.replace('-4', 'nan')!r})", "finite"),
        ("Path('raw.xml').write_text(" + repr(FCD.replace('time="1"', 'time="inf"')) + ")", "time"),
    ],
)
def test_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, error: str) -> None:
    _fake(tmp_path, monkeypatch, body)
    if "sleep" in body:
        monkeypatch.setattr(inputs, "_TIMEOUT", 0.1)
    with pytest.raises(ValueError, match=error):
        _prepare(tmp_path / "out")
    assert list(tmp_path.iterdir()) == [tmp_path / "sumo"]


def test_preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ValueError, match="PATH"):
        _prepare(tmp_path / "out")
    with pytest.raises(ValueError, match="new output"):
        _prepare(tmp_path)
    with pytest.raises(ValueError, match="duration"):
        inputs.prepare_sumo(NET, ROUTES, tmp_path / "out", source="a", terms="b", duration=1)
    with pytest.raises(ValueError, match="terms"):
        inputs.prepare_sumo(NET, ROUTES, tmp_path / "out", source="a", terms=" ")


def test_farthest_first() -> None:
    trace = MobilityTrace("test", 1, {"v": (0, 1, 2, 3)}, {"v": (0, 1, 9, 9)}, {"v": (0, 0, 0, 0)})
    assert [s.x_m for s in inputs.site_rsus(trace)] == [0, 9, 1]
    with pytest.raises(ValueError, match="roadside"):
        inputs.site_rsus(trace, 0)


def test_installed_sumo_square(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which("sumo") is None:
        monkeypatch.setenv("PATH", str(tmp_path))
        with pytest.raises(ValueError, match="install SUMO"):
            _prepare(tmp_path / "missing")
        return
    for name in ("first", "second"):
        _prepare(tmp_path / name)
        trace = load_fcd(tmp_path / name / "trace.xml")
        assert trace.times_us["synthetic_vehicle_0"] == (0, 1000000)
    for artifact in ("trace.xml", "provenance.json"):
        assert (tmp_path / "first" / artifact).read_bytes() == (
            tmp_path / "second" / artifact
        ).read_bytes()


VTYPES = '<additional><vType id="bus" accel="1" length="12"/><vType id="car"/></additional>'


def test_vehicle_types_staged_and_hashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    types = tmp_path / "types.add.xml"
    types.write_text(VTYPES)
    _fake(
        tmp_path,
        monkeypatch,
        f"""
if Path('vtypes.xml').exists():
    assert sys.argv[5:7] == ['--additional-files','vtypes.xml']
    assert Path('vtypes.xml').read_text().count('<vType') == 2
else:
    assert sys.argv[5] == '--seed' and '--additional-files' not in sys.argv
assert sys.argv[1:5] == ['--net-file','net.xml','--route-files','routes.xml']
Path('raw.xml').write_text({FCD!r})
""",
    )
    app = typer.Typer()
    app.command("run")(run)
    inputs.configure_cli(app)
    args = ["prepare-sumo", "--net", str(NET), "--routes", str(ROUTES), "--source", "s"]
    args += ["--terms", "t", "--duration", "2", "--vehicle-types", str(types)]
    result = CliRunner().invoke(app, [*args, "--output", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    record = json.loads((tmp_path / "out" / "provenance.json").read_text())
    assert record["vehicle_types_sha256"] == hashlib.sha256(VTYPES.encode()).hexdigest()
    assert record["schema"] == "traffictwin.sumo_inputs.v1"
    _prepare(tmp_path / "plain")
    assert "vehicle_types_sha256" not in (tmp_path / "plain" / "provenance.json").read_text()


@pytest.mark.parametrize(
    "xml",
    [
        "<routes><vType id='a'/></routes>",
        "<additional><vType id='a'/><vType id='a'/></additional>",
        "<additional><vType/></additional>",
        "<additional><vType id='a'><vType id='b'/></vType></additional>",
        "<additional><vType id='a'><param key='k' value='v'/></vType></additional>",
        "<additional><vTypeDistribution id='d'/></additional>",
        "<additional><route id='r' edges='e'/></additional>",
        "<additional><busStop id='b' lane='l'/></additional>",
        "<additional><include href='x'/></additional>",
        "<additional><vType id='a' file='x'/></additional>",
        "<additional><vType id='a' color='&#36;{HOME}'/></additional>",
        "<!DOCTYPE additional SYSTEM 'file:///secret'><additional/>",
        "<additional><vType id='a'>",
        "<additional><vType id='synthetic_car'/></additional>",
    ],
)
def test_vehicle_types_reject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, xml: str) -> None:
    marker = tmp_path / "ran"
    _fake(tmp_path, monkeypatch, f"Path({str(marker)!r}).touch()")
    path = tmp_path / "types.xml"
    path.write_text(xml)
    with pytest.raises(ValueError):
        inputs.prepare_sumo(
            NET, ROUTES, tmp_path / "out", source="s", terms="t", vehicle_types=path
        )
    with pytest.raises(ValueError, match="local XML"):
        inputs.prepare_sumo(
            NET, ROUTES, tmp_path / "out", source="s", terms="t", vehicle_types=tmp_path
        )
    assert not marker.exists() and not (tmp_path / "out").exists()
