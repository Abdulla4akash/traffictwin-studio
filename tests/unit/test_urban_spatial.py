from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError
from pyproj import Transformer

from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import MICROSECONDS, MobilityTrace, Rsu
from traffictwin.env.policies import AlwaysOffload, Ingress
from traffictwin.env.scenarios import scenario_from_mobility
from traffictwin.env.simulator import Task, TaskOutcome, simulate
from traffictwin.urban.spatial import (
    COUNT_COLUMNS,
    OUTSIDE,
    Grid,
    build_zones,
    count_cells,
)

BNG = 27700  # British National Grid, metres
X0, Y0 = 384_000.0, 398_000.0  # central Manchester
_TO_DEGREES = Transformer.from_crs(BNG, 4326, always_xy=True)

Square = list[tuple[float, float]]


def square(x: float, y: float, size: float, *, clockwise: bool = False) -> Square:
    ring = [(x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y)]
    return ring[::-1] if clockwise else ring


def lonlat(ring: Square) -> list[list[float]]:
    xs, ys = _TO_DEGREES.transform([p[0] for p in ring], [p[1] for p in ring])
    return [[float(a), float(b)] for a, b in zip(xs, ys, strict=True)]


def feature(zone_id: object, *polygons: Sequence[Square], **extra: object) -> dict[str, Any]:
    coords = [[lonlat(ring) for ring in polygon] for polygon in polygons]
    geometry = (
        {"type": "Polygon", "coordinates": coords[0]}
        if len(coords) == 1
        else {"type": "MultiPolygon", "coordinates": coords}
    )
    return {
        "type": "Feature",
        "properties": {"zone_id": zone_id, **extra},
        "geometry": geometry,
    }


def collection(*features: dict[str, Any]) -> bytes:
    return json.dumps({"type": "FeatureCollection", "features": list(features)}).encode()


def grid() -> Grid:
    return Grid(x_m=X0, y_m=Y0, size_m=100.0, columns=2, rows=1)


# Grid -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"x_m": float("nan")},
        {"size_m": float("inf")},
        {"size_m": 0.0},
        {"size_m": -1.0},
        {"columns": 0},
        {"columns": 8, "rows": 9},
        {"columns": True},
        {"x_m": "1"},
        {"rows": 2.0},
        {"x_m": 1e9},
        {"extra": 1},
    ],
)
def test_grid_rejects_bad_values(changes: dict[str, Any]) -> None:
    values: dict[str, Any] = {"x_m": X0, "y_m": Y0, "size_m": 100.0, "columns": 2, "rows": 1}
    with pytest.raises(ValidationError):
        Grid(**{**values, **changes})


def test_grid_allows_sixty_four_cells_and_is_frozen() -> None:
    value = Grid(x_m=X0, y_m=Y0, size_m=10.0, columns=8, rows=8)
    with pytest.raises(ValidationError):
        value.rows = 1  # type: ignore[misc]
    assert len(build_zones(BNG, grid=value).ids) == 64


def test_grid_cells_are_half_open() -> None:
    zones = build_zones(BNG, grid=Grid(x_m=X0, y_m=Y0, size_m=100.0, columns=2, rows=2))
    assert zones.ids == ("r00c00", "r00c01", "r01c00", "r01c01")
    assert zones.locate(X0, Y0) == "r00c00"
    assert zones.locate(X0 + 99.999, Y0 + 99.999) == "r00c00"
    assert zones.locate(X0 + 100.0, Y0) == "r00c01"
    assert zones.locate(X0, Y0 + 100.0) == "r01c00"
    assert zones.locate(X0 + 199.999, Y0 + 150.0) == "r01c01"
    assert zones.locate(X0 + 200.0, Y0) == OUTSIDE
    assert zones.locate(X0, Y0 + 200.0) == OUTSIDE
    assert zones.locate(X0 - 0.001, Y0) == OUTSIDE
    assert zones.locate(X0, Y0 - 0.001) == OUTSIDE


@pytest.mark.parametrize("point", [(float("nan"), Y0), (X0, float("inf")), (True, Y0)])
def test_locate_rejects_non_finite_positions(point: tuple[Any, Any]) -> None:
    with pytest.raises(ValueError, match="finite"):
        build_zones(BNG, grid=grid()).locate(*point)


def test_grid_geojson_is_lonlat_anticlockwise_and_stable() -> None:
    zones = build_zones(BNG, grid=grid())
    data = zones.geojson
    assert data == build_zones(BNG, grid=grid()).geojson
    assert data["type"] == "FeatureCollection"
    assert [f["properties"] for f in data["features"]] == [
        {"zone_id": "r00c00"},
        {"zone_id": "r00c01"},
    ]
    ring = data["features"][0]["geometry"]["coordinates"][0]
    assert data["features"][0]["geometry"]["type"] == "Polygon"
    assert ring[0] == ring[-1] and len(ring) == 5
    assert all(-2.3 < lon < -2.2 and 53.4 < lat < 53.5 for lon, lat in ring)
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:], strict=False))
    assert area > 0
    data["features"].clear()
    assert len(zones.geojson["features"]) == 2


@pytest.mark.parametrize("epsg", [4326, 2263, 0, -1, 999_999, True])
def test_epsg_must_be_a_projected_metric_crs(epsg: int) -> None:
    with pytest.raises(ValueError, match="EPSG|epsg"):
        build_zones(epsg, grid=grid())


def test_grid_outside_crs_area_of_use_is_rejected() -> None:
    far = Grid(x_m=-5_000_000.0, y_m=Y0, size_m=100.0, columns=1, rows=1)
    with pytest.raises(ValueError, match="area of use|transformed"):
        build_zones(BNG, grid=far)


def test_exactly_one_zone_source() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        build_zones(BNG)
    with pytest.raises(ValueError, match="exactly one"):
        build_zones(BNG, grid=grid(), geojson=collection(feature("a", [square(X0, Y0, 10)])))


# GeoJSON ----------------------------------------------------------------------------


def test_polygon_holes_and_multipolygons() -> None:
    ward = [square(X0, Y0, 300), square(X0 + 100, Y0 + 100, 100, clockwise=True)]
    parts = feature("b.2", [square(X0 + 1000, Y0, 50)], [square(X0 + 2000, Y0, 50)])
    zones = build_zones(BNG, geojson=collection(parts, feature("A-1", *[ward], name="private")))
    assert zones.ids == ("A-1", "b.2")
    assert zones.locate(X0 + 50, Y0 + 50) == "A-1"
    assert zones.locate(X0 + 150, Y0 + 150) == OUTSIDE  # in the hole
    assert zones.locate(X0 + 250, Y0 + 250) == "A-1"
    assert zones.locate(X0 + 1025, Y0 + 25) == "b.2"
    assert zones.locate(X0 + 2025, Y0 + 25) == "b.2"
    assert zones.locate(X0 + 1500, Y0 + 25) == OUTSIDE
    assert zones.locate(X0 + 301, Y0 + 50) == OUTSIDE


def test_geojson_export_is_sorted_oriented_and_drops_other_properties() -> None:
    clockwise = feature("z", [square(X0, Y0, 300, clockwise=True), square(X0 + 100, Y0 + 100, 50)])
    zones = build_zones(BNG, geojson=collection(clockwise, feature("a", [square(X0 + 900, Y0, 9)])))
    data = zones.geojson
    assert [f["properties"] for f in data["features"]] == [{"zone_id": "a"}, {"zone_id": "z"}]
    assert "private" not in json.dumps(data)

    def area(ring: list[list[float]]) -> float:
        return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:], strict=False))

    exterior, hole = data["features"][1]["geometry"]["coordinates"]
    assert area(exterior) > 0 > area(hole)


def test_shared_edges_assign_each_point_to_exactly_one_zone() -> None:
    left = feature("left", [square(X0, Y0, 100)])
    right = feature("right", [square(X0 + 100, Y0, 100)])
    above = feature(
        "above",
        [
            [
                (X0, Y0 + 100),
                (X0 + 200, Y0 + 100),
                (X0 + 200, Y0 + 200),
                (X0 + 100, Y0 + 200),
                (X0, Y0 + 200),
                (X0, Y0 + 100),
            ]
        ],
    )
    zones = build_zones(BNG, geojson=collection(left, right, above))
    # Points sampled from the projected shared vertices themselves.
    ring = zones._shapes[1].polygons[0].rings[0]  # "left"
    corner, shared = ring[1], ring[2]
    # The lower corner is on the outer boundary, so only interior edge points are tested.
    for t in (0.001, 0.25, 0.5, 0.999):
        x = corner[0] + t * (shared[0] - corner[0])
        y = corner[1] + t * (shared[1] - corner[1])
        assert zones.locate(x, y) in ("left", "right")
    assert zones.locate(*shared) in ("above", "left", "right")


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (b"{", "valid JSON"),
        (b'{"type": "FeatureCollection", "features": [], "type": "x"}', "duplicate"),
        (b'{"type": "FeatureCollection", "features": []}', "at least one"),
        (b'{"type": "Feature"}', "FeatureCollection"),
        (b'{"type": "FeatureCollection", "features": [], "crs": {}}', "unsupported"),
        (b"\xff", "UTF-8"),
    ],
)
def test_malformed_documents_are_rejected(document: bytes, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        build_zones(BNG, geojson=document)


def _with_coords(coordinates: object, kind: str = "Polygon") -> bytes:
    item = {
        "type": "Feature",
        "properties": {"zone_id": "a"},
        "geometry": {"type": kind, "coordinates": coordinates},
    }
    return json.dumps({"type": "FeatureCollection", "features": [item]}).encode()


def test_bad_rings_and_positions_are_rejected() -> None:
    good = lonlat(square(X0, Y0, 100))
    cases: list[tuple[bytes, str]] = [
        (_with_coords([good[:-1]]), "end at its first"),
        (_with_coords([good[:3]]), "four"),
        (_with_coords([[good[0], good[1], good[1], good[2], good[0]]]), "repeat"),
        (_with_coords([[good[0], good[1], good[0], good[1], good[0]]]), "non-zero area"),
        (_with_coords([[[200.0, 0.0], *good[1:-1], [200.0, 0.0]]]), "longitude"),
        (_with_coords([[[True, 53.0], *good[1:-1], [True, 53.0]]]), "finite"),
        (_with_coords([[[-2.2], *good[1:]]]), "two or three"),
        (_with_coords([good], "Point"), "Polygon or MultiPolygon"),
        (_with_coords([], "MultiPolygon"), "at least one polygon"),
        (_with_coords([]), "exterior"),
        (
            _with_coords([[[2.35, 48.85], [2.36, 48.85], [2.36, 48.86], [2.35, 48.85]]]),
            "area of use",
        ),
    ]
    for document, message in cases:
        with pytest.raises(ValueError, match=message):
            build_zones(BNG, geojson=document)
    nan = json.dumps([good]).replace(str(good[0][0]), "NaN", 1)
    infinite = json.dumps([good]).replace(str(good[0][0]), "1e999", 1)
    for text in (nan, infinite):
        document = _with_coords([[0]]).replace(b"[[0]]", text.encode())
        with pytest.raises(ValueError, match="finite"):
            build_zones(BNG, geojson=document)


@pytest.mark.parametrize("zone_id", ["outside", "", "-a", "a b", "é", 7, None, "x" * 65])
def test_zone_ids_must_be_safe_and_not_reserved(zone_id: object) -> None:
    with pytest.raises(ValueError, match="zone_id"):
        build_zones(BNG, geojson=collection(feature(zone_id, [square(X0, Y0, 10)])))


def test_duplicate_zone_ids_are_rejected() -> None:
    first = feature("a", [square(X0, Y0, 10)])
    second = feature("a", [square(X0 + 100, Y0, 10)])
    with pytest.raises(ValueError, match="more than once"):
        build_zones(BNG, geojson=collection(first, second))


@pytest.mark.parametrize(
    "polygons",
    [
        # crossing boundaries
        [[square(X0, Y0, 100)], [square(X0 + 50, Y0 + 50, 100)]],
        # one zone inside another
        [[square(X0, Y0, 300)], [square(X0 + 100, Y0 + 100, 50)]],
        # identical zones
        [[square(X0, Y0, 100)], [square(X0, Y0, 100)]],
    ],
)
def test_overlapping_zones_are_rejected(polygons: list[list[Square]]) -> None:
    features = [feature(f"z{i}", polygon) for i, polygon in enumerate(polygons)]
    with pytest.raises(ValueError, match="overlap"):
        build_zones(BNG, geojson=collection(*features))


def test_zone_inside_another_zones_hole_is_allowed() -> None:
    ring = feature("ring", [square(X0, Y0, 300), square(X0 + 100, Y0 + 100, 100)])
    island = feature("island", [square(X0 + 100, Y0 + 100, 100)])
    zones = build_zones(BNG, geojson=collection(ring, island))
    assert zones.locate(X0 + 150, Y0 + 150) == "island"
    assert zones.locate(X0 + 50, Y0 + 150) == "ring"


@pytest.mark.parametrize(
    "rings",
    [
        # self-intersecting bow tie
        [[(X0, Y0), (X0 + 100, Y0 + 100), (X0 + 100, Y0), (X0, Y0 + 100), (X0, Y0)]],
        # hole outside its exterior
        [square(X0, Y0, 100), square(X0 + 500, Y0, 10)],
        # hole crossing its exterior
        [square(X0, Y0, 100), square(X0 + 50, Y0 + 50, 100)],
        # nested holes
        [square(X0, Y0, 300), square(X0 + 50, Y0 + 50, 200), square(X0 + 100, Y0 + 100, 50)],
    ],
)
def test_malformed_topology_is_rejected(rings: list[Square]) -> None:
    with pytest.raises(ValueError, match="cross|hole|overlap"):
        build_zones(BNG, geojson=collection(feature("a", rings)))


def test_overlapping_multipolygon_parts_are_rejected() -> None:
    zone = feature("a", [square(X0, Y0, 300)], [square(X0 + 100, Y0 + 100, 50)])
    with pytest.raises(ValueError, match="overlap"):
        build_zones(BNG, geojson=collection(zone))


def test_size_and_count_bounds() -> None:
    with pytest.raises(ValueError, match="larger"):
        build_zones(BNG, geojson=b" " * (16 * 1024 * 1024 + 1))
    many = [feature(f"z{i}", [square(X0 + 20 * i, Y0, 10)]) for i in range(257)]
    with pytest.raises(ValueError, match="at most 256"):
        build_zones(BNG, geojson=collection(*many))
    with pytest.raises(ValueError, match="bytes"):
        build_zones(BNG, geojson="{}")  # type: ignore[arg-type]


# Counting ---------------------------------------------------------------------------


def trace() -> MobilityTrace:
    # "mover" is in r00c00 for [0 s, 2 s) then r00c01 for [2 s, 4 s); "still" stays outside.
    return MobilityTrace(
        source="test",
        step_us=MICROSECONDS,
        times_us={"mover": (0, 2 * MICROSECONDS, 3 * MICROSECONDS), "still": (0, 3 * MICROSECONDS)},
        xs_m={"mover": (X0 + 10, X0 + 150, X0 + 150), "still": (X0 - 10, X0 - 10)},
        ys_m={"mover": (Y0 + 10, Y0 + 10, Y0 + 10), "still": (Y0, Y0)},
    )


def outcome(
    index: int,
    vehicle: str,
    arrival_s: float,
    *,
    ingress: str | None = "rsu-1",
    on_time: bool = False,
    drop: str | None = None,
) -> TaskOutcome:
    task = Task(index, f"t{index}", vehicle, "c", int(arrival_s * MICROSECONDS), 50_000, 1, 1)
    result = TaskOutcome(task, decision="v2i" if ingress else "local", ingress=ingress)
    result.drop_reason = drop
    if on_time:
        result.completion_us = task.arrival_us + 1
    return result


def by_key(rows: list[dict[str, Any]]) -> dict[tuple[str, str, int], dict[str, Any]]:
    return {(r["zone_id"], r["ingress"], r["bin_start_us"]): r for r in rows}


def test_counts_by_creation_zone_bin_and_ingress() -> None:
    zones = build_zones(BNG, grid=grid())
    outcomes = [
        outcome(0, "mover", 0.0, on_time=True),
        outcome(1, "mover", 1.999999, drop="queue_full"),  # still in r00c00 and bin 0
        outcome(2, "mover", 2.0, ingress=None, on_time=True),  # moved, new bin
        outcome(3, "mover", 3.5, ingress="rsu-2", drop="rsu_unavailable"),
        outcome(4, "mover", 3.0, ingress="rsu-2", drop="channel_busy"),
        outcome(5, "still", 0.5, drop="some_new_reason"),
    ]
    rows = count_cells(outcomes, trace(), zones, 2, 4)
    assert all(tuple(row) == COUNT_COLUMNS for row in rows)
    cells = by_key(rows)
    assert list(cells) == [
        ("r00c00", "rsu-1", 0),
        ("r00c00", "", 2 * MICROSECONDS),
        ("r00c01", "", 0),
        ("r00c01", "", 2 * MICROSECONDS),
        ("r00c01", "rsu-2", 2 * MICROSECONDS),
        (OUTSIDE, "rsu-1", 0),
        (OUTSIDE, "", 2 * MICROSECONDS),
    ]
    first = cells[("r00c00", "rsu-1", 0)]
    assert (first["offered"], first["on_time"], first["dropped"]) == (2, 1, 1)
    assert first["dropped_queue_full"] == 1 and first["on_time_rate"] == 0.5
    assert first["status"] == "complete"
    local = cells[("r00c01", "", 2 * MICROSECONDS)]
    assert (local["offered"], local["on_time"], local["on_time_rate"]) == (1, 1, 1.0)
    busy = cells[("r00c01", "rsu-2", 2 * MICROSECONDS)]
    assert busy["dropped"] == 2
    assert busy["dropped_rsu_unavailable"] == busy["dropped_channel_busy"] == 1
    assert busy["on_time_rate"] == 0.0
    assert cells[(OUTSIDE, "rsu-1", 0)]["dropped_other"] == 1
    for key in [
        ("r00c00", "", 2 * MICROSECONDS),
        ("r00c01", "", 0),
        (OUTSIDE, "", 2 * MICROSECONDS),
    ]:
        empty = cells[key]
        assert empty["status"] == "no_offers" and empty["on_time_rate"] is None
        assert empty["offered"] == empty["on_time"] == empty["dropped"] == 0
    assert sum(row["offered"] for row in rows) == len(outcomes)
    assert sum(row["dropped"] for row in rows) == 4


def test_no_offers_gives_one_empty_row_per_zone_and_bin() -> None:
    zones = build_zones(BNG, grid=grid())
    rows = count_cells([], trace(), zones, 1, 3)
    assert [(r["zone_id"], r["bin_start_us"]) for r in rows] == [
        (zone, second * MICROSECONDS)
        for zone in ("r00c00", "r00c01", OUTSIDE)
        for second in range(3)
    ]
    assert {r["status"] for r in rows} == {"no_offers"} and {r["ingress"] for r in rows} == {""}


def test_counts_with_geojson_hole_use_outside() -> None:
    ward = feature("ward", [square(X0, Y0, 300), square(X0 + 100, Y0 + 100, 100)])
    zones = build_zones(BNG, geojson=collection(ward))
    mobility = MobilityTrace(
        source="test",
        step_us=MICROSECONDS,
        times_us={"a": (0,), "b": (0,)},
        xs_m={"a": (X0 + 150,), "b": (X0 + 50,)},
        ys_m={"a": (Y0 + 150,), "b": (Y0 + 50,)},
    )
    rows = count_cells([outcome(0, "a", 0.1), outcome(1, "b", 0.2)], mobility, zones, 1, 1)
    assert [(r["zone_id"], r["offered"]) for r in rows] == [("ward", 1), (OUTSIDE, 1)]


@pytest.mark.parametrize(
    ("outcomes", "bin_s", "duration_s", "message"),
    [
        ([outcome(0, "mover", 4.0)], 2, 4, r"\[0, duration_s\)"),
        ([outcome(0, "secret-car", 0.0)], 2, 4, "no position"),
        ([outcome(0, "still", 3.9)], 2, 4, None),
        ([outcome(0, "mover", 0.0), outcome(0, "mover", 1.0)], 2, 4, "once"),
        ([outcome(0, "mover", 0.0, ingress="")], 2, 4, "ingress"),
        ([outcome(0, "mover", 0.0, on_time=True, drop="queue_full")], 2, 4, "both"),
        ([], 3, 4, "divide"),
        ([], 0, 4, "bin_s"),
        ([], True, 4, "bin_s"),
        ([], 5, 4, "bin_s"),
        ([], 1, 0, "duration_s"),
        ([], 1, 4.0, "duration_s"),
    ],
)
def test_count_rejects_bad_inputs_without_leaking_identities(
    outcomes: list[TaskOutcome], bin_s: int, duration_s: int, message: str | None
) -> None:
    zones = build_zones(BNG, grid=grid())
    if message is None:
        count_cells(outcomes, trace(), zones, bin_s, duration_s)
        return
    with pytest.raises(ValueError, match=message) as error:
        count_cells(outcomes, trace(), zones, bin_s, duration_s)
    assert "secret-car" not in str(error.value) and "mover" not in str(error.value)


def test_too_many_bins_are_rejected() -> None:
    zones = build_zones(BNG, grid=Grid(x_m=X0, y_m=Y0, size_m=1.0, columns=8, rows=8))
    with pytest.raises(ValueError, match="too many"):
        count_cells([], trace(), zones, 1, 20_000)


def test_simulated_run_reconciles_exactly() -> None:
    mobility = grid_mobility(
        vehicles=12, blocks=2, spacing_m=100, speed_m_s=10, duration_s=20, seed=3
    )
    rsus = (Rsu(rsu_id="a", x_m=0.0, y_m=0.0), Rsu(rsu_id="b", x_m=200.0, y_m=200.0))
    scenario = scenario_from_mobility(
        "s", mobility, rsus, duration_s=20, arrival_rate_per_vehicle_s=2.0
    )
    run = simulate(scenario, seed=1, vehicle_policy=AlwaysOffload(), placement=Ingress())
    zones = build_zones(3857, grid=Grid(x_m=0.0, y_m=0.0, size_m=100.0, columns=2, rows=1))
    rows = count_cells(run.outcomes, mobility, zones, 5, 20)
    total = len(run.outcomes)
    assert total > 100
    assert sum(r["offered"] for r in rows) == total
    assert sum(r["on_time"] for r in rows) == sum(o.on_time for o in run.outcomes)
    assert sum(r["dropped"] for r in rows) == sum(o.drop_reason is not None for o in run.outcomes)
    for row in rows:
        parts = (
            "dropped_queue_full",
            "dropped_rsu_unavailable",
            "dropped_channel_busy",
            "dropped_other",
        )
        assert row["dropped"] == sum(row[name] for name in parts)
    assert {r["zone_id"] for r in rows} == {"r00c00", "r00c01", OUTSIDE}
    assert len({(r["zone_id"], r["ingress"], r["bin_start_us"]) for r in rows}) == len(rows)
    assert {r["ingress"] for r in rows if r["offered"]} <= {"a", "b", ""}
    text = json.dumps(rows)
    assert "veh-" not in text
    assert rows == count_cells(run.outcomes, mobility, zones, 5, 20)


def test_ambiguous_polygons_fail_before_sampling_any_points() -> None:
    box = square(X0, Y0, 200)
    hole = square(X0 + 50, Y0 + 50, 100)
    for bad in (
        collection(feature("one", [box]), feature("two", [box[::-1]])),
        collection(feature("one", [box, hole, hole[::-1]])),
        collection(feature("one", [box]), feature("two", [[box[0], box[1], box[2], box[0]]])),
    ):
        with pytest.raises(ValueError, match="hole|overlap"):
            build_zones(BNG, geojson=bad)


def test_cross_meridian_area_and_out_of_region_sites() -> None:
    from traffictwin.urban.spatial import site_coordinates

    with pytest.raises(ValueError, match="area of use"):
        site_coordinates(BNG, [(1_500_000.0, 2_500_000.0)])
    island = feature("test", [square(X0, Y0, 200)])
    island["geometry"]["coordinates"] = [[[0, -18], [0, -17], [1, -17], [0, -18]]]
    with pytest.raises(ValueError, match="area of use"):
        build_zones(3460, geojson=collection(island))


def test_subdivision_on_diagonal_shared_boundary_is_not_an_overlap() -> None:
    from traffictwin.urban.spatial import _scan_line

    # At y=1, 49*(1/49) differs from 2*(1/2) by one floating point step.
    edges = {
        (0, 0, (-1.0, 0.0), (-1.0, 49.0)),
        (0, 0, (0.0, 0.0), (2.0, 2.0)),
        (1, 0, (0.0, 0.0), (49.0, 49.0)),
        (1, 0, (51.0, 0.0), (51.0, 49.0)),
    }
    assert _scan_line(edges, 1.0) == {0, 1}
