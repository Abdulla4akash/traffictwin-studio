"""Resolve a chart click by index in the frame sent to the browser."""

from __future__ import annotations

from collections.abc import Mapping


def vehicle_hit(event: object, names: tuple[str, ...]) -> str | None:
    """Ignore path hits, deselection and unknown markers. Never trust client labels."""

    if not isinstance(event, Mapping):
        return None
    selection = event.get("selection")
    if not isinstance(selection, Mapping):
        return None
    points = selection.get("points")
    if not isinstance(points, list) or not points or not isinstance(points[-1], Mapping):
        return None
    hit = points[-1]
    index = hit.get("point_index")
    curve = hit.get("curve_number")
    if (
        type(curve) is not int
        or curve != 1
        or type(index) is not int
        or not 0 <= index < len(names)
    ):
        return None
    return names[index]
