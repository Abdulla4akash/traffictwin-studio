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
        "<routes><vType id='a' emissionClass='zero'/></routes>",
        "<routes><vType id='a' lcCooperative='0.0'/></routes>",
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
# Synthetic shape of a routes-rooted type file: distributions of leaf vTypes and a flat vType.
GROUPED = (
    '<routes xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xsi:noNamespaceSchemaLocation="http://sumo.dlr.de/xsd/routes_file.xsd">'
    '<vTypeDistribution id="mix"><vType id="m1" probability="0.7" emissionClass="HBEFA2/P_7_7"'
    ' lcCooperative="0.0"/><vType id="m2" probability="0.3" emissionClass="HBEFA3/PC_G_EU4"/>'
    '</vTypeDistribution><vTypeDistribution id="mix2"><vType id="n1" lcCooperative="-1"/>'
    '<vType id="n2" emissionClass="zero"/></vTypeDistribution>'
    '<vType id="flat" accel="2" emissionClass="Energy/unknown" lcCooperative=".5"/></routes>'
)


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


def test_suggested_benchmark_names_the_prepared_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Different synthetic traces with and without a type file, so a mix-up cannot pass.
    typed = FCD.replace('x="9"', 'x="7"')
    types = tmp_path / "types.add.xml"
    types.write_text(VTYPES)
    _fake(
        tmp_path,
        monkeypatch,
        f"Path('raw.xml').write_text({typed!r} if Path('vtypes.xml').exists() else {FCD!r})",
    )
    app = typer.Typer()
    app.command("run")(run)
    inputs.configure_cli(app)
    runner = CliRunner()
    digests: dict[str, str] = {}
    for name, extra in (("plain", []), ("typed", ["--vehicle-types", str(types)])):
        prepared = tmp_path / name
        args = ["prepare-sumo", "--net", str(NET), "--routes", str(ROUTES), "--source", "s"]
        args += ["--terms", "t", "--duration", "2", "--output", str(prepared), *extra]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        record = json.loads((prepared / "provenance.json").read_text())
        assert ("vehicle_types_sha256" in record) == bool(extra)
        digests[name] = record["mobility_sha256"]
        suggested = shlex.split(result.output.splitlines()[-1])
        assert suggested[:3] == ["traffictwin", "bench", "run"]
        assert suggested[-2:] == ["--output", "benchmark"]
        for bundles in ("--bundles", "--no-bundles"):
            report_dir = tmp_path / f"{name}{bundles}"
            command = [*suggested[2:-1], str(report_dir), "--seeds", "1", "--rate", "5", bundles]
            bench = runner.invoke(app, command)
            assert bench.exit_code == 0, bench.output
            scenario = json.loads((report_dir / "benchmark.json").read_text())["scenario"]
            assert scenario["mobility_sha256"] == record["mobility_sha256"]
            assert (report_dir / "runs").is_dir() == (bundles == "--bundles")
    assert digests["plain"] != digests["typed"]


def test_vehicle_types_routes_root_normalised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    types = tmp_path / "acosta-like.xml"
    types.write_text(GROUPED)
    _fake(
        tmp_path,
        monkeypatch,
        f"""
assert sys.argv[5:7] == ['--additional-files','vtypes.xml']
staged = Path('vtypes.xml').read_text()
assert staged.startswith('<additional>') and staged.rstrip().endswith('</additional>')
assert '<routes' not in staged and 'xsd' not in staged and 'xmlns' not in staged
assert staged.count('<vTypeDistribution id="mix') == 2 and staged.count('<vType ') == 5
assert 'emissionClass="HBEFA2/P_7_7" lcCooperative="0.0"' in staged
Path('raw.xml').write_text({FCD!r})
""",
    )
    inputs.prepare_sumo(
        NET, ROUTES, tmp_path / "out", source="s", terms="t", duration=2, vehicle_types=types
    )
    record = json.loads((tmp_path / "out" / "provenance.json").read_text())
    assert record["vehicle_types_sha256"] == hashlib.sha256(GROUPED.encode()).hexdigest()
    assert record["routes_sha256"] == hashlib.sha256(ROUTES.read_bytes()).hexdigest()


def test_installed_sumo_vehicle_type_distribution(tmp_path: Path) -> None:
    if shutil.which("sumo") is None:
        pytest.skip("SUMO is not on PATH")
    types = tmp_path / "types.xml"
    types.write_text(GROUPED)
    demand = ROUTES.read_text().replace('type="synthetic_car"', 'type="mix"')
    routes = tmp_path / "routes.xml"
    routes.write_text(demand.replace('<vType id="synthetic_car"', '<vType id="unused"'))
    for name in ("first", "second"):
        inputs.prepare_sumo(
            NET, routes, tmp_path / name, source="s", terms="t", duration=2, vehicle_types=types
        )
        trace = load_fcd(tmp_path / name / "trace.xml")
        assert trace.times_us["synthetic_vehicle_0"] == (0, 1000000)
    for artifact in ("trace.xml", "provenance.json"):
        assert (tmp_path / "first" / artifact).read_bytes() == (
            tmp_path / "second" / artifact
        ).read_bytes()


@pytest.mark.parametrize(
    "xml",
    [
        "<configuration><vType id='a'/></configuration>",
        "<vType id='a'/>",
        "<additional/>",
        "<routes/>",
        "<routes><vType id='a' imgFile='local.png'/></routes>",
        "<routes><vType id='a' osgFile='local.obj'/></routes>",
        "<additional><vType id='a'/><vType id='a'/></additional>",
        "<additional><vType/></additional>",
        "<additional><vType id='a'><vType id='b'/></vType></additional>",
        "<additional><vType id='a'><param key='k' value='v'/></vType></additional>",
        "<additional><vTypeDistribution id='d'/></additional>",
        "<routes><vTypeDistribution id='d'></vTypeDistribution></routes>",
        "<routes><vTypeDistribution id='d' vTypes='a b'/></routes>",
        "<routes><vTypeDistribution id='d' vTypes='a'><vType id='a'/></vTypeDistribution></routes>",
        "<routes><vTypeDistribution><vType id='a'/></vTypeDistribution></routes>",
        "<routes><vTypeDistribution id='a'><vType id='a'/></vTypeDistribution></routes>",
        "<routes><vTypeDistribution id='d'><vType id='a'><param key='k' value='v'/></vType>"
        "</vTypeDistribution></routes>",
        "<routes><vTypeDistribution id='d'><vTypeDistribution id='e'><vType id='a'/>"
        "</vTypeDistribution></vTypeDistribution></routes>",
        "<routes><vType id='a'><vTypeDistribution id='d'><vType id='b'/></vTypeDistribution>"
        "</vType></routes>",
        "<routes><vTypeDistribution id='d'><vehicle id='v'/></vTypeDistribution></routes>",
        "<routes><vTypeDistribution id='d' emissionClass='zero'><vType id='a'/>"
        "</vTypeDistribution></routes>",
        "<routes><vTypeDistribution id='synthetic_car'><vType id='a'/>"
        "</vTypeDistribution></routes>",
        "<routes><vType id='a'/><vehicle id='v' type='a' route='square_loop' depart='0'/></routes>",
        "<routes><vType id='a'/><route id='r' edges='E0'/></routes>",
        "<routes><vType id='a'/><flow id='f' type='a'/></routes>",
        "<routes><include href='x'/></routes>",
        "<routes><vType id='a'>text</vType></routes>",
        "<routes><vType id='a' emissionClass='PHEMlight/PC_G_EU4'/></routes>",
        "<routes><vType id='a' emissionClass='HBEFA3/../../secret'/></routes>",
        "<routes><vType id='a' emissionClass='HBEFA3/x/y'/></routes>",
        "<routes><vType id='a' emissionClass='/etc/passwd'/></routes>",
        "<routes><vType id='a' emissionClass='file:///secret'/></routes>",
        "<routes><vType id='a' emissionClass='HBEFA3/&#36;{HOME}'/></routes>",
        "<routes><vType id='a' emissionClass=''/></routes>",
        "<routes><vType id='a' lcCooperative='x'/></routes>",
        "<routes><vType id='a' lcCooperative='1e400'/></routes>",
        "<routes><vType id='a' lcCooperative='&#36;{X}'/></routes>",
        "<routes><vType id='a' lcCooperative=''/></routes>",
        "<routes><vType id='a' lcStrategic='1'/></routes>",
        "<routes><vType id='a' emissionClass='zero' file='x'/></routes>",
        "<!DOCTYPE routes SYSTEM 'file:///secret'><routes/>",
        "<routes><vType id='a'/>",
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
