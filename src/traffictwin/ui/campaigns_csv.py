"""Bounded CSV input for campaign records and RSU observations."""

import csv
import io
import re
from collections.abc import Iterator

MAX_CHARS = 1_000_000
MAX_ROWS = 10_000


def rows(text: str, header: str) -> Iterator[tuple[int, list[str]]]:
    if len(text) > MAX_CHARS:
        raise ValueError(f"Limit input to {MAX_CHARS:,} characters.")
    reader = csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    fields = header.split(",")
    try:
        if next(reader, None) != fields:
            raise ValueError(f"Use this exact CSV header: {header}")
        count = 0
        for row in reader:
            if not row:
                continue
            count += 1
            if count > MAX_ROWS:
                raise ValueError(f"Limit input to {MAX_ROWS:,} rows.")
            if len(row) != len(fields):
                raise ValueError(f"Line {reader.line_num} needs {len(fields)} fields.")
            yield reader.line_num, [value.strip() for value in row]
        if not count:
            raise ValueError("Include at least one data row.")
    except csv.Error as exc:
        raise ValueError(f"Malformed CSV near line {reader.line_num}.") from exc


def identifier(value: str, line: int) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value):
        raise ValueError(f"Line {line} needs an ID like north-1 (1–64 characters).")
    return value


def count_value(value: str, line: int) -> int:
    if not re.fullmatch(r"[0-9]{1,15}", value):
        raise ValueError(f"Line {line} needs a nonnegative integer of up to 15 digits.")
    return int(value)


def measure(value: str, line: int) -> float:
    if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,12})?", value):
        raise ValueError(f"Line {line} needs a nonnegative decimal (e.g. 1.25).")
    return float(value)
