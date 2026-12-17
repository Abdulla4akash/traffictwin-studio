"""Mobility inputs: a seeded synthetic grid and recorded SUMO floating car data."""

from __future__ import annotations

import math
import random
from pathlib import Path

from defusedxml import ElementTree

from traffictwin.env.model import MICROSECONDS, MobilityTrace

_DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def grid_mobility(
    *,
    vehicles: int,
    blocks: int,
    spacing_m: int,
    speed_m_s: int,
    duration_s: int,
    seed: int = 0,
) -> MobilityTrace:
    """Move vehicles along a square street grid at constant speed, one sample per second.

    All positions are whole metres. A vehicle turns at random at each junction and
    does not reverse unless it has no other way to go.
    """

    if vehicles < 1 or blocks < 1 or duration_s < 1:
        raise ValueError("vehicles, blocks and duration_s must be positive")
    if speed_m_s < 1 or spacing_m % speed_m_s:
        raise ValueError("spacing_m must be a positive multiple of speed_m_s")
    rng = random.Random(f"traffictwin.env|grid|{seed}")  # noqa: S311 - simulation, not security
    limit = blocks * spacing_m
    times = tuple(second * MICROSECONDS for second in range(duration_s))
    times_us: dict[str, tuple[int, ...]] = {}
    xs_m: dict[str, tuple[float, ...]] = {}
    ys_m: dict[str, tuple[float, ...]] = {}
    for number in range(vehicles):
        x = rng.randrange(blocks + 1) * spacing_m
        y = rng.randrange(blocks + 1) * spacing_m
        heading = (0, 0)
        xs: list[float] = []
        ys: list[float] = []
        for _ in range(duration_s):
            xs.append(float(x))
            ys.append(float(y))
            if x % spacing_m == 0 and y % spacing_m == 0:
                options = [
                    step
                    for step in _DIRECTIONS
                    if 0 <= x + step[0] * spacing_m <= limit
                    and 0 <= y + step[1] * spacing_m <= limit
                ]
                forward = [step for step in options if step != (-heading[0], -heading[1])]
                heading = rng.choice(forward or options)
            x += heading[0] * speed_m_s
            y += heading[1] * speed_m_s
        vehicle = f"veh-{number:04d}"
        times_us[vehicle] = times
        xs_m[vehicle] = tuple(xs)
        ys_m[vehicle] = tuple(ys)
    return MobilityTrace(
        source=f"synthetic_grid(seed={seed})",
        step_us=MICROSECONDS,
        times_us=times_us,
        xs_m=xs_m,
        ys_m=ys_m,
    )


def _finite(element: object, name: str, what: str) -> float:
    """Return attribute ``name`` as a finite number, or explain which value is wrong."""

    attributes = getattr(element, "attrib", {})
    if name not in attributes:
        raise ValueError(f"{what} has no {name!r} attribute")
    text = attributes[name]
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{what} has {name}={text!r}, which is not a number") from None
    if not math.isfinite(value):
        raise ValueError(f"{what} has {name}={text!r}; values must be finite numbers")
    return value


def load_fcd(path: str | Path, *, max_samples: int = 5_000_000) -> MobilityTrace:
    """Read vehicle positions from a SUMO floating car data (FCD) XML file.

    Only ``time``, ``id``, ``x`` and ``y`` are used. The file must use metre
    coordinates (the SUMO default) and a constant time step. Times are shifted so
    that the first time step in the file is time zero. Every time and position must
    be a finite number; anything else raises ``ValueError`` naming the bad value.
    """

    source = Path(path)
    times: dict[str, list[int]] = {}
    xs: dict[str, list[float]] = {}
    ys: dict[str, list[float]] = {}
    frame_times: list[int] = []
    samples = 0
    try:
        for _, element in ElementTree.iterparse(source, events=("end",)):
            if element.tag != "timestep":
                continue
            time_s = _finite(element, "time", f"time step {len(frame_times) + 1}")
            time_us = round(time_s * MICROSECONDS)
            if frame_times and time_us <= frame_times[-1]:
                raise ValueError("FCD time steps must advance")
            frame_times.append(time_us)
            for vehicle in element.iter("vehicle"):
                identifier = vehicle.attrib["id"]
                what = f"vehicle {identifier!r} at time {element.attrib['time']}"
                x_m = _finite(vehicle, "x", what)
                y_m = _finite(vehicle, "y", what)
                times.setdefault(identifier, []).append(time_us)
                xs.setdefault(identifier, []).append(x_m)
                ys.setdefault(identifier, []).append(y_m)
                samples += 1
                if samples > max_samples:
                    raise ValueError(f"FCD file has more than {max_samples} vehicle samples")
            element.clear()
    except (KeyError, ValueError, OverflowError, ElementTree.ParseError) as exc:
        raise ValueError(f"cannot read FCD file {source.name}: {exc}") from exc
    if len(frame_times) < 2:
        raise ValueError("FCD file needs at least two time steps")
    steps = {later - earlier for earlier, later in zip(frame_times, frame_times[1:], strict=False)}
    if len(steps) != 1:
        raise ValueError("FCD time steps must be evenly spaced")
    if not times:
        raise ValueError("FCD file has no vehicles")
    start = frame_times[0]
    return MobilityTrace(
        source=f"sumo_fcd({source.name})",
        step_us=steps.pop(),
        times_us={key: tuple(time - start for time in value) for key, value in times.items()},
        xs_m={key: tuple(value) for key, value in xs.items()},
        ys_m={key: tuple(value) for key, value in ys.items()},
    )
