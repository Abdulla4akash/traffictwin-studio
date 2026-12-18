"""Offline zone map of the weighted urban study effect for one condition and rule.

The map reads the weighted (``stratum == ""``) zone effect rows of a report from
:func:`traffictwin.urban.api.run_urban` and shows the rule-minus-baseline difference in
on-time fraction as percentage points (pp) for each named zone. Nothing is recomputed:
the value is ``mean * 100`` of the report row.

Geometry is the report's WGS 84 ``zones_geojson``, projected to the study's metric CRS
(``protocol.epsg``) so both axes are in metres at equal scale. Polygons with holes and
MultiPolygons are drawn as one closed path per zone with exterior rings anticlockwise
and holes clockwise, so a non-zero fill leaves holes empty (the same result as even-odd
for valid non-overlapping zones). Sites come from ``protocol.sites_geojson``.

The reserved zone ``"outside"`` has no geometry. Its value is stated in text, separately
from the mapped zones. A zone without an estimate is hatched and labelled "no estimate";
a zero difference is a solid neutral fill labelled "0.0 pp".

Only aggregate rows and declared site and zone identifiers are shown. No trace, vehicle,
position trail or per-journey time is read. All text placed in the figure is
HTML-escaped. No map tiles, fonts or other network resources are used.
"""

from __future__ import annotations

import html
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import streamlit as st

if TYPE_CHECKING:
    import plotly.graph_objects as go
    from pyproj import Transformer

__all__ = [
    "OUTSIDE",
    "MapData",
    "Site",
    "ZoneEffect",
    "build_map",
    "effect_rules",
    "map_figure",
    "outside_effect",
    "render_zone_map",
    "zone_effects",
]

Point = tuple[float, float]
Ring = tuple[Point, ...]
Polygon = tuple[Ring, ...]
Condition = tuple[int, str, bool]

OUTSIDE = "outside"
MAX_ZONES = 256
MAX_VERTICES = 100_000
MAX_SITES = 1_000
KEY = "urban_map_rule"
NEGATIVE = "#b2182b"
POSITIVE = "#2166ac"
NEUTRAL = "#f7f7f7"
MISSING = "#d9d9d9"
OUTLINE = "#4d4d4d"
SITE = "#111111"
SCALE = [[0.0, NEGATIVE], [0.25, "#ef8a62"], [0.5, NEUTRAL], [0.75, "#67a9cf"], [1.0, POSITIVE]]


@dataclass(frozen=True)
class ZoneEffect:
    """One weighted zone row. ``difference_pp`` is ``None`` when the report has no mean."""

    zone_id: str
    difference_pp: float | None
    lower_pp: float | None
    upper_pp: float | None
    n_units: int | None
    status: str


@dataclass(frozen=True)
class Site:
    site_id: str
    zone_id: str
    x_m: float
    y_m: float


@dataclass(frozen=True)
class MapData:
    """Everything the figure needs, already projected to metres."""

    epsg: int
    rule: str
    baseline: str
    zones: dict[str, tuple[Polygon, ...]]
    effects: dict[str, ZoneEffect]
    outside: ZoneEffect | None
    unmapped: tuple[str, ...]
    sites: tuple[Site, ...]
    statuses: dict[str, str]


# -- report rows -------------------------------------------------------------------------


def _pp(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("Zone effect values must be finite numbers or empty")
    if abs(value) > 1:
        raise ValueError("A difference in on-time fraction must lie between -1 and 1")
    return float(value) * 100


def _weighted_zone_rows(report: Mapping[str, Any], condition: Condition) -> list[Mapping[str, Any]]:
    effects = report.get("effects", [])
    if not isinstance(effects, list):
        raise ValueError("Report effects must be a list")
    rows = []
    for row in effects:
        if not isinstance(row, Mapping):
            raise ValueError("Each report effect must be an object")
        key = (row.get("age_ms"), row.get("variant"), row.get("outage"))
        if row.get("scope") == "zone" and row.get("stratum") == "" and key == tuple(condition):
            rows.append(row)
    return rows


def effect_rules(report: Mapping[str, Any], condition: Condition) -> list[str]:
    """Non-baseline rules with weighted zone rows in ``condition``, sorted."""

    return sorted({str(row.get("policy")) for row in _weighted_zone_rows(report, condition)})


def zone_effects(
    report: Mapping[str, Any], condition: Condition, rule: str
) -> dict[str, ZoneEffect]:
    """Weighted zone effects of ``rule`` in ``condition`` keyed by zone, ``outside`` included."""

    found: dict[str, ZoneEffect] = {}
    for row in _weighted_zone_rows(report, condition):
        if row.get("policy") != rule:
            continue
        zone = str(row.get("zone_id"))
        if zone in found:
            raise ValueError("The report repeats a weighted zone effect")
        units = row.get("n_units")
        if units is not None and (isinstance(units, bool) or not isinstance(units, int)):
            raise ValueError("Zone effect block counts must be whole numbers")
        found[zone] = ZoneEffect(
            zone_id=zone,
            difference_pp=_pp(row.get("mean")),
            lower_pp=_pp(row.get("lower")),
            upper_pp=_pp(row.get("upper")),
            n_units=units,
            status=str(row.get("status", "")),
        )
    return found


def outside_effect(effects: Mapping[str, ZoneEffect]) -> ZoneEffect | None:
    return effects.get(OUTSIDE)


# -- geometry ----------------------------------------------------------------------------


def _signed_area(ring: Sequence[Point]) -> float:
    return 0.5 * math.fsum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:], strict=False))


def _oriented(ring: Ring, anticlockwise: bool) -> Ring:
    return ring if (_signed_area(ring) > 0) == anticlockwise else ring[::-1]


def _lonlat_ring(value: object) -> list[Point]:
    if not isinstance(value, list) or len(value) < 4:
        raise ValueError("A zone ring needs at least four positions")
    ring: list[Point] = []
    for position in value:
        if not isinstance(position, list) or len(position) not in (2, 3):
            raise ValueError("A zone position needs two or three numbers")
        lon, lat = position[0], position[1]
        if not all(
            isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
            for v in (lon, lat)
        ):
            raise ValueError("Zone positions must be finite numbers")
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ValueError("Zone positions must be longitude and latitude in degrees")
        ring.append((float(lon), float(lat)))
    if ring[0] != ring[-1]:
        raise ValueError("A zone ring must end at its first position")
    return ring


def _feature_polygons(feature: object) -> tuple[str, list[list[list[Point]]]]:
    if not isinstance(feature, Mapping):
        raise ValueError("Each zone feature must be an object")
    properties = feature.get("properties")
    zone = properties.get("zone_id") if isinstance(properties, Mapping) else None
    geometry = feature.get("geometry")
    if not isinstance(zone, str) or not zone or not isinstance(geometry, Mapping):
        raise ValueError("Each zone feature needs a zone_id and a geometry")
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    if kind == "Polygon":
        parts = [coordinates]
    elif kind == "MultiPolygon":
        if not isinstance(coordinates, list) or not coordinates:
            raise ValueError("A MultiPolygon needs at least one polygon")
        parts = coordinates
    else:
        raise ValueError("Zone geometries must be Polygon or MultiPolygon")
    polygons = []
    for part in parts:
        if not isinstance(part, list) or not part:
            raise ValueError("A zone polygon needs an exterior ring")
        polygons.append([_lonlat_ring(ring) for ring in part])
    return zone, polygons


def _projector(epsg: int) -> Transformer:
    from pyproj import Transformer
    from pyproj.exceptions import ProjError

    from traffictwin.urban.mobility import _metric_crs, _require_local_proj

    # Network settings may have changed since the original study was frozen.
    _require_local_proj()
    try:
        return Transformer.from_crs("EPSG:4326", _metric_crs(epsg), always_xy=True)
    except ProjError:
        raise ValueError("The study coordinate reference system is not available") from None


def _project(transformer: Transformer, points: Sequence[Point]) -> Ring:
    xs, ys = transformer.transform([p[0] for p in points], [p[1] for p in points])
    ring = tuple((float(x), float(y)) for x, y in zip(xs, ys, strict=True))
    if not all(math.isfinite(v) for point in ring for v in point):
        raise ValueError("Zone positions fall outside the study coordinate reference system")
    return ring


def _collection(value: object, what: str) -> list[object]:
    if value is None:
        return []
    if not isinstance(value, Mapping) or not isinstance(value.get("features"), list):
        raise ValueError(f"The report {what} must be a GeoJSON FeatureCollection")
    features: list[object] = value["features"]
    return features


def _zones(transformer: Transformer, collection: object) -> dict[str, tuple[Polygon, ...]]:
    features = _collection(collection, "zones")
    if len(features) > MAX_ZONES:
        raise ValueError(f"The map draws at most {MAX_ZONES} zones")
    zones: dict[str, tuple[Polygon, ...]] = {}
    vertices = 0
    for feature in features:
        zone, polygons = _feature_polygons(feature)
        if zone in zones or zone == OUTSIDE:
            raise ValueError("Zone IDs must be unique and must not be 'outside'")
        vertices += sum(len(ring) for polygon in polygons for ring in polygon)
        if vertices > MAX_VERTICES:
            raise ValueError(f"The map draws at most {MAX_VERTICES} zone positions")
        projected = []
        for polygon in polygons:
            rings = [_project(transformer, ring) for ring in polygon]
            if any(not _signed_area(ring) for ring in rings):
                raise ValueError("A zone ring must enclose a non-zero area")
            exterior, *holes = rings
            projected.append(
                (_oriented(exterior, True), *(_oriented(hole, False) for hole in holes))
            )
        zones[zone] = tuple(projected)
    return dict(sorted(zones.items()))


def _sites(transformer: Transformer, collection: object) -> tuple[Site, ...]:
    features = _collection(collection, "sites")
    if len(features) > MAX_SITES:
        raise ValueError(f"The map draws at most {MAX_SITES} sites")
    sites = []
    for feature in features:
        geometry = feature.get("geometry") if isinstance(feature, Mapping) else None
        properties = feature.get("properties") if isinstance(feature, Mapping) else None
        if not isinstance(geometry, Mapping) or not isinstance(properties, Mapping):
            raise ValueError("Each site feature needs a geometry and properties")
        coordinates = geometry.get("coordinates")
        if geometry.get("type") != "Point" or not isinstance(coordinates, list):
            raise ValueError("Site geometries must be points")
        lonlat = _lonlat_ring([coordinates] * 4)[0]
        (point,) = _project(transformer, [lonlat])
        sites.append(
            Site(
                str(properties.get("site_id", "")),
                str(properties.get("zone_id", "")),
                *point,
            )
        )
    return tuple(sorted(sites, key=lambda site: site.site_id))


def build_map(report: Mapping[str, Any], condition: Condition, rule: str) -> MapData | None:
    """Project the report's zones and sites, or return ``None`` if it has no zone geometry.

    Raises ``ValueError`` for malformed geometry, rows or a missing metric CRS.
    """

    protocol = report.get("protocol")
    protocol = protocol if isinstance(protocol, Mapping) else {}
    if not _collection(report.get("zones_geojson"), "zones"):
        return None
    epsg = protocol.get("epsg")
    if isinstance(epsg, bool) or not isinstance(epsg, int) or not 1024 <= epsg <= 999_999:
        raise ValueError("The report protocol has no usable EPSG code for the zone map")
    transformer = _projector(epsg)
    zones = _zones(transformer, report["zones_geojson"])
    effects = zone_effects(report, condition, rule)
    method = report.get("method")
    meanings = method.get("statuses", {}) if isinstance(method, Mapping) else {}
    return MapData(
        epsg=epsg,
        rule=rule,
        baseline=str(report.get("baseline", "baseline")),
        zones=zones,
        effects={zone: effect for zone, effect in effects.items() if zone in zones},
        outside=outside_effect(effects),
        unmapped=tuple(sorted(set(effects) - set(zones) - {OUTSIDE})),
        sites=_sites(transformer, protocol.get("sites_geojson")),
        statuses={str(k): str(v) for k, v in meanings.items()}
        if isinstance(meanings, Mapping)
        else {},
    )


# -- figure ------------------------------------------------------------------------------


def _signed(value: float) -> str:
    text = f"{value:+.1f}"
    return "0.0" if text in ("+0.0", "-0.0") else text


def value_text(effect: ZoneEffect | None) -> str:
    if effect is None:
        return "no effect row"
    if effect.difference_pp is None:
        return "no estimate"
    return f"{_signed(effect.difference_pp)} pp"


def _hover(zone: str, effect: ZoneEffect | None, data: MapData) -> str:
    lines = [f"<b>Zone {html.escape(zone)}</b>"]
    lines.append(f"{html.escape(data.rule)} minus {html.escape(data.baseline)}")
    lines.append(f"Difference in on-time fraction: {html.escape(value_text(effect))}")
    if effect is not None:
        if effect.lower_pp is not None and effect.upper_pp is not None:
            lines.append(
                f"95% interval: {_signed(effect.lower_pp)} to {_signed(effect.upper_pp)} pp"
            )
        lines.append(f"n = {effect.n_units if effect.n_units is not None else '—'} blocks")
        meaning = data.statuses.get(effect.status, "")
        status = effect.status + (f" ({meaning})" if meaning else "")
        lines.append(f"Status: {html.escape(status)}")
    else:
        lines.append("The report has no weighted row for this zone")
    return "<br>".join(lines)


def _contains(polygon: Polygon, x: float, y: float) -> bool:
    inside = False
    for ring in polygon:
        for (x0, y0), (x1, y1) in zip(ring, ring[1:], strict=False):
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                inside = not inside
    return inside


def label_point(polygons: Sequence[Polygon]) -> Point:
    """A point inside the largest part: its centroid, else the widest span at that height."""

    polygon = max(polygons, key=lambda part: _signed_area(part[0]))
    exterior = polygon[0]
    area = _signed_area(exterior)
    cx = math.fsum(
        (a[0] + b[0]) * (a[0] * b[1] - b[0] * a[1])
        for a, b in zip(exterior, exterior[1:], strict=False)
    ) / (6 * area)
    cy = math.fsum(
        (a[1] + b[1]) * (a[0] * b[1] - b[0] * a[1])
        for a, b in zip(exterior, exterior[1:], strict=False)
    ) / (6 * area)
    if _contains(polygon, cx, cy):
        return cx, cy
    ys = sorted({p[1] for ring in polygon for p in ring})
    best: tuple[float, Point] = (-1.0, exterior[0])
    for y in [cy, *((a + b) / 2 for a, b in zip(ys, ys[1:], strict=False))]:
        cuts = sorted(
            x0 + (y - y0) * (x1 - x0) / (y1 - y0)
            for ring in polygon
            for (x0, y0), (x1, y1) in zip(ring, ring[1:], strict=False)
            if (y0 > y) != (y1 > y)
        )
        for left, right in zip(cuts[::2], cuts[1::2], strict=False):
            if right - left > best[0]:
                best = (right - left, ((left + right) / 2, y))
    return best[1]


def _path(polygons: Sequence[Polygon]) -> tuple[list[float | None], list[float | None]]:
    xs: list[float | None] = []
    ys: list[float | None] = []
    for polygon in polygons:
        for ring in polygon:
            if xs:
                xs.append(None)
                ys.append(None)
            xs.extend(p[0] for p in ring)
            ys.extend(p[1] for p in ring)
    return xs, ys


def _span(data: MapData) -> float:
    values = [
        abs(effect.difference_pp)
        for effect in data.effects.values()
        if effect.difference_pp is not None
    ]
    return max([1.0, *values])


def _colour(value: float, span: float) -> str:
    from plotly.colors import sample_colorscale

    colour: str = sample_colorscale(SCALE, [0.5 + value / (2 * span)])[0]
    return colour


def map_figure(data: MapData) -> go.Figure:
    """Filled zone map in projected metres with equal axis scale, labels and sites."""

    import plotly.graph_objects as go

    span = _span(data)
    figure = go.Figure()
    legend_missing = True
    labels: list[tuple[Point, str, str]] = []
    for zone, polygons in data.zones.items():
        effect = data.effects.get(zone)
        xs, ys = _path(polygons)
        hover = _hover(zone, effect, data)
        missing = effect is None or effect.difference_pp is None
        style: dict[str, Any]
        if missing:
            style = {
                "fillcolor": MISSING,
                "fillpattern": {"shape": "/", "fgcolor": "#737373", "size": 8, "solidity": 0.2},
                "line": {"color": OUTLINE, "width": 1, "dash": "dot"},
                "name": "No estimate (hatched)",
                "showlegend": legend_missing,
                "legendgroup": "missing",
            }
            legend_missing = False
        else:
            assert effect is not None and effect.difference_pp is not None
            style = {
                "fillcolor": _colour(effect.difference_pp, span),
                "line": {"color": OUTLINE, "width": 1},
                "name": f"Zone {html.escape(zone)}",
                "showlegend": False,
            }
        figure.add_trace(
            go.Scatter(
                x=xs,
                y=ys,
                mode="lines",
                fill="toself",
                hoveron="fills",
                hoverinfo="text",
                text=hover,
                **style,
            )
        )
        labels.append(
            (label_point(polygons), f"{html.escape(zone)}<br>{value_text(effect)}", hover)
        )
    figure.add_trace(
        go.Scatter(
            x=[point[0] for point, _, _ in labels],
            y=[point[1] for point, _, _ in labels],
            mode="text",
            text=[text for _, text, _ in labels],
            textfont={"size": 12, "color": "#1a1a1a"},
            hovertext=[hover for _, _, hover in labels],
            hoverinfo="text",
            showlegend=False,
            name="Zone labels",
        )
    )
    if data.sites:
        figure.add_trace(
            go.Scatter(
                x=[site.x_m for site in data.sites],
                y=[site.y_m for site in data.sites],
                mode="markers",
                marker={
                    "symbol": "triangle-up",
                    "size": 11,
                    "color": SITE,
                    "line": {"color": "white", "width": 1},
                },
                hovertext=[
                    f"<b>Site {html.escape(site.site_id)}</b><br>Zone {html.escape(site.zone_id)}"
                    for site in data.sites
                ],
                hoverinfo="text",
                name="Roadside site",
            )
        )
    figure.add_trace(
        go.Scatter(
            x=[None],
            y=[None],
            mode="markers",
            showlegend=False,
            hoverinfo="skip",
            marker={
                "color": [0.0],
                "cmin": -span,
                "cmax": span,
                "colorscale": SCALE,
                "showscale": True,
                "colorbar": {
                    "title": {"text": "Difference (pp)", "side": "right"},
                    "thickness": 14,
                    "ticksuffix": " pp",
                },
            },
        )
    )
    figure.update_xaxes(
        title_text=f"Easting (m, EPSG:{data.epsg})",
        tickformat=",.0f",
        showgrid=True,
        zeroline=False,
        constrain="domain",
    )
    figure.update_yaxes(
        title_text=f"Northing (m, EPSG:{data.epsg})",
        tickformat=",.0f",
        showgrid=True,
        zeroline=False,
        scaleanchor="x",
        scaleratio=1,
        constrain="domain",
    )
    figure.update_layout(
        template="plotly_white",
        height=460,
        margin={"l": 10, "r": 10, "t": 40, "b": 10},
        title={
            "text": f"{html.escape(data.rule)} minus {html.escape(data.baseline)}, "
            "weighted, percentage points",
            "font": {"size": 14},
        },
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.0, "x": 0},
        hoverlabel={"align": "left"},
    )
    return figure


# -- Streamlit ---------------------------------------------------------------------------


def _plain(text: object) -> str:
    """Escape Markdown and HTML punctuation so report text shows literally."""

    return "".join("\\" + c if c in "\\`*_{}[]()<>#+-.!|~$:" else c for c in str(text))


def _outside_note(data: MapData) -> str:
    effect = data.outside
    if effect is None:
        return "Outside all zones: the report has no row, so nothing is shown for it."
    blocks = effect.n_units if effect.n_units is not None else "—"
    return (
        f"Outside all zones (not drawn, it has no geometry): {value_text(effect)}, "
        f"n = {blocks} blocks, status {effect.status}. It counts tasks created where no "
        "zone applies."
    )


def _counts(data: MapData) -> str:
    values = [data.effects.get(zone) for zone in data.zones]
    known = [e.difference_pp for e in values if e is not None and e.difference_pp is not None]
    return (
        f"{len(data.zones)} mapped zones: {sum(v > 0 for v in known)} above zero, "
        f"{sum(v < 0 for v in known)} below zero, {sum(v == 0 for v in known)} at zero, "
        f"{len(values) - len(known)} without an estimate."
    )


def render_zone_map(report: dict[str, Any], condition: tuple[int, str, bool]) -> None:
    """Map the weighted zone effect of one non-baseline rule in ``condition``."""

    st.markdown("**Zone map of the weighted difference**")
    try:
        rules = effect_rules(report, condition)
    except ValueError as error:
        st.warning(f"The zone map is unavailable: {_plain(error)}", icon=":material/map:")
        return
    if not rules:
        st.info("This report has no zone effects for the selected condition, so no map.")
        return
    if len(rules) > 1:
        rule = str(st.selectbox("Rule compared with the baseline", rules, key=KEY))
    else:
        rule = rules[0]
    try:
        data = build_map(report, condition, rule)
    except ValueError as error:
        st.warning(f"The zone map is unavailable: {_plain(error)}", icon=":material/map:")
        return
    if data is None:
        st.info("This report has no zone geometry, so the map is not drawn.")
        return
    st.plotly_chart(
        map_figure(data),
        width="stretch",
        key="urban_map_chart",
        config={"displaylogo": False, "scrollZoom": False},
    )
    st.caption(
        "Colour shows the rule minus baseline on-time fraction × 100, in percentage points, "
        "from the weighted estimate across strata. Blue is above zero and red below. Hatched "
        "zones have no estimate, which is not zero. Axes are projected metres at equal "
        "scale. Triangles mark roadside sites."
    )
    st.caption(_plain(_counts(data)) + " " + _plain(_outside_note(data)))
    if data.unmapped:
        st.caption(
            f"{len(data.unmapped)} zone(s) have effects but no geometry, so they are not drawn."
        )
