"""Zone membership and per-zone task counts for an opt-in urban trace study.

Zones live in one projected coordinate reference system (CRS) whose axes are in
metres, given as an EPSG code. Trace positions ``x_m`` and ``y_m`` must be easting
and northing in that CRS. Zones come from exactly one of:

* a :class:`Grid` of square cells in that CRS. A cell is half open: column
  ``floor((x_m - grid.x_m) / grid.size_m)`` and the row likewise from ``y_m``, so a
  point on an inner edge belongs to the cell above or to the right, and the outer
  right and top edges are outside. Cell IDs are ``r{row:02d}c{column:02d}`` with row 0
  at the bottom and column 0 at the left.
* a GeoJSON (RFC 7946) FeatureCollection of Polygon or MultiPolygon features in
  WGS 84 longitude and latitude, each with a unique ``properties.zone_id``. Vertices
  are projected to the CRS and edges are straight lines between projected vertices.
  A point belongs to a zone when a ray towards increasing ``x`` crosses the zone's
  rings an odd number of times. Each edge counts for ``low_y <= y < high_y`` and only
  when the point lies strictly to its left, evaluated with the edge's endpoints in a
  fixed order. Zones that share an edge with identical vertices therefore divide the
  points on that edge between them exactly once. Holes are rings inside the
  exterior; a point in a hole, or on any edge that does not count, is not in the zone.

Zones must not overlap. Crossing boundaries, a polygon inside another polygon's
area, and holes outside their exterior are rejected when the zones are built. As a
final guard, :meth:`Zones.locate` raises ``ValueError`` for any point inside more than
one zone rather than choosing one. Points in no zone are in the reserved zone
``"outside"``.

``count_cells`` counts every task once, by the zone of its vehicle's position when the
task is created and the half-open time bin of its creation. It never reports vehicle
IDs, positions, task times or other per-task values.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, NoReturn

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traffictwin.env.model import MICROSECONDS, MobilityTrace
from traffictwin.env.simulator import TaskOutcome

if TYPE_CHECKING:
    from pyproj import Transformer

__all__ = [
    "COUNT_COLUMNS",
    "MAX_GEOJSON_BYTES",
    "MAX_GRID_CELLS",
    "MAX_VERTICES",
    "MAX_ZONES",
    "OUTSIDE",
    "Grid",
    "Zones",
    "build_zones",
    "count_cells",
    "site_coordinates",
]

OUTSIDE: Final = "outside"
MAX_GRID_CELLS: Final = 64
MAX_ZONES: Final = 256
MAX_VERTICES: Final = 100_000
MAX_GEOJSON_BYTES: Final = 16 * 1024 * 1024
MAX_COORDINATE_M: Final = 100_000_000.0
MAX_CELL_SIZE_M: Final = 100_000.0
MAX_DURATION_S: Final = 31 * 24 * 3600
MAX_BINS: Final = 100_000
MAX_ZONE_BINS: Final = 1_000_000
COUNT_COLUMNS: Final = (
    "zone_id",
    "ingress",
    "bin_start_us",
    "offered",
    "on_time",
    "dropped",
    "dropped_queue_full",
    "dropped_rsu_unavailable",
    "dropped_channel_busy",
    "dropped_other",
    "status",
    "on_time_rate",
)

_MAX_WORK = 20_000_000
_ZONE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DROP_COLUMNS: Final = {
    "queue_full": "dropped_queue_full",
    "rsu_unavailable": "dropped_rsu_unavailable",
    "channel_busy": "dropped_channel_busy",
}

Point = tuple[float, float]
Ring = tuple[Point, ...]


class Grid(BaseModel):
    """Square cells in the zones' CRS, lower-left corner ``(x_m, y_m)``, in metres."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", allow_inf_nan=False)

    x_m: float = Field(ge=-MAX_COORDINATE_M, le=MAX_COORDINATE_M)
    y_m: float = Field(ge=-MAX_COORDINATE_M, le=MAX_COORDINATE_M)
    size_m: float = Field(gt=0, le=MAX_CELL_SIZE_M)
    columns: int = Field(ge=1, le=MAX_GRID_CELLS)
    rows: int = Field(ge=1, le=MAX_GRID_CELLS)

    @model_validator(mode="after")
    def _bounded(self) -> Grid:
        if self.columns * self.rows > MAX_GRID_CELLS:
            raise ValueError(f"a grid may have at most {MAX_GRID_CELLS} cells")
        return self


@dataclass(frozen=True)
class _Box:
    x0: float
    y0: float
    x1: float
    y1: float

    def holds(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1


def _box(points: Sequence[Point]) -> _Box:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return _Box(min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True)
class _Polygon:
    rings: tuple[Ring, ...]  # exterior first, then holes; each closed, in metres
    box: _Box


@dataclass(frozen=True)
class _Shape:
    zone_id: str
    polygons: tuple[_Polygon, ...]
    box: _Box


class Zones:
    """Validated zones. Build with :func:`build_zones`."""

    __slots__ = ("_epsg", "_geojson", "_grid", "_ids", "_shapes")

    def __init__(
        self,
        *,
        epsg: int,
        ids: tuple[str, ...],
        geojson: dict[str, Any],
        grid: Grid | None,
        shapes: tuple[_Shape, ...],
    ) -> None:
        self._epsg = epsg
        self._ids = ids
        self._geojson = json.dumps(geojson, sort_keys=True, separators=(",", ":"))
        self._grid = grid
        self._shapes = shapes

    @property
    def epsg(self) -> int:
        return self._epsg

    @property
    def ids(self) -> tuple[str, ...]:
        """Zone IDs in ascending ASCII order, without ``"outside"``."""
        return self._ids

    @property
    def geojson(self) -> dict[str, Any]:
        """A fresh RFC 7946 FeatureCollection in longitude and latitude.

        Features are in ``ids`` order with only ``properties.zone_id``; exterior rings
        are anticlockwise and holes clockwise.
        """
        value: dict[str, Any] = json.loads(self._geojson)
        return value

    def locate(self, x_m: float, y_m: float) -> str:
        """Return the zone ID of a point in the zones' CRS, or ``"outside"``."""
        if not (_is_number(x_m) and _is_number(y_m) and math.isfinite(x_m) and math.isfinite(y_m)):
            raise ValueError("a position must be two finite numbers in metres")
        x, y = float(x_m), float(y_m)
        if self._grid is not None:
            return _grid_locate(self._grid, x, y)
        found: list[str] = []
        for shape in self._shapes:
            if shape.box.holds(x, y) and _shape_contains(shape, x, y):
                found.append(shape.zone_id)
        if len(found) > 1:
            raise ValueError("zones overlap at a located position; zones must not overlap")
        return found[0] if found else OUTSIDE


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _grid_locate(grid: Grid, x: float, y: float) -> str:
    column = math.floor((x - grid.x_m) / grid.size_m)
    row = math.floor((y - grid.y_m) / grid.size_m)
    if 0 <= column < grid.columns and 0 <= row < grid.rows:
        return _cell_id(row, column)
    return OUTSIDE


def _cell_id(row: int, column: int) -> str:
    return f"r{row:02d}c{column:02d}"


# Geometry ------------------------------------------------------------------------


def _crossings(ring: Ring, x: float, y: float) -> int:
    count = 0
    for (ax, ay), (bx, by) in zip(ring, ring[1:], strict=False):
        if ay > by:
            ax, ay, bx, by = bx, by, ax, ay
        if ay <= y < by and (bx - ax) * (y - ay) - (x - ax) * (by - ay) > 0:
            count += 1
    return count


def _rings_contain(rings: Sequence[Ring], x: float, y: float) -> bool:
    return sum(_crossings(ring, x, y) for ring in rings) % 2 == 1


def _shape_contains(shape: _Shape, x: float, y: float) -> bool:
    rings = [
        ring for polygon in shape.polygons if polygon.box.holds(x, y) for ring in polygon.rings
    ]
    return _rings_contain(rings, x, y)


def _signed_area(ring: Sequence[Point]) -> float:
    return 0.5 * math.fsum(
        ax * by - bx * ay for (ax, ay), (bx, by) in zip(ring, ring[1:], strict=False)
    )


def _orientation(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


class _Budget:
    def __init__(self) -> None:
        self.left = _MAX_WORK

    def spend(self, amount: int) -> None:
        self.left -= amount
        if self.left < 0:
            raise ValueError("zone boundaries are too complex to validate; simplify them")


def _check_crossings(rings: Sequence[Ring], budget: _Budget) -> None:
    """Reject any two edges, in any rings, that cross at a point inside both edges."""
    segments = [(a, b) for ring in rings for a, b in zip(ring, ring[1:], strict=False)]
    whole = _box([p for ring in rings for p in ring])
    side = max(1, math.isqrt(len(segments)))
    width = (whole.x1 - whole.x0) / side or 1.0
    height = (whole.y1 - whole.y0) / side or 1.0
    buckets: dict[tuple[int, int], list[int]] = {}
    for index, (a, b) in enumerate(segments):
        i0 = min(side - 1, int((min(a[0], b[0]) - whole.x0) / width))
        i1 = min(side - 1, int((max(a[0], b[0]) - whole.x0) / width))
        j0 = min(side - 1, int((min(a[1], b[1]) - whole.y0) / height))
        j1 = min(side - 1, int((max(a[1], b[1]) - whole.y0) / height))
        budget.spend((i1 - i0 + 1) * (j1 - j0 + 1))
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                buckets.setdefault((i, j), []).append(index)
    for members in buckets.values():
        budget.spend(len(members) * (len(members) - 1) // 2)
        for position, first in enumerate(members):
            a, b = segments[first]
            for second in members[position + 1 :]:
                c, d = segments[second]
                if (
                    _orientation(a, b, c) * _orientation(a, b, d) < 0
                    and _orientation(c, d, a) * _orientation(c, d, b) < 0
                ):
                    raise ValueError("zone boundaries cross; zones and rings must not overlap")


# Edges are ordered south to north. Matching shared boundaries then give
# identical intersections even when the two input rings have opposite winding.
_Edge = tuple[int, int, Point, Point]


def _scan_line(active: set[_Edge], y: float) -> set[int]:
    """Check the open intervals cut by one horizontal line through a slab."""
    cuts: dict[float, list[tuple[int, int]]] = {}
    for polygon, ring, (ax, ay), (bx, by) in active:
        x = ax + (bx - ax) * ((y - ay) / (by - ay))
        cuts.setdefault(x, []).append((polygon, ring))

    inside: dict[int, set[int]] = {}
    occupied: set[int] = set()
    seen: set[int] = set()
    # A subdivision on one side of a straight shared edge changes the
    # rounding of its intersection. Group numerical noise well below the
    # millimetre precision of trajectory inputs.
    positions = sorted(cuts)
    i = 0
    while i < len(positions):
        x = positions[i]
        events = cuts[x]
        i += 1
        while i < len(positions) and math.isclose(x, positions[i], rel_tol=4e-15, abs_tol=1e-9):
            events.extend(cuts[positions[i]])
            i += 1
        # Cross coincident edges together. An island exactly filling a
        # neighbouring ward's hole is legal; two filled exteriors are not.
        for polygon, ring in events:
            inside.setdefault(polygon, set()).symmetric_difference_update({ring})
        for polygon, _ in events:
            rings = inside[polygon]
            if rings and (0 not in rings or len(rings) > 2):
                raise ValueError("polygon hole outside its exterior or overlapping another hole")
            if len(rings) == 1:
                occupied.add(polygon)
            else:
                occupied.discard(polygon)
        if len(occupied) > 1:
            raise ValueError("zone polygons overlap; zones must not overlap")
        seen.update(occupied)
    return seen


def _check_nesting(shapes: Sequence[_Shape], budget: _Budget) -> None:
    """After excluding edge crossings, edge order is fixed between vertex heights."""
    polygons = [polygon for shape in shapes for polygon in shape.polygons]
    edges: dict[float, list[_Edge]] = {}
    for index, polygon in enumerate(polygons):
        for ring_id, ring in enumerate(polygon.rings):
            for a, b in zip(ring, ring[1:], strict=False):
                if a[1] == b[1]:
                    continue
                if a[1] > b[1]:
                    a, b = b, a
                edge = (index, ring_id, a, b)
                edges.setdefault(a[1], []).append(edge)
                edges.setdefault(b[1], []).append(edge)
    active: set[_Edge] = set()
    seen: set[int] = set()
    levels = sorted(edges)
    for start, end in zip(levels, levels[1:], strict=False):
        active.symmetric_difference_update(edges[start])
        budget.spend(len(active))
        y = (start + end) / 2
        if start < y < end:
            seen.update(_scan_line(active, y))
    if len(seen) != len(polygons):
        raise ValueError("a polygon has no usable area after subtracting holes")


# CRS --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Crs:
    epsg: int
    bounds: tuple[float, float, float, float] | None  # west, south, east, north in degrees
    to_metres: Transformer
    to_degrees: Transformer

    def check_degrees(self, lons: Sequence[float], lats: Sequence[float]) -> None:
        if count_outside_degrees(self.bounds, lons, lats):
            raise ValueError(f"coordinates lie outside the area of use of EPSG:{self.epsg}")


def count_outside_degrees(
    bounds: tuple[float, float, float, float] | None,
    lons: Sequence[float],
    lats: Sequence[float],
) -> int:
    """Count lon/lat pairs outside ``bounds`` (west, south, east, north in degrees).

    A non-finite pair is outside. ``bounds`` of ``None`` means no declared area.
    """
    if bounds is None:
        return 0
    west, south, east, north = bounds
    return sum(
        not (
            south <= lat <= north
            and (west <= lon <= east if west <= east else lon >= west or lon <= east)
        )
        for lon, lat in zip(lons, lats, strict=True)
    )


_AREA_CHUNK: Final = 65_536
_ENVELOPE_DENSIFY: Final = 101
_ENVELOPE_PAD: Final = 0.01


def _envelope(crs: _Crs) -> tuple[float, float, float, float] | None:
    """Return a padded easting/northing rectangle holding the whole area of use.

    The rectangle is convex, so a straight line between two positions in it stays
    in it. ``None`` when the CRS declares no area or the area cannot be bounded.
    """
    from pyproj.exceptions import ProjError

    if crs.bounds is None:
        return None
    try:
        x0, y0, x1, y1 = crs.to_metres.transform_bounds(*crs.bounds, densify_pts=_ENVELOPE_DENSIFY)
    except ProjError:
        return None
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)) or x0 > x1 or y0 > y1:
        return None
    pad_x = _ENVELOPE_PAD * (x1 - x0) + 1.0
    pad_y = _ENVELOPE_PAD * (y1 - y0) + 1.0
    return x0 - pad_x, y0 - pad_y, x1 + pad_x, y1 + pad_y


def count_outside_area(
    epsg: int, xs: Sequence[float], ys: Sequence[float], *, envelope_only: bool = False
) -> int:
    """Count positions in EPSG metres that lie outside the EPSG area of use.

    Uses local PROJ data only: it raises ``ValueError`` when PROJ network access is
    on. A position is outside when it is beyond a padded rectangle holding the
    projected area of use. Unless ``envelope_only``, a position inside that rectangle
    is also converted back to lon/lat, in bounded chunks with one transformer, and is
    outside when it cannot be converted or its lon/lat falls outside the area. The
    rectangle alone accepts every straight-line interpolation between accepted
    positions. Only the count is returned, never a coordinate.
    """
    if len(xs) != len(ys):
        raise ValueError("eastings and northings must have the same length")
    crs = _crs(epsg)
    if crs.bounds is None:
        return 0
    envelope = _envelope(crs)
    if envelope is None:
        if envelope_only:
            return 0
        candidates = list(range(len(xs)))
    else:
        x0, y0, x1, y1 = envelope
        candidates = [
            index
            for index, (x, y) in enumerate(zip(xs, ys, strict=True))
            if x0 <= x <= x1 and y0 <= y <= y1
        ]
    outside = len(xs) - len(candidates)
    if envelope_only:
        return outside
    from pyproj.exceptions import ProjError

    for start in range(0, len(candidates), _AREA_CHUNK):
        chunk = candidates[start : start + _AREA_CHUNK]
        try:
            lons, lats = crs.to_degrees.transform(
                [xs[index] for index in chunk], [ys[index] for index in chunk]
            )
        except ProjError:
            outside += len(chunk)
            continue
        outside += count_outside_degrees(crs.bounds, lons, lats)
    return outside


def _crs(epsg: int) -> _Crs:
    if not isinstance(epsg, int) or isinstance(epsg, bool) or not 1 <= epsg <= 999_999:
        raise ValueError("epsg must be a positive integer EPSG code")
    from pyproj import CRS, Transformer
    from pyproj.exceptions import CRSError
    from pyproj.network import is_network_enabled  # type: ignore[attr-defined, unused-ignore]

    if is_network_enabled():
        raise ValueError("Set PROJ_NETWORK=OFF before transforming study coordinates")

    try:
        crs = CRS.from_epsg(epsg)
    except CRSError:
        raise ValueError(f"EPSG:{epsg} is not a known coordinate reference system") from None
    units = {axis.unit_name for axis in crs.axis_info}
    if not crs.is_projected or len(crs.axis_info) != 2 or not units <= {"metre", "meter"}:
        raise ValueError(f"EPSG:{epsg} must be a projected coordinate system in metres")
    area = crs.area_of_use
    return _Crs(
        epsg=epsg,
        bounds=None if area is None else area.bounds,
        to_metres=Transformer.from_crs("EPSG:4326", crs, always_xy=True),
        to_degrees=Transformer.from_crs(crs, "EPSG:4326", always_xy=True),
    )


def _transform(transformer: Transformer, xs: Sequence[float], ys: Sequence[float]) -> list[Point]:
    from pyproj.exceptions import ProjError

    try:
        out_x, out_y = transformer.transform(list(xs), list(ys), errcheck=True)
    except ProjError:
        raise ValueError("zone coordinates cannot be transformed") from None
    points = [(float(x), float(y)) for x, y in zip(out_x, out_y, strict=True)]
    if not all(math.isfinite(x) and math.isfinite(y) for x, y in points):
        raise ValueError("zone coordinates cannot be transformed")
    return points


def site_coordinates(epsg: int, points: Sequence[Point]) -> list[Point]:
    """Return lon/lat only for sites in the projection's area of use."""
    crs = _crs(epsg)
    lonlat = _transform(crs.to_degrees, [p[0] for p in points], [p[1] for p in points])
    crs.check_degrees([p[0] for p in lonlat], [p[1] for p in lonlat])
    return lonlat


def _oriented(ring: list[list[float]], anticlockwise: bool) -> list[list[float]]:
    area = _signed_area([(p[0], p[1]) for p in ring])
    return ring if (area > 0) == anticlockwise else ring[::-1]


def _feature(zone_id: str, kind: str, coordinates: object) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {"zone_id": zone_id},
        "geometry": {"type": kind, "coordinates": coordinates},
    }


# Builders ----------------------------------------------------------------------------


def _grid_zones(crs: _Crs, grid: Grid) -> Zones:
    features: list[dict[str, Any]] = []
    for row in range(grid.rows):
        for column in range(grid.columns):
            x0 = grid.x_m + column * grid.size_m
            y0 = grid.y_m + row * grid.size_m
            x1, y1 = x0 + grid.size_m, y0 + grid.size_m
            corners = _transform(crs.to_degrees, (x0, x1, x1, x0, x0), (y0, y0, y1, y1, y0))
            crs.check_degrees([p[0] for p in corners], [p[1] for p in corners])
            ring = [[round(lon, 9), round(lat, 9)] for lon, lat in corners]
            features.append(_feature(_cell_id(row, column), "Polygon", [_oriented(ring, True)]))
    features.sort(key=lambda item: item["properties"]["zone_id"])
    ids = tuple(item["properties"]["zone_id"] for item in features)
    collection = {"type": "FeatureCollection", "features": features}
    return Zones(epsg=crs.epsg, ids=ids, geojson=collection, grid=grid, shapes=())


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("GeoJSON has a duplicate object key")
        result[key] = value
    return result


def _reject_constant(_: str) -> NoReturn:
    raise ValueError("GeoJSON numbers must be finite")


def _parse(geojson: bytes) -> object:
    if not isinstance(geojson, bytes):
        raise ValueError("geojson must be bytes")
    if len(geojson) > MAX_GEOJSON_BYTES:
        raise ValueError(f"GeoJSON is larger than {MAX_GEOJSON_BYTES} bytes")
    try:
        text = geojson.decode("utf-8")
        return json.loads(
            text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant
        )
    except UnicodeDecodeError:
        raise ValueError("GeoJSON must be UTF-8 text") from None
    except json.JSONDecodeError:
        raise ValueError("GeoJSON is not valid JSON") from None
    except RecursionError:
        raise ValueError("GeoJSON is nested too deeply") from None


def _object(value: object, allowed: set[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be a JSON object")
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"{what} has unsupported members {sorted(unknown)!r}")
    return value


def _ring(value: object) -> list[list[float]]:
    if not isinstance(value, list) or len(value) < 4:
        raise ValueError("a linear ring must have at least four positions")
    ring: list[list[float]] = []
    for position in value:
        if not isinstance(position, list) or len(position) not in (2, 3):
            raise ValueError("a position must have two or three numbers")
        if not all(_is_number(item) and math.isfinite(item) for item in position):
            raise ValueError("positions must contain finite numbers")
        lon, lat = float(position[0]), float(position[1])
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ValueError("positions must be longitude and latitude in degrees")
        ring.append([lon, lat])
    if ring[0] != ring[-1]:
        raise ValueError("a linear ring must end at its first position")
    if any(a == b for a, b in zip(ring, ring[1:], strict=False)):
        raise ValueError("a linear ring must not repeat consecutive positions")
    distinct = len({tuple(point) for point in ring[:-1]})
    if distinct < 3:
        raise ValueError("a linear ring must enclose a non-zero area")
    if distinct != len(ring) - 1:
        raise ValueError("a linear ring must not overlap itself at repeated vertices")
    return ring


def _polygons(geometry: object) -> tuple[str, list[list[list[list[float]]]]]:
    geometry = _object(geometry, {"type", "coordinates", "bbox"}, "a geometry")
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if kind == "Polygon":
        parts = [coordinates]
    elif kind == "MultiPolygon":
        if not isinstance(coordinates, list) or not coordinates:
            raise ValueError("a MultiPolygon needs at least one polygon")
        parts = coordinates
    else:
        raise ValueError("zone geometries must be Polygon or MultiPolygon")
    polygons: list[list[list[list[float]]]] = []
    for part in parts:
        if not isinstance(part, list) or not part:
            raise ValueError("a polygon needs an exterior ring")
        polygons.append([_ring(ring) for ring in part])
    return kind, polygons


def _geojson_zones(crs: _Crs, geojson: bytes) -> Zones:
    document = _object(_parse(geojson), {"type", "features", "bbox"}, "the GeoJSON document")
    if document.get("type") != "FeatureCollection":
        raise ValueError("GeoJSON must be a FeatureCollection")
    features = document.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError("the FeatureCollection needs at least one feature")
    if len(features) > MAX_ZONES:
        raise ValueError(f"at most {MAX_ZONES} zones are supported")
    seen: set[str] = set()
    vertices = 0
    shapes: list[_Shape] = []
    exported: list[dict[str, Any]] = []
    for raw in features:
        feature = _object(raw, {"type", "geometry", "properties", "id", "bbox"}, "a feature")
        if feature.get("type") != "Feature":
            raise ValueError("every member of features must be a Feature")
        properties = feature.get("properties")
        zone_id = properties.get("zone_id") if isinstance(properties, dict) else None
        if not isinstance(zone_id, str) or not _ZONE_ID.fullmatch(zone_id):
            raise ValueError(
                "every feature needs properties.zone_id matching [A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
            )
        if zone_id == OUTSIDE:
            raise ValueError(f"zone_id {OUTSIDE!r} is reserved")
        if zone_id in seen:
            raise ValueError(f"zone_id {zone_id!r} appears more than once")
        seen.add(zone_id)
        kind, polygons = _polygons(feature.get("geometry"))
        vertices += sum(len(ring) for polygon in polygons for ring in polygon)
        if vertices > MAX_VERTICES:
            raise ValueError(f"zones may have at most {MAX_VERTICES} positions in total")
        projected: list[_Polygon] = []
        oriented: list[list[list[list[float]]]] = []
        for polygon in polygons:
            rings: list[Ring] = []
            for ring in polygon:
                lons = [p[0] for p in ring]
                lats = [p[1] for p in ring]
                crs.check_degrees(lons, lats)
                points = tuple(_transform(crs.to_metres, lons, lats))
                if not _signed_area(points):
                    raise ValueError("a linear ring must enclose a non-zero area")
                rings.append(points)
            projected.append(_Polygon(tuple(rings), _box(rings[0])))
            oriented.append([_oriented(ring, index == 0) for index, ring in enumerate(polygon)])
        box = _box([p for polygon in projected for p in polygon.rings[0]])
        shapes.append(_Shape(zone_id, tuple(projected), box))
        exported.append(_feature(zone_id, kind, oriented[0] if kind == "Polygon" else oriented))
    budget = _Budget()
    _check_crossings([ring for shape in shapes for p in shape.polygons for ring in p.rings], budget)
    _check_nesting(shapes, budget)
    shapes.sort(key=lambda shape: shape.zone_id)
    exported.sort(key=lambda item: item["properties"]["zone_id"])
    collection = {"type": "FeatureCollection", "features": exported}
    ids = tuple(shape.zone_id for shape in shapes)
    return Zones(epsg=crs.epsg, ids=ids, geojson=collection, grid=None, shapes=tuple(shapes))


def build_zones(epsg: int, *, grid: Grid | None = None, geojson: bytes | None = None) -> Zones:
    """Build zones from exactly one of a grid in EPSG metres or WGS 84 GeoJSON bytes."""
    if (grid is None) == (geojson is None):
        raise ValueError("give exactly one of grid or geojson")
    crs = _crs(epsg)
    if grid is not None:
        if not isinstance(grid, Grid):
            raise ValueError("grid must be a Grid")
        return _grid_zones(crs, grid)
    assert geojson is not None
    return _geojson_zones(crs, geojson)


# Counting -----------------------------------------------------------------------------


def _positive_int(value: object, name: str, limit: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= limit:
        raise ValueError(f"{name} must be an integer from 1 to {limit}")
    return value


def _row(zone_id: str, ingress: str, start_us: int, counts: Counter[str]) -> dict[str, Any]:
    offered = counts["offered"]
    return {
        "zone_id": zone_id,
        "ingress": ingress,
        "bin_start_us": start_us,
        "offered": offered,
        "on_time": counts["on_time"],
        "dropped": counts["dropped"],
        "dropped_queue_full": counts["dropped_queue_full"],
        "dropped_rsu_unavailable": counts["dropped_rsu_unavailable"],
        "dropped_channel_busy": counts["dropped_channel_busy"],
        "dropped_other": counts["dropped_other"],
        "status": "complete" if offered else "no_offers",
        "on_time_rate": counts["on_time"] / offered if offered else None,
    }


def count_cells(
    outcomes: Sequence[TaskOutcome],
    mobility: MobilityTrace,
    zones: Zones,
    bin_s: int,
    duration_s: int,
) -> list[dict[str, Any]]:
    """Count tasks by creation zone, ingress and half-open creation time bin.

    A task's zone is where ``mobility`` places its vehicle at ``task.arrival_us``. Its
    bin starts at ``floor(arrival_us / bin_us) * bin_us`` microseconds. ``bin_s`` must
    divide ``duration_s`` and every task must arrive in ``[0, duration_s)``.

    Rows are sparse and disjoint, with :data:`COUNT_COLUMNS` in that order. Each
    ``(zone_id, bin_start_us)`` with offers has one row per ingress that received
    them; ``ingress`` is ``""`` for tasks that had none. A zone and bin without offers,
    ``"outside"`` included, has a single row with ``ingress=""``, zero counts,
    ``status="no_offers"`` and ``on_time_rate=None``. Rows are ordered by zone (``ids``
    then ``"outside"``), bin, then ingress. Summing rows gives the run's totals.
    """
    if not isinstance(zones, Zones):
        raise ValueError("zones must come from build_zones")
    if not isinstance(mobility, MobilityTrace):
        raise ValueError("mobility must be a MobilityTrace")
    duration = _positive_int(duration_s, "duration_s", MAX_DURATION_S)
    width = _positive_int(bin_s, "bin_s", duration)
    if duration % width:
        raise ValueError("bin_s must divide duration_s")
    bins = duration // width
    order = (*zones.ids, OUTSIDE)
    if bins > MAX_BINS or bins * len(order) > MAX_ZONE_BINS:
        raise ValueError("too many zone and time bins; use a wider bin_s or fewer zones")
    horizon_us = duration * MICROSECONDS
    bin_us = width * MICROSECONDS
    cells: dict[tuple[str, int], dict[str, Counter[str]]] = {}
    tasks: set[int] = set()
    totals: Counter[str] = Counter()
    for outcome in outcomes:
        if not isinstance(outcome, TaskOutcome):
            raise ValueError("outcomes must be TaskOutcome records")
        task = outcome.task
        if task.index in tasks:
            raise ValueError("outcomes repeat a task; each task must be counted once")
        tasks.add(task.index)
        if not 0 <= task.arrival_us < horizon_us:
            raise ValueError("a task was created outside [0, duration_s)")
        position = mobility.position(task.vehicle_id, task.arrival_us)
        if position is None:
            raise ValueError("a task was created when the trace has no position for its vehicle")
        zone_id = zones.locate(*position)
        ingress = outcome.ingress
        if ingress is None:
            ingress = ""
        elif not isinstance(ingress, str) or not _ZONE_ID.fullmatch(ingress):
            raise ValueError("an outcome has an invalid ingress identifier")
        on_time = outcome.on_time
        reason = outcome.drop_reason
        if on_time and reason is not None:
            raise ValueError("an outcome is both on time and dropped")
        counts = cells.setdefault((zone_id, task.arrival_us // bin_us), {})
        counter = counts.setdefault(ingress, Counter())
        keys = ["offered"]
        if on_time:
            keys.append("on_time")
        if reason is not None:
            keys += ["dropped", _DROP_COLUMNS.get(reason, "dropped_other")]
        counter.update(keys)
        totals.update(keys)
    rows: list[dict[str, Any]] = []
    for zone_id in order:
        for index in range(bins):
            found = cells.get((zone_id, index))
            if not found:
                rows.append(_row(zone_id, "", index * bin_us, Counter()))
                continue
            for ingress in sorted(found):
                rows.append(_row(zone_id, ingress, index * bin_us, found[ingress]))
    for column in ("offered", "on_time", "dropped"):
        if sum(row[column] for row in rows) != totals[column]:
            raise ValueError("zone counts do not reconcile with the run totals")
    if totals["offered"] != len(outcomes):
        raise ValueError("zone counts do not reconcile with the run totals")
    return rows
