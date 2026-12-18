"""Strict, unit-labelled roadside and demand tables for local studies."""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import ConfigDict, Field

from traffictwin.env.model import Rsu, TaskClass
from traffictwin.env.scenarios import DEFAULT_TASK_CLASSES

SITE_HEADER = (
    "site_id",
    "x_m",
    "y_m",
    "coverage_m",
    "units",
    "max_units",
    "unit_speed_mcycles_s",
    "waiting_spaces",
)
CLASS_HEADER = ("name", "cycles", "size_bytes", "deadline_ms", "weight")
ZoneId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]


class Site(Rsu):
    """Optional zone declaration checks site location, never task location."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, hide_input_in_errors=True)
    x_m: float = Field(ge=-100_000_000, le=100_000_000)
    y_m: float = Field(ge=-100_000_000, le=100_000_000)
    coverage_m: float = Field(gt=0, le=1_000_000)
    units: int = Field(ge=1, le=64)
    max_units: int = Field(ge=1, le=64)
    unit_speed_mcycles_s: int = Field(ge=1, le=1_000_000_000)
    waiting_spaces: int = Field(ge=0, le=1_000_000)
    zone_id: ZoneId | None = None

    def as_rsu(self) -> Rsu:
        return Rsu.model_validate(self.model_dump(exclude={"zone_id"}), strict=True)


class Demand(TaskClass):
    """Bound extreme inputs before constructing the simulator's event queue."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, hide_input_in_errors=True)
    cycles: int = Field(ge=1, le=10**15)
    size_bytes: int = Field(ge=0, le=10**12)
    deadline_ms: int = Field(ge=1, le=86_400_000)
    weight: float = Field(gt=0, le=1)
    cycles_distribution: Literal["fixed", "exponential"] = "fixed"


def _table(
    raw: bytes, required: tuple[str, ...], optional: str, limit: int
) -> Iterator[tuple[int, dict[str, str]]]:
    if len(raw) > 256_000:
        raise ValueError("Study table exceeds 256 kB")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        fields = next(reader, [])
        expected = set(required)
        if len(fields) != len(set(fields)) or set(fields) not in (expected, expected | {optional}):
            raise ValueError(f"Expected columns {', '.join(required)} and optional {optional}")
        seen = 0
        for seen, values in enumerate(reader, 1):
            if seen > limit:
                raise ValueError(f"At most {limit} rows are supported in this table")
            if len(values) != len(fields) or any(v.strip() != v for v in values):
                raise ValueError(f"Invalid width or padding at row {seen + 1}")
            yield seen + 1, dict(zip(fields, values, strict=True))
        if not seen:
            raise ValueError("Provide at least one row after the table header")
    except (UnicodeError, csv.Error) as exc:
        raise ValueError("Use a UTF-8 CSV with complete rows") from exc


def _integer(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,16}", value):
        raise ValueError("Expected a non-negative integer")
    return int(value)


def _number(value: str) -> float:
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", value):
        raise ValueError("Expected a number")
    return float(value)


def parse_sites(raw: bytes) -> tuple[Site, ...]:
    sites: list[Site] = []
    for line, row in _table(raw, SITE_HEADER, "zone_id", 64):
        try:
            site = Site(
                rsu_id=row["site_id"],
                x_m=_number(row["x_m"]),
                y_m=_number(row["y_m"]),
                coverage_m=_number(row["coverage_m"]),
                units=_integer(row["units"]),
                max_units=_integer(row["max_units"]),
                unit_speed_mcycles_s=_integer(row["unit_speed_mcycles_s"]),
                waiting_spaces=_integer(row["waiting_spaces"]),
                zone_id=row.get("zone_id") or None,
            )
        except ValueError:
            raise ValueError(f"Invalid site, capacity or metric location at row {line}") from None
        sites.append(site)
    if len({s.rsu_id for s in sites}) != len(sites) or len({(s.x_m, s.y_m) for s in sites}) != len(
        sites
    ):
        raise ValueError("Each site needs a unique identifier and position")
    return tuple(sites)


def parse_classes(raw: bytes | None) -> tuple[Demand, ...]:
    if raw is None:
        return tuple(Demand.model_validate(c.model_dump()) for c in DEFAULT_TASK_CLASSES)
    classes: list[Demand] = []
    for line, row in _table(raw, CLASS_HEADER, "cycles_distribution", 16):
        try:
            item = Demand.model_validate(
                {
                    "name": row["name"],
                    "cycles": _integer(row["cycles"]),
                    "size_bytes": _integer(row["size_bytes"]),
                    "deadline_ms": _integer(row["deadline_ms"]),
                    "weight": _number(row["weight"]),
                    "cycles_distribution": row.get("cycles_distribution", "fixed"),
                }
            )
        except ValueError:
            raise ValueError(f"Invalid task class at row {line}") from None
        classes.append(item)
    if len({c.name for c in classes}) != len(classes):
        raise ValueError("Task class names must be unique")
    if not math.isclose(math.fsum(c.weight for c in classes), 1.0, rel_tol=0, abs_tol=1e-10):
        raise ValueError("Task class weights must sum to one")
    return tuple(classes)
