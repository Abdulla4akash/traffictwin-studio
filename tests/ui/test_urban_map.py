"""Zone map of weighted urban effects, checked on a real tiny study and on edited copies."""

from __future__ import annotations

import copy
import json
from typing import Any

import plotly.graph_objects as go
import pytest
from streamlit.testing.v1 import AppTest

from traffictwin.ui import urban_map
from traffictwin.ui.urban_map import (
    NEUTRAL,
    build_map,
    effect_rules,
    label_point,
    map_figure,
    zone_effects,
)
from traffictwin.urban import api

CONDITION = (0, "independent", False)
RULES = ["least-loaded", "power-of-two"]


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    files = api.example_files()
    settings = json.loads(files["settings.json"])
    settings["policies"] = ["ingress", *RULES]
    trace, _ = api.import_local(files["mobility.csv"], files["manifest.json"])
    protocol = api.freeze_urban(
        json.dumps(settings).encode(), [trace], files["sites.csv"], classes=files["classes.csv"]
    )
    result: dict[str, Any] = api.run_urban(json.dumps(protocol).encode(), [trace])
    return result


def _ring(x0: float, y0: float, x1: float, y1: float, clockwise: bool = False) -> list[Any]:
    ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
    return ring[::-1] if clockwise else ring


def _area(xs: list[float], ys: list[float]) -> float:
    return 0.5 * sum(xs[i] * ys[i + 1] - xs[i + 1] * ys[i] for i in range(len(xs) - 1))


def _rings(trace: go.Scatter) -> list[tuple[list[float], list[float]]]:
    rings: list[tuple[list[float], list[float]]] = [([], [])]
    for x, y in zip(trace.x, trace.y, strict=True):
        if x is None:
            rings.append(([], []))
        else:
            rings[-1][0].append(x)
            rings[-1][1].append(y)
    return rings


def _zone_trace(figure: go.Figure, zone: str) -> go.Scatter:
    (trace,) = [t for t in figure.data if t.fill == "toself" and f"Zone {zone}<" in t.text]
    return trace


def _edited(report: dict[str, Any]) -> dict[str, Any]:
    """Real report with a holed zone, a two-part zone and one zone without a weighted row."""

    edited = copy.deepcopy(report)
    lon, lat = -2.9995, 53.2495
    edited["zones_geojson"] = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"zone_id": "ring"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        _ring(lon, lat, lon + 0.002, lat + 0.001),
                        # Hole given anticlockwise on purpose: the map must reorient it.
                        _ring(lon + 0.0005, lat + 0.0002, lon + 0.0015, lat + 0.0008),
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {"zone_id": "pair"},
                "geometry": {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [_ring(lon + 0.003, lat, lon + 0.004, lat + 0.001, clockwise=True)],
                        [_ring(lon + 0.005, lat, lon + 0.0055, lat + 0.0005)],
                    ],
                },
            },
            {
                "type": "Feature",
                "properties": {"zone_id": "bare"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [_ring(lon, lat + 0.002, lon + 0.001, lat + 0.003)],
                },
            },
        ],
    }
    values = {"r00c00": ("ring", 0.034), "r00c01": ("pair", None)}
    effects = []
    for row in edited["effects"]:
        if row["scope"] == "zone" and row["zone_id"] in values:
            zone, mean = values[row["zone_id"]]
            if row["stratum"] == "" and row["policy"] == "power-of-two":
                mean = -0.25 if zone == "ring" else mean
            row = {**row, "zone_id": zone, "mean": mean}
            if mean is None:
                row["status"] = "zero_denominator"
        effects.append(row)
    edited["effects"] = effects
    return edited


def test_real_report_maps_weighted_zone_differences_in_metres(report: dict[str, Any]) -> None:
    assert effect_rules(report, CONDITION) == RULES
    effects = zone_effects(report, CONDITION, "least-loaded")
    expected = {
        row["zone_id"]: row["mean"]
        for row in report["effects"]
        if row["scope"] == "zone"
        and row["stratum"] == ""
        and row["policy"] == "least-loaded"
        and (row["age_ms"], row["variant"], row["outage"]) == CONDITION
    }
    assert {zone: e.difference_pp for zone, e in effects.items()} == {
        zone: None if mean is None else mean * 100 for zone, mean in expected.items()
    }

    data = build_map(report, CONDITION, "least-loaded")
    assert data is not None and data.epsg == 32630
    assert list(data.zones) == ["r00c00", "r00c01"]
    # The synthetic example has a zero zone and an outside area without offers.
    assert data.effects["r00c01"].difference_pp == 0.0
    assert data.outside is not None and data.outside.difference_pp is None
    assert data.outside.status == "zero_denominator" and data.unmapped == ()
    xs = [p[0] for polygon in data.zones["r00c01"] for ring in polygon for p in ring]
    ys = [p[1] for polygon in data.zones["r00c01"] for ring in polygon for p in ring]
    assert min(xs) == pytest.approx(500100, abs=0.01) and max(xs) == pytest.approx(500200, abs=0.01)
    assert min(ys) == pytest.approx(5900000, abs=0.01) and max(ys) == pytest.approx(
        5900100, abs=0.01
    )
    assert [(s.site_id, round(s.x_m, 2), round(s.y_m, 2)) for s in data.sites] == [
        ("east", 500150.0, 5900050.0),
        ("west", 500050.0, 5900050.0),
    ]

    figure = map_figure(data)
    assert figure.layout.yaxis.scaleanchor == "x" and figure.layout.yaxis.scaleratio == 1
    assert "(m, EPSG:32630)" in figure.layout.xaxis.title.text
    zero = _zone_trace(figure, "r00c01")
    assert zero.fillcolor.replace(" ", "") in (NEUTRAL, "rgb(247,247,247)")
    assert not zero.fillpattern.shape
    assert "0.0 pp" in zero.text and "n = 1 blocks" in zero.text and "too_few_blocks" in zero.text
    positive = _zone_trace(figure, "r00c00")
    assert f"+{expected['r00c00'] * 100:.1f} pp" in positive.text
    assert all("outside" not in str(trace.text) for trace in figure.data)
    (sites,) = [t for t in figure.data if t.name == "Roadside site"]
    assert len(sites.x) == 2


def test_holes_multipolygons_and_missing_are_drawn_distinctly(report: dict[str, Any]) -> None:
    edited = _edited(report)
    data = build_map(edited, CONDITION, "least-loaded")
    assert data is not None
    figure = map_figure(data)

    ring = _rings(_zone_trace(figure, "ring"))
    assert len(ring) == 2
    assert _area(*ring[0]) > 0 > _area(*ring[1])  # opposite winding leaves the hole empty
    hole_x, hole_y = ring[1]
    point = label_point(data.zones["ring"])
    assert not (min(hole_x) < point[0] < max(hole_x) and min(hole_y) < point[1] < max(hole_y))

    pair = _rings(_zone_trace(figure, "pair"))
    assert len(pair) == 2 and all(_area(*part) > 0 for part in pair)

    missing = _zone_trace(figure, "pair")
    absent = _zone_trace(figure, "bare")
    filled = _zone_trace(figure, "ring")
    assert "fraction: no estimate" in missing.text and "zero_denominator" in missing.text
    assert "fraction: no effect row" in absent.text
    (labels,) = [t for t in figure.data if t.name == "Zone labels"]
    assert {"pair<br>no estimate", "bare<br>no effect row", "ring<br>+3.4 pp"} <= set(labels.text)
    assert not any("0.0 pp" in text for text in (missing.text, absent.text))
    assert missing.fillpattern.shape == "/" and absent.fillpattern.shape == "/"
    assert not filled.fillpattern.shape and "+3.4 pp" in filled.text

    other = build_map(edited, CONDITION, "power-of-two")
    assert other is not None
    assert "-25.0 pp" in _zone_trace(map_figure(other), "ring").text


def test_text_is_escaped_and_bad_rows_are_refused(report: dict[str, Any]) -> None:
    edited = _edited(report)
    edited["zones_geojson"]["features"][0]["properties"]["zone_id"] = "<img src=x>"
    for row in edited["effects"]:
        if row["zone_id"] == "ring":
            row["zone_id"] = "<img src=x>"
    data = build_map(edited, CONDITION, "least-loaded")
    assert data is not None
    texts = [str(t.text) for t in map_figure(data).data]
    assert any("&lt;img src=x&gt;" in text for text in texts)
    assert not any("<img" in text for text in texts)

    for field, value in (("mean", 1.5), ("mean", float("nan")), ("n_units", "3")):
        broken = copy.deepcopy(report)
        row = next(r for r in broken["effects"] if r["scope"] == "zone" and r["stratum"] == "")
        row[field] = value
        with pytest.raises(ValueError):
            build_map(broken, CONDITION, row["policy"])
    no_crs = copy.deepcopy(report)
    del no_crs["protocol"]["epsg"]
    with pytest.raises(ValueError, match="EPSG"):
        build_map(no_crs, CONDITION, "least-loaded")
    no_crs["protocol"]["epsg"] = 4326  # degrees would distort both axes
    with pytest.raises(ValueError, match="metres"):
        build_map(no_crs, CONDITION, "least-loaded")


def test_reports_without_zone_geometry_have_no_map(report: dict[str, Any]) -> None:
    bare = {k: v for k, v in report.items() if k != "zones_geojson"}
    assert build_map(bare, CONDITION, "least-loaded") is None
    assert effect_rules({}, CONDITION) == []
    assert zone_effects({"effects": []}, CONDITION, "least-loaded") == {}


def _page(report: dict[str, object], condition: tuple[int, str, bool]) -> None:
    from traffictwin.ui.urban_map import render_zone_map

    render_zone_map(dict(report), condition)


def test_render_offers_a_rule_selector_and_handles_mock_reports(report: dict[str, Any]) -> None:
    app = AppTest.from_function(_page, args=(report, CONDITION), default_timeout=60).run()
    assert not app.exception
    assert app.selectbox(key=urban_map.KEY).options == RULES
    assert len(app.get("plotly_chart")) == 1
    notes = " ".join(c.value for c in app.caption)
    assert "Outside all zones" in notes and "no estimate" in notes and "1 at zero" in notes

    app.selectbox(key=urban_map.KEY).select("power-of-two").run()
    assert not app.exception and len(app.get("plotly_chart")) == 1

    mock = {"effects": [row for row in report["effects"] if row["scope"] == "zone"]}
    app = AppTest.from_function(_page, args=(mock, CONDITION), default_timeout=60).run()
    assert not app.exception and "no zone geometry" in app.info[0].value
    app = AppTest.from_function(_page, args=({}, CONDITION), default_timeout=60).run()
    assert not app.exception and "no zone effects" in app.info[0].value


def test_empty_multipolygon_shows_warning_instead_of_rendering(report: dict[str, Any]) -> None:
    broken = copy.deepcopy(report)
    broken["zones_geojson"]["features"][0]["geometry"] = {"type": "MultiPolygon", "coordinates": []}
    with pytest.raises(ValueError, match="MultiPolygon"):
        build_map(broken, CONDITION, "least-loaded")
    app = AppTest.from_function(_page, args=(broken, CONDITION), default_timeout=60).run()
    assert not app.exception and not app.get("plotly_chart")
    assert "zone map is unavailable" in app.warning[0].value


def test_map_rechecks_offline_mode_before_projection(
    report: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_transform(*args: object, **kwargs: object) -> None:
        pytest.fail("Attempted to create a transformer while PROJ network access was enabled")

    monkeypatch.setattr("pyproj.network.is_network_enabled", lambda: True)
    monkeypatch.setattr("pyproj.Transformer.from_crs", unexpected_transform)
    with pytest.raises(ValueError, match="PROJ_NETWORK=OFF"):
        build_map(report, CONDITION, "least-loaded")
