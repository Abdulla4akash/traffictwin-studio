"""Small first-party synthetic square only. No external scenario or running server."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import shutil
import sys
from pathlib import Path

import pytest

from traffictwin.env import coupled_sumo as coupling
from traffictwin.env import load_fcd, sumo_inputs
from traffictwin.env.cli import _fcd_scenario

SQUARE = (
    Path(__file__).resolve().parents[2]
    / "src/traffictwin/integration/sumo_execution/scenario_synthetic_square"
)
NET = SQUARE / "square.net.xml"
ROUTES = SQUARE / "square.rou.xml"
CAR = "synthetic_vehicle_0"


def _available() -> bool:
    return os.name == "posix" and importlib.util.find_spec("libsumo") is not None


def _check_missing(output: Path) -> None:
    with (
        pytest.raises(ValueError, match="install optional libsumo"),
        coupling.coupled_sumo(NET, ROUTES, output, source="square", terms="test"),
    ):
        pytest.fail("unexpected launch")
    assert not output.exists()


def test_preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = tmp_path / "out"
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: None)
    _check_missing(output)
    for duration, seed, count, source, terms, error in [
        (True, 1, 1, "a", "b", "duration"),
        (86401, 1, 1, "a", "b", "duration"),
        (2, -1, 1, "a", "b", "seed"),
        (2, 1, 65, "a", "b", "roadside"),
        (2, 1, 1, " ", "b", "terms"),
        (2, 1, 1, "a", "", "terms"),
    ]:
        with (
            pytest.raises(ValueError, match=error),
            coupling.coupled_sumo(
                NET,
                ROUTES,
                output,
                source=source,
                terms=terms,
                duration=duration,
                seed=seed,
                auto_rsus=count,
            ),
        ):
            pytest.fail("unexpected launch")
    with (
        pytest.raises(ValueError, match="new output"),
        coupling.coupled_sumo(NET, ROUTES, tmp_path, source="square", terms="test"),
    ):
        pytest.fail("unexpected launch")


@pytest.mark.parametrize(
    "bad",
    [
        "<configuration/>",
        "<routes><include href='other.xml'/></routes>",
        "<routes><vehicle numLanes='2'/></routes>",
        "<net><type id='a' numLanes='1' file='other'/></net>",
        "<net><location projParameter='+init=/secret'/></net>",
    ],
)
def test_shared_xml_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: object())
    path = tmp_path / "bad.xml"
    path.write_text(bad)
    net, routes = (path, ROUTES) if bad.startswith("<net") else (NET, path)
    with (
        pytest.raises(ValueError, match="unsupported|expected"),
        coupling.coupled_sumo(net, routes, tmp_path / "out", source="square", terms="test"),
    ):
        pytest.fail("unexpected launch")
    assert list(tmp_path.iterdir()) == [path]


def test_normal_network_type(tmp_path: Path) -> None:
    # netconvert writes numLanes for types from a plain-XML type file.
    net = tmp_path / "typed.net.xml"
    net.write_text(
        NET.read_text().replace(
            '<edge id="E0"',
            '<type id="road" priority="1" numLanes="1" speed="13.89"/><edge type="road" id="E0"',
        )
    )
    staged = tmp_path / "staged.xml"
    sumo_inputs._stage_xml(net, staged, "net")
    assert 'numLanes="1"' in staged.read_text()
    if shutil.which("sumo"):
        sumo_inputs.prepare_sumo(
            net, ROUTES, tmp_path / "offline", source="square", terms="test", duration=2
        )
        assert load_fcd(tmp_path / "offline/trace.xml").vehicles == (CAR,)
    if _available():
        with coupling.coupled_sumo(
            net, ROUTES, tmp_path / "coupled", source="square", terms="test", duration=2
        ) as session:
            session.step()
            session.step()
        assert load_fcd(tmp_path / "coupled/trace.xml").vehicles == (CAR,)


def test_next_movement_and_replay(tmp_path: Path) -> None:
    if not _available():
        _check_missing(tmp_path / "missing")
        return
    for name in ("free", "brake", "repeat"):
        output = tmp_path / name
        with coupling.coupled_sumo(
            NET, ROUTES, output, source="square", terms="test", duration=3, seed=7, auto_rsus=2
        ) as session:
            with pytest.raises(ValueError, match="previous"):
                session.step(CAR, 0)
            first = session.step()
            assert first.second == 0 and first.vehicles[0].vehicle_id == CAR
            for speed in (None, -1, math.nan, math.inf, True, 50.1):
                with pytest.raises(ValueError, match="speed"):
                    session.step(CAR, speed)
            with pytest.raises(ValueError, match="previous"):
                session.step("unknown", 1)
            second = session.step() if name == "free" else session.step(CAR, 0)
            last = session.step()
            assert (second.second, last.second) == (1, 2)
            if name != "free":
                assert last.vehicles[0].speed_m_s > second.vehicles[0].speed_m_s
            with pytest.raises(ValueError, match="complete"):
                session.step()
            assert not output.exists()
        trace = load_fcd(output / "trace.xml")
        assert trace.times_us[CAR] == (0, 1000000, 2000000)
        assert trace.xs_m[CAR][1] == second.vehicles[0].x_m
        record = json.loads((output / "provenance.json").read_text())
        assert record["evidence"] == "SIMULATED_EXPLORATORY"
        assert record["mobility_sha256"] == trace.fingerprint()
        assert record["seed"] == 7 and len(record["rsus"]) == 2
        assert record["source"] == "square" and record["terms"] == "test"
        assert record["sumo_version"] and len(record["libsumo_sha256"]) == 64
        for key, path in [("net", NET), ("routes", ROUTES), ("fcd", output / "trace.xml")]:
            assert record[f"{key}_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert record["speed_requests"] == (
            [] if name == "free" else [{"second": 1, "vehicle_id": CAR, "speed_m_s": 0.0}]
        )
    scenario = _fcd_scenario(tmp_path / "brake/trace.xml", ["0,0"], 3, 1)
    assert scenario.mobility.fingerprint() == trace.fingerprint()
    free = load_fcd(tmp_path / "free/trace.xml")
    assert trace.xs_m[CAR][0] == free.xs_m[CAR][0]
    assert trace.xs_m[CAR][1] < free.xs_m[CAR][1]
    for artifact in ("trace.xml", "provenance.json"):
        assert (tmp_path / "brake" / artifact).read_bytes() == (
            tmp_path / "repeat" / artifact
        ).read_bytes()


def test_failure_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = sys.modules.get("libsumo")
    output = tmp_path / "out"
    if not _available():
        _check_missing(output)
        return
    with (
        pytest.raises(RuntimeError, match="caller"),
        coupling.coupled_sumo(
            NET, ROUTES, output, source="square", terms="test", duration=2
        ) as session,
    ):
        session.step()
        raise RuntimeError("caller")
    with pytest.raises(ValueError, match="closed"):
        session.step()
    with (
        pytest.raises(ValueError, match="incomplete"),
        coupling.coupled_sumo(
            NET, ROUTES, output, source="square", terms="test", duration=2
        ) as session,
    ):
        session.step()
    monkeypatch.setattr(coupling, "_MAX_SAMPLES", 1)
    with (
        pytest.raises(ValueError, match="incomplete"),
        coupling.coupled_sumo(
            NET, ROUTES, output, source="square", terms="test", duration=2
        ) as session,
    ):
        session.step()
        with pytest.raises(ValueError, match="too many"):
            session.step()
    monkeypatch.setattr(coupling, "_TIMEOUT", 0)
    with (
        pytest.raises(TimeoutError),
        coupling.coupled_sumo(NET, ROUTES, output, source="square", terms="test", duration=2),
    ):
        pytest.fail("unexpected launch")
    assert not list(tmp_path.iterdir())
    assert sys.modules.get("libsumo") is before


def test_invalid_route_and_empty_window(tmp_path: Path) -> None:
    output = tmp_path / "out"
    if not _available():
        _check_missing(output)
        return
    routes = tmp_path / "routes.xml"
    routes.write_text(ROUTES.read_text().replace('edges="E0"', 'edges="missing"'))
    with (
        pytest.raises(ValueError, match="failed"),
        coupling.coupled_sumo(
            NET, routes, output, source="square", terms="test", duration=2
        ) as session,
    ):
        session.step()
        session.step()
    routes.write_text("<routes/>")
    with (
        pytest.raises(ValueError, match="no vehicles"),
        coupling.coupled_sumo(
            NET, routes, output, source="square", terms="test", duration=2
        ) as session,
    ):
        assert session.step().vehicles == ()
        assert session.step().vehicles == ()
    assert list(tmp_path.iterdir()) == [routes]
