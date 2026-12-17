"""Opt-in local SUMO speed decisions and position-only FCD export."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from xml.sax.saxutils import quoteattr

from traffictwin.env.mobility import load_fcd
from traffictwin.env.model import EVIDENCE_LABEL
from traffictwin.env.sumo_inputs import (
    _MAX_FCD,
    _TIMEOUT,
    _sha,
    _stage_xml,
    _validate_options,
    site_rsus,
)

_MAX_FRAME = 8 * 1024**2
_MAX_SAMPLES = 5_000_000


@dataclass(frozen=True)
class Vehicle:
    vehicle_id: str
    x_m: float
    y_m: float
    speed_m_s: float


@dataclass(frozen=True)
class Frame:
    """One SUMO step, labelled like FCD (the first sample is second zero)."""

    second: int
    vehicles: tuple[Vehicle, ...]


def _worker(fd: int, duration: int, seed: int) -> None:
    # libsumo owns process-global state. Only the disposable interpreter imports it.
    sumo = importlib.import_module("libsumo")
    with socket.socket(fileno=fd) as peer, peer.makefile("rb") as requests:
        peer.settimeout(_TIMEOUT)
        sumo.start(
            [
                "sumo",
                "--net-file",
                "net.xml",
                "--route-files",
                "routes.xml",
                "--begin",
                "0",
                "--step-length",
                "1",
                "--end",
                str(duration),
                "--seed",
                str(seed),
                "--xml-validation",
                "never",
                "--xml-validation.net",
                "never",
                "--no-step-log",
            ]
        )
        try:
            identity = {
                "sumo_version": sumo.getVersion()[1],
                "libsumo_version": sumo.__version__,
                "traci_version": importlib.metadata.version("traci"),
                "sumo_data_version": importlib.metadata.version("sumo-data"),
                "libsumo_sha256": _sha(Path(sumo._libsumo.__file__)),
            }
            peer.sendall(json.dumps(identity).encode() + b"\n")
            previous = None
            for _ in range(duration):
                target, speed = json.loads(requests.readline(8192))
                if previous is not None and previous != target:
                    sumo.vehicle.setSpeed(previous, -1)
                if target is not None:
                    sumo.vehicle.setSpeed(target, speed)
                sumo.simulationStep()
                ids = sorted(sumo.vehicle.getIDList())
                if (
                    len(ids) > 100_000
                    or any(len(v.encode()) > 512 for v in ids)
                    or sum(map(len, ids)) > _MAX_FRAME
                ):
                    raise ValueError("oversized SUMO frame")
                previous = target if target in ids else None
                samples = [(v, *sumo.vehicle.getPosition(v), sumo.vehicle.getSpeed(v)) for v in ids]
                peer.sendall(
                    json.dumps(samples, allow_nan=False, ensure_ascii=False).encode() + b"\n"
                )
        finally:
            sumo.close()


class Session:
    """Use through coupled_sumo only. A complete run publishes on clean context exit."""

    def __init__(
        self, peer: socket.socket, stream: BinaryIO, trace: BinaryIO, duration: int, deadline: float
    ) -> None:
        self._peer = peer
        self._stream = stream
        self._trace = trace
        self._deadline = deadline
        self._duration = duration
        self._second = 0
        self._active: set[str] = set()
        self._samples = 0
        self._actions: list[dict[str, object]] = []
        self._failed = False

    def _remaining(self) -> float:
        seconds = self._deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("local SUMO timed out")
        return seconds

    def _receive(self) -> bytes:
        self._peer.settimeout(self._remaining())
        line = self._stream.readline(_MAX_FRAME + 1)
        if len(line) > _MAX_FRAME:
            raise ValueError("SUMO frame exceeds size limit")
        if not line.endswith(b"\n"):
            raise ValueError("local SUMO failed; check inputs and libsumo installation")
        return line

    def step(self, vehicle_id: str | None = None, speed_m_s: float | None = None) -> Frame:
        """Advance one second, optionally requesting a speed for one visible vehicle."""
        if self._failed or self._stream.closed or self._second >= self._duration:
            raise ValueError("SUMO session closed, failed or complete")
        if vehicle_id is not None or speed_m_s is not None:
            if type(vehicle_id) is not str or vehicle_id not in self._active:
                raise ValueError("choose a vehicle from the previous frame")
            if speed_m_s is None or type(speed_m_s) not in (int, float) or not 0 <= speed_m_s <= 50:
                raise ValueError("speed must be 0 to 50 m/s")
            speed_m_s = float(speed_m_s)
            self._actions.append(
                {"second": self._second, "vehicle_id": vehicle_id, "speed_m_s": speed_m_s}
            )
        # A partial exchange can never be retried or published.
        self._failed = True
        self._peer.settimeout(self._remaining())
        self._peer.sendall(json.dumps([vehicle_id, speed_m_s]).encode() + b"\n")
        rows = json.loads(self._receive())
        self._samples += len(rows)
        if self._samples > _MAX_SAMPLES:
            raise ValueError("too many vehicle samples")
        self._trace.write(f'<timestep time="{self._second}">\n'.encode())
        vehicles = []
        for name, x, y, speed in rows:
            if not name or len(name.encode()) > 512 or not all(map(math.isfinite, (x, y, speed))):
                raise ValueError("invalid SUMO vehicle sample")
            vehicles.append(Vehicle(name, x, y, speed))
            self._trace.write(f'<vehicle id={quoteattr(name)} x="{x}" y="{y}"/>\n'.encode())
        self._trace.write(b"</timestep>\n")
        if self._trace.tell() + len(b"</fcd-export>\n") > _MAX_FCD:
            raise ValueError("SUMO FCD exceeds size limit")
        self._active = {v.vehicle_id for v in vehicles}
        frame = Frame(self._second, tuple(vehicles))
        self._second += 1
        self._failed = False
        return frame


@contextmanager
def coupled_sumo(
    net: Path,
    routes: Path,
    output: Path,
    *,
    source: str,
    terms: str,
    duration: int = 60,
    seed: int = 1,
    auto_rsus: int = 4,
) -> Iterator[Session]:
    """Run exactly duration steps in an isolated POSIX process and export for bench."""
    output = output.absolute()
    _validate_options(output, source, terms, duration, seed, auto_rsus)
    if os.name != "posix" or importlib.util.find_spec("libsumo") is None:
        raise ValueError("install optional libsumo on a POSIX host")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        net_sha = _stage_xml(net, work / "net.xml", "net")
        routes_sha = _stage_xml(routes, work / "routes.xml", "routes")
        result = work / "result"
        result.mkdir()
        path = result / "trace.xml"
        parent, child = socket.socketpair()
        with parent, child, parent.makefile("rb") as stream, path.open("wb") as trace:
            session = Session(parent, stream, trace, duration, time.monotonic() + _TIMEOUT)
            argv = [
                sys.executable,
                "-I",
                "-m",
                "traffictwin.env.coupled_sumo",
                str(child.fileno()),
                str(duration),
                str(seed),
            ]
            with subprocess.Popen(  # noqa: S603 - fixed isolated interpreter and module
                argv,
                cwd=work,
                pass_fds=(child.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={**os.environ, "PROJ_NETWORK": "OFF"},
            ) as process:
                try:
                    child.close()
                    identity = json.loads(session._receive())
                    trace.write(b"<fcd-export>\n")
                    yield session
                    if session._failed or session._second != duration:
                        raise ValueError("incomplete SUMO session")
                    trace.write(b"</fcd-export>\n")
                    if process.wait(timeout=session._remaining()):
                        raise ValueError("local SUMO failed on shutdown")
                finally:
                    if process.poll() is None:
                        process.kill()
        mobility = load_fcd(path)
        sites = site_rsus(mobility, auto_rsus)
        record = {
            "schema": "traffictwin.coupled_sumo.v1",
            **identity,
            "net_sha256": net_sha,
            "routes_sha256": routes_sha,
            "source": source,
            "terms": terms,
            "seed": seed,
            "duration_s": duration,
            "step_s": 1,
            "speed_requests": session._actions,
            "fcd_sha256": _sha(path),
            "mobility_sha256": mobility.fingerprint(),
            "auto_rsus": auto_rsus,
            "rsus": [unit.model_dump() for unit in sites],
            "evidence": EVIDENCE_LABEL,
            "limitations": "Simulated SUMO positions only. Speed requests remain subject to "
            "SUMO constraints. Benchmark replay uses fixed mobility. No field validation.",
        }
        (result / "provenance.json").write_text(
            json.dumps(record, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        if output.exists() or output.is_symlink():
            raise ValueError("choose a new output directory")
        result.rename(output)


if __name__ == "__main__":
    _worker(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
