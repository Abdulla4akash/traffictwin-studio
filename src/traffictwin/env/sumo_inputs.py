"""Opt-in local SUMO mobility preparation for the scheduling benchmark."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Annotated, TextIO
from xml.sax.saxutils import quoteattr

import typer
from defusedxml import ElementTree

from traffictwin.env.mobility import load_fcd
from traffictwin.env.model import EVIDENCE_LABEL, LIMITATIONS, MICROSECONDS, MobilityTrace, Rsu

_NET = {
    "connection",
    "edge",
    "junction",
    "lane",
    "location",
    "neigh",
    "phase",
    "prohibition",
    "request",
    "roundabout",
    "tlLogic",
    "type",
}
_ROUTES = set("vType vehicle route flow trip routeDistribution vTypeDistribution".split())  # noqa: SIM905
_ATTRIBUTES = set(
    """
version junctionCornerDetail limitTurnSpeed lefthand spreadType streetName walkingareas
rectangularLaneCutout walkingAreaDetail netOffset convBoundary origBoundary projParameter
id from to name type priority function shape index speed length width allow disallow
changeLeft changeRight endOffset friction acceleration customShape radius x y z incLanes
intLanes response foes cont via fromLane toLane dir state tl linkIndex linkIndex2
programID offset duration minDur maxDur next earlyTarget latestTarget lane edges nodes
accel decel emergencyDecel apparentDecel sigma tau minGap maxSpeed desiredMaxSpeed speedFactor
speedDev vClass guiShape color carFollowModel laneChangeModel actionStepLength probability
route routes vTypes probabilities depart departLane departSpeed departPos arrivalLane
arrivalSpeed arrivalPos begin end number vehsPerHour period repeat cycleTime line
""".split()  # noqa: SIM905
)
# Inert vType-only attributes accepted in the separate vehicle type file. Emission
# classes are limited to built-in table names (no PHEMlight, dots or extra slashes),
# so the value cannot name or traverse to a data file.
_TYPE_VALUES = {
    "emissionClass": re.compile(r"(?:zero|(?:HBEFA[234]?|Zero|Energy)/[A-Za-z0-9_-]{1,64})"),
    "lcCooperative": re.compile(r"[-+]?(?:[0-9]{1,6}(?:\.[0-9]{0,9})?|\.[0-9]{1,9})"),
}
# Network options are tied to the specific SUMO element. A turn restriction
# refers to two movements by edge id and cannot introduce an input reference.
_BOOLEAN = re.compile(r"(?:0|1|true|false)")
_MOVEMENT = re.compile(r"[^<>\s$]+->[^<>\s$]+")
_NETWORK_VALUES = {
    ("net", "checkLaneFoesAll"): _BOOLEAN,
    ("junction", "rightOfWay"): re.compile(r"(?:edgePriority|default)"),
    ("connection", "visibility"): re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9})?"),
    ("connection", "keepClear"): _BOOLEAN,
    ("connection", "uncontrolled"): _BOOLEAN,
    ("prohibition", "prohibitor"): _MOVEMENT,
    ("prohibition", "prohibited"): _MOVEMENT,
}
_SCHEMA = "{http://www.w3.org/2001/XMLSchema-instance}noNamespaceSchemaLocation"
_MAX_XML = 128 * 1024**2
_MAX_FCD = 512 * 1024**2
_TIMEOUT = 120


class _LocalXML:
    """Stream only supported XML into SUMO. Never pass the original bytes or paths."""

    def __init__(self, root: str, output: TextIO, type_ids: set[str] | None) -> None:
        self.root = root
        self.output = output
        self.types = type_ids if type_ids is not None else set()
        self.open: list[str] = []
        self.members = 0

    @property
    def depth(self) -> int:
        return len(self.open)

    def _type_file(self, tag: str, attrs: dict[str, str]) -> str:
        """Check one vehicle type file element; return the tag to write."""
        if self.depth == 0:
            if tag not in ("additional", "routes"):
                raise ValueError("vehicle type files need an <additional> or <routes> root")
            attrs.pop(_SCHEMA, None)
            return "additional"  # SUMO loads it with --additional-files
        parent = self.open[-1]
        if tag == "vTypeDistribution" and self.depth == 1:
            if set(attrs) != {"id"}:
                raise ValueError("vehicle type distributions accept only an id")
            self.members = 0
        elif tag == "vType" and (self.depth == 1 or parent == "vTypeDistribution"):
            self.members += 1
        else:
            raise ValueError(
                "vehicle type files accept only leaf <vType> entries, at top level or "
                f"inside a top-level <vTypeDistribution>, not {tag!r} in {parent!r}"
            )
        identity = attrs.get("id", "")
        if not identity.strip() or identity in self.types:
            raise ValueError(f"missing or duplicate vehicle type id {identity!r}")
        self.types.add(identity)
        return tag

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        allowed = _NET if self.root == "net" else _ROUTES
        written = tag
        if self.root == "types":
            written = self._type_file(tag, attrs)
        elif self.depth == 0:
            if tag != self.root:
                raise ValueError(f"expected <{self.root}> XML")
            attrs.pop(_SCHEMA, None)
        elif tag not in allowed or self.depth >= 8:
            raise ValueError(f"unsupported SUMO element {tag!r}")
        if (
            self.root == "routes"
            and tag in ("vType", "vTypeDistribution")
            and attrs.get("id", "") in self.types
        ):
            raise ValueError("vehicle type ids are also defined in routes")
        if self.root == "net":
            if self.open and self.open[-1] == "prohibition":
                raise ValueError("SUMO turn restrictions cannot contain child elements")
            if tag == "prohibition" and (
                self.depth != 1 or set(attrs) != {"prohibitor", "prohibited"}
            ):
                raise ValueError("expected a top-level restriction with two SUMO movements")
        self.open.append(written)
        self.output.write(f"<{written}")
        for key, value in attrs.items():
            lane_count = self.root == "net" and tag == "type" and key == "numLanes"
            pattern = None
            if self.root == "net":
                pattern = _NETWORK_VALUES.get((tag, key))
            elif self.root == "types" and tag == "vType":
                pattern = _TYPE_VALUES.get(key)
            if pattern is not None and "$" not in value:
                if not pattern.fullmatch(value):
                    kind = "network" if self.root == "net" else "vehicle type"
                    raise ValueError(f"unsupported {kind} {key} value")
            elif (key not in _ATTRIBUTES and not lane_count) or "$" in value:
                raise ValueError(f"unsupported SUMO attribute or expansion in {key!r}")
            if key == "projParameter" and not re.fullmatch(
                r"!|-|\.|\+proj=utm \+zone=[0-9]{1,2}(?: \+south)?"
                r"(?: \+ellps=WGS84)?(?: \+datum=WGS84)?(?: \+units=m)?(?: \+no_defs)?",
                value,
            ):
                raise ValueError("unsupported SUMO projection")
            self.output.write(f" {key}={quoteattr(value)}")
        self.output.write(">")

    def end(self, _tag: str) -> None:
        tag = self.open.pop()
        if self.root == "types" and tag == "vTypeDistribution" and not self.members:
            raise ValueError("vehicle type distributions need at least one <vType>")
        self.output.write(f"</{tag}>\n")

    def data(self, text: str) -> None:
        if text.strip():
            raise ValueError("unsupported SUMO element text")

    def close(self) -> None:
        pass


def _stage_xml(path: Path, destination: Path, root: str, types: set[str] | None = None) -> str:
    """Stage XML. Type files populate the id set, demand can only query it."""
    if not path.is_file() or path.stat().st_size > _MAX_XML:
        raise ValueError("expected a local XML file of at most 128 MiB")
    digest = hashlib.sha256()
    with path.open("rb") as source, destination.open("w", encoding="utf-8") as output:
        target = _LocalXML(root, output, types)
        parser = ElementTree.DefusedXMLParser(target=target, forbid_dtd=True)
        try:
            while chunk := source.read(65536):
                if source.tell() > _MAX_XML or output.tell() > 2 * _MAX_XML:
                    raise ValueError("SUMO XML exceeds size limit")
                digest.update(chunk)
                parser.feed(chunk)
            parser.close()
        except (ElementTree.ParseError, LookupError) as exc:
            raise ValueError(f"invalid {root} XML") from exc
    if root == "types" and not target.types:
        raise ValueError("expected at least one vehicle type")
    return digest.hexdigest()


def site_rsus(trace: MobilityTrace, count: int = 4) -> tuple[Rsu, ...]:
    """Choose up to count distinct sampled positions by deterministic farthest-first traversal."""
    if type(count) is not int or not 1 <= count <= 64:
        raise ValueError("choose 1 to 64 roadside units")
    stride = math.ceil(sum(map(len, trace.times_us.values())) / 8192)
    candidates: list[tuple[float, float]] = []
    index = 0
    for vehicle in trace.vehicles:
        for x, y in zip(trace.xs_m[vehicle], trace.ys_m[vehicle], strict=True):
            if not math.isfinite(x) or not math.isfinite(y):
                raise ValueError("FCD coordinates must be finite")
            if index % stride == 0:
                candidates.append((x, y))
            index += 1
    distances = [math.inf] * len(candidates)
    sites: list[Rsu] = []
    while len(sites) < count:
        best = max(range(len(candidates)), key=distances.__getitem__)
        if distances[best] == 0:
            break
        x, y = candidates[best]
        sites.append(Rsu(rsu_id=f"rsu-{len(sites) + 1:02d}", x_m=x, y_m=y))
        for i, (a, b) in enumerate(candidates):
            distances[i] = min(distances[i], math.hypot(a - x, b - y))
    return tuple(sites)


def _simulate(binary: Path, work: Path, duration: int, seed: int, vtypes: bool = False) -> Path:
    raw = work / "raw.xml"
    argv = [
        str(binary),
        "--net-file",
        "net.xml",
        "--route-files",
        "routes.xml",
        *(["--additional-files", "vtypes.xml"] if vtypes else []),
        "--seed",
        str(seed),
        "--begin",
        "0",
        "--end",
        str(duration),
        "--step-length",
        "1",
        "--xml-validation",
        "never",
        "--xml-validation.net",
        "never",
        "--fcd-output",
        raw.name,
        "--no-step-log",
    ]
    deadline = time.monotonic() + _TIMEOUT
    with subprocess.Popen(  # noqa: S603 - installed SUMO, fixed arguments and validated integers
        argv,
        cwd=work,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PROJ_NETWORK": "OFF"},
    ) as process:
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    raise ValueError("SUMO timed out")
                if raw.exists() and raw.stat().st_size > _MAX_FCD:
                    raise ValueError("SUMO FCD exceeds size limit")
                time.sleep(0.05)
        finally:
            if process.poll() is None:
                process.kill()
        if process.returncode:
            raise ValueError("SUMO failed; check the network, routes and installed SUMO version")
    if not raw.is_file() or raw.stat().st_size > _MAX_FCD:
        raise ValueError("missing or oversized SUMO FCD")
    return raw


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate_options(
    output: Path, source: str, terms: str, duration: int, seed: int, auto_rsus: int
) -> None:
    if output.exists() or output.is_symlink():
        raise ValueError("choose a new output directory")
    if type(duration) is not int or not 2 <= duration <= 86400:
        raise ValueError("duration must be 2 to 86400 seconds")
    if type(seed) is not int or not 0 <= seed <= 2147483647:
        raise ValueError("invalid SUMO seed")
    if type(auto_rsus) is not int or not 1 <= auto_rsus <= 64:
        raise ValueError("choose 1 to 64 roadside units")
    if not all(isinstance(s, str) and s.strip() for s in (source, terms)):
        raise ValueError("provide source and terms")


def prepare_sumo(
    net: Path,
    routes: Path,
    output: Path,
    *,
    source: str,
    terms: str,
    duration: int = 60,
    seed: int = 1,
    auto_rsus: int = 4,
    vehicle_types: Path | None = None,
) -> tuple[Rsu, ...]:
    """Write trace.xml and provenance.json together in a fresh directory.

    vehicle_types optionally names a local <additional> or <routes> file holding only
    leaf vType definitions, optionally grouped in vTypeDistribution elements. It is
    validated, staged as <additional> before demand and hashed into provenance.
    """
    _validate_options(output, source, terms, duration, seed, auto_rsus)
    found = shutil.which("sumo")
    if not found:
        raise ValueError("install SUMO and put sumo on PATH")
    binary = Path(found).resolve(strict=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        net_sha = _stage_xml(net, work / "net.xml", "net")
        extra: dict[str, str] = {}
        defined: set[str] = set()
        if vehicle_types is not None:
            extra["vehicle_types_sha256"] = _stage_xml(
                vehicle_types, work / "vtypes.xml", "types", defined
            )
        routes_sha = _stage_xml(routes, work / "routes.xml", "routes", defined)
        binary_sha = _sha(binary)
        raw = _simulate(binary, work, duration, seed, vehicle_types is not None)
        result = work / "result"
        result.mkdir()
        trace_path = result / "trace.xml"
        # SUMO includes a generation timestamp and invocation in its header comment.
        with raw.open("rb") as stream, trace_path.open("wb") as target:
            header = stream.read(65536)
            start = header.find(b"<fcd-export")
            if start < 0:
                raise ValueError("missing SUMO FCD root")
            target.write(header[start:])
            shutil.copyfileobj(stream, target)
        try:
            trace = load_fcd(trace_path)
        except OverflowError as exc:
            raise ValueError("invalid FCD time") from exc
        if trace.step_us != MICROSECONDS:
            raise ValueError("expected one-second FCD steps")
        sites = site_rsus(trace, auto_rsus)
        record = {
            "schema": "traffictwin.sumo_inputs.v1",
            "source": source,
            "terms": terms,
            "evidence": EVIDENCE_LABEL,
            "limitations": LIMITATIONS,
            "net_sha256": net_sha,
            "routes_sha256": routes_sha,
            **extra,
            "sumo_sha256": binary_sha,
            "seed": seed,
            "duration_s": duration,
            "step_s": 1,
            "fcd_sha256": _sha(trace_path),
            "mobility_sha256": trace.fingerprint(),
            "auto_rsus": auto_rsus,
            "rsus": [unit.model_dump() for unit in sites],
        }
        (result / "provenance.json").write_text(
            json.dumps(record, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        result.rename(output)
    return sites


def configure_cli(app: typer.Typer) -> None:
    """Register on the benchmark command group."""

    @app.command("prepare-sumo")
    def prepare(
        net: Annotated[Path, typer.Option()],
        routes: Annotated[Path, typer.Option()],
        output: Annotated[Path, typer.Option()],
        source: Annotated[str, typer.Option()],
        terms: Annotated[str, typer.Option()],
        duration: int = 60,
        seed: int = 1,
        auto_rsus: int = 4,
        vehicle_types: Annotated[
            Path | None, typer.Option(help="Local file of vType/vTypeDistribution entries only.")
        ] = None,
    ) -> None:
        """Run local SUMO and print suggested bench run arguments."""
        import shlex

        try:
            sites = prepare_sumo(
                net,
                routes,
                output,
                source=source,
                terms=terms,
                duration=duration,
                seed=seed,
                auto_rsus=auto_rsus,
                vehicle_types=vehicle_types,
            )
        except (OSError, ValueError) as exc:
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(1) from exc
        flags = " ".join(f"--rsu={s.x_m},{s.y_m}" for s in sites)
        typer.echo(f"{EVIDENCE_LABEL} • {output / 'provenance.json'}")
        typer.echo(
            f"traffictwin bench run --fcd={shlex.quote(str(output / 'trace.xml'))} "
            f"--duration {duration} {flags} --output benchmark"
        )


if __name__ == "__main__":
    standalone = typer.Typer()
    configure_cli(standalone)
    standalone()
