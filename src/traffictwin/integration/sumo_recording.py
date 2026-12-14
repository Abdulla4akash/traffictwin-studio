"""Read a bounded pair of lane geometry and SUMO floating car data in memory.

This viewer does not import a run, open paths, consult the registry, execute
SUMO or assign simulated positions to canonical tasks.
"""

from __future__ import annotations

import hashlib
import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from io import BytesIO
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

MAX_MIB = 8
MAX_BYTES = MAX_MIB * 1024 * 1024
MAX_OBSERVATIONS = 50_000
MAX_FRAMES = 20_000
MAX_POINTS = 50_000
_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)
_ID = re.compile(r"[A-Za-z0-9_.:#@+|/~=-]{1,160}")
Point = tuple[float, float]


@dataclass(frozen=True)
class Lane:
    name: str
    length_m: float
    points: tuple[Point, ...]
    distances: tuple[float, ...]

    def xy(self, pos_m: float) -> Point:
        """Scale SUMO's lane length to the possibly different polyline length."""

        arclength = self.distances[-1] * min(pos_m / self.length_m, 1.0)
        i = min(bisect_right(self.distances, arclength), len(self.points) - 1)
        a, b = self.points[i - 1], self.points[i]
        fraction = (arclength - self.distances[i - 1]) / (self.distances[i] - self.distances[i - 1])
        return a[0] + fraction * (b[0] - a[0]), a[1] + fraction * (b[1] - a[1])


@dataclass(frozen=True)
class Position:
    name: str
    lane: str
    x: float
    y: float
    pos_m: float
    speed_mps: float


@dataclass(frozen=True)
class Frame:
    time_s: float
    vehicles: tuple[Position, ...]


@dataclass(frozen=True)
class Recording:
    network_sha256: str
    positions_sha256: str
    lanes: tuple[Lane, ...]
    frames: tuple[Frame, ...]

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256((self.network_sha256 + self.positions_sha256).encode()).hexdigest()

    @property
    def busiest(self) -> int:
        """Index of the earliest frame with the largest number of observations."""

        return max(range(len(self.frames)), key=lambda i: len(self.frames[i].vehicles))


def _xml(data: bytes, expected: str) -> Element:
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError(f"Choose a nonempty XML file up to {MAX_MIB} MiB.")
    root: Element | None = None
    count = depth = 0
    try:
        for event, element in ElementTree.iterparse(
            BytesIO(data), events=("start", "end"), forbid_dtd=True
        ):
            if event == "end":
                depth -= 1
                continue
            depth += 1
            count += 1
            if count > 100_000 or depth > 16:
                raise ValueError("Choose a smaller, less deeply nested XML recording.")
            if root is None:
                root = element
    except (ElementTree.ParseError, DefusedXmlException, LookupError, UnicodeError) as exc:
        raise ValueError("Choose valid SUMO XML without document types or entities.") from exc
    if root is None or root.tag != expected:
        raise ValueError(f"Expected an XML file with the {expected} root element.")
    return root


def _number(text: str, label: str, *, minimum: float = 0) -> float:
    if len(text) <= 48 and _NUMBER.fullmatch(text):
        value = float(text)
        if minimum <= value <= 1e9:
            return value
    raise ValueError(f"Missing or invalid {label}. Check the units and export settings.")


def _id(element: Element, field: str) -> str:
    name = element.get(field, "")
    if not _ID.fullmatch(name):
        raise ValueError("Choose a network with short, plain vehicle and lane identifiers.")
    return name


def _lane_geometry(net: Element) -> dict[str, Lane]:
    lanes: dict[str, Lane] = {}
    vertices = 0
    for node in net.iterfind("./edge/lane"):
        name = _id(node, "id")
        if name in lanes:
            raise ValueError("Duplicate lane identifiers in the network.")
        length = _number(node.get("length", ""), "lane length", minimum=0.001)
        shape = node.get("shape", "")
        points: list[Point] = []
        distances = [0.0]
        for pair in shape.split(maxsplit=MAX_POINTS):
            vertices += 1
            if vertices > MAX_POINTS:
                raise ValueError("Choose a network with up to 50,000 lane vertices.")
            coords = pair.split(",", 2)
            if len(coords) != 2:
                raise ValueError("Choose a network with two-dimensional lane shapes.")
            point = (
                _number(coords[0], "lane x", minimum=-1e9),
                _number(coords[1], "lane y", minimum=-1e9),
            )
            if points:
                distance = distances[-1] + math.dist(points[-1], point)
                if distance == distances[-1]:
                    continue
                distances.append(distance)
            points.append(point)
        if len(points) < 2:
            raise ValueError("Each lane needs at least two distinct points.")
        lanes[name] = Lane(name, length, tuple(points), tuple(distances))
    if not lanes:
        raise ValueError("No lane geometry found in the supplied network.")
    return lanes


def _position(v: Element, lanes: dict[str, Lane]) -> Position:
    if v.tag != "vehicle" or len(v):
        raise ValueError("Use a vehicle-only FCD export without nested elements.")
    name = _id(v, "id")
    lane = lanes.get(_id(v, "lane"))
    if lane is None:
        raise ValueError("A recorded lane is missing from the supplied network.")
    x = _number(v.get("x", ""), "vehicle x", minimum=-1e9)
    y = _number(v.get("y", ""), "vehicle y", minimum=-1e9)
    pos = _number(v.get("pos", ""), "lane position")
    speed = _number(v.get("speed", ""), "vehicle speed")
    if pos > lane.length_m + 0.01 or math.dist((x, y), lane.xy(pos)) > 4.0:
        raise ValueError(
            "A position falls outside the lane or more than 4 m from the expected point. "
            "Check the network, coordinate system and lane offsets."
        )
    return Position(name, lane.name, x, y, pos, speed)


def read_recording(network: bytes, positions: bytes) -> Recording:
    """Read two-dimensional Cartesian, vehicle-only FCD. Keep even empty timesteps."""

    lanes = _lane_geometry(_xml(network, "net"))
    frames: list[Frame] = []
    count = 0
    for step in _xml(positions, "fcd-export"):
        if step.tag != "timestep":
            raise ValueError("Expected a sequence of FCD timesteps.")
        time = _number(step.get("time", ""), "simulation time")
        if frames and time <= frames[-1].time_s:
            raise ValueError("FCD times must be strictly increasing.")
        count += len(step)
        if len(frames) >= MAX_FRAMES or count > MAX_OBSERVATIONS or len(step) > 2_000:
            raise ValueError(
                "Use up to 20,000 frames, 2,000 vehicles per frame and 50,000 observations."
            )
        vehicles = sorted((_position(v, lanes) for v in step), key=lambda v: v.name)
        if len({v.name for v in vehicles}) != len(vehicles):
            raise ValueError("Duplicate vehicle identifiers in one frame.")
        frames.append(Frame(time, tuple(vehicles)))
    if not count:
        raise ValueError("The recording contains no vehicle positions.")
    return Recording(
        hashlib.sha256(network).hexdigest(),
        hashlib.sha256(positions).hexdigest(),
        tuple(lanes.values()),
        tuple(frames),
    )
