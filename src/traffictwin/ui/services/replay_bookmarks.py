"""Session bookmarks for linked baseline/variation replay, with a small versioned file.

A bookmark records one exact shared-clock time plus the independent vehicle choice
on each side, and an optional short plain-text label and note. Bookmarks belong to
one exact fingerprinted source pair: a saved file reopens only for the same
baseline and variation content, in the same roles, and every bookmark must still
fall inside the replay range and name vehicles recorded on its own side.

Labels and notes are user text. They are never logged, never included in error
messages, and must be rendered as plain text, not markdown or HTML.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.paired_replay import PairedReplay

BOOKMARK_SCHEMA: Final = "traffictwin.paired_replay_bookmarks"
BOOKMARK_VERSION: Final = 1
MAX_BOOKMARKS = 50
MAX_LABEL_CHARS = 60
MAX_NOTE_CHARS = 280
MAX_VEHICLE_ID_CHARS = 200
# Fits MAX_BOOKMARKS at the text and vehicle-id limits even with 4-byte characters.
MAX_FILE_BYTES = 256 * 1024
BOOKMARK_FILE_NAME = "paired-replay-bookmarks.json"

BookmarkErrorCode = Literal[
    "BOOKMARK_FILE_TOO_LARGE",
    "BOOKMARK_FILE_MALFORMED",
    "BOOKMARK_FILE_UNSUPPORTED",
    "BOOKMARK_SOURCE_MISMATCH",
    "BOOKMARK_STALE",
    "BOOKMARK_LIMIT",
    "BOOKMARK_DUPLICATE",
    "BOOKMARK_TEXT_INVALID",
    "BOOKMARK_SOURCE_UNFINGERPRINTED",
]


class BookmarkError(ValueError):
    """A rejection with a fixed, user-safe message. Never contains user text."""

    def __init__(self, code: BookmarkErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _text_problem(value: str, limit: int) -> str | None:
    if len(value) > limit:
        return f"at most {limit} characters"
    if value != value.strip():
        return "no leading or trailing spaces"
    if any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Co", "Cn"} for char in value):
        return "a single line of plain text without control or formatting characters"
    return None


class ReplayBookmark(BaseModel):
    """One bookmarked moment. Vehicles are ``None`` for the whole fleet on that side."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    timestamp_s: float = Field(allow_inf_nan=False)
    baseline_vehicle: str | None = Field(
        default=None, min_length=1, max_length=MAX_VEHICLE_ID_CHARS
    )
    variation_vehicle: str | None = Field(
        default=None, min_length=1, max_length=MAX_VEHICLE_ID_CHARS
    )
    label: str = ""
    note: str = ""

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        if (problem := _text_problem(value, MAX_LABEL_CHARS)) is not None:
            raise ValueError(f"label must be {problem}")
        return value

    @field_validator("note")
    @classmethod
    def _note(cls, value: str) -> str:
        if (problem := _text_problem(value, MAX_NOTE_CHARS)) is not None:
            raise ValueError(f"note must be {problem}")
        return value

    @property
    def identity(self) -> tuple[float, str | None, str | None]:
        """Moment identity. Two bookmarks may not share it; text is not part of it."""

        return (self.timestamp_s, self.baseline_vehicle, self.variation_vehicle)


class BookmarkFile(BaseModel):
    """Versioned on-disk form. ``source_pair`` binds it to one exact source pair."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, populate_by_name=True)

    schema_name: Literal["traffictwin.paired_replay_bookmarks"] = Field(alias="schema")
    version: Literal[1]
    source_pair: str = Field(pattern=r"^[0-9a-f]{64}$")
    bookmarks: tuple[ReplayBookmark, ...] = Field(max_length=MAX_BOOKMARKS)


@dataclass(frozen=True)
class BookmarkContext:
    """What a bookmark is checked against: source identity, replay range and vehicles."""

    source_pair: str
    min_timestamp_s: float
    max_timestamp_s: float
    baseline_vehicles: frozenset[str]
    variation_vehicles: frozenset[str]


def source_pair_identity(baseline: BundleAnalysis, variation: BundleAnalysis) -> str | None:
    """Content identity of the ordered pair, or ``None`` when either side is unfingerprinted.

    Uses the raw workspace fingerprints and run identifiers only, never local paths,
    so a file reopens for the same content wherever it is stored.
    """

    parts: list[str] = []
    for role, analysis in (("baseline", baseline), ("variation", variation)):
        fingerprint = analysis.validation.fingerprint
        manifest = analysis.validation.manifest
        if not fingerprint or manifest is None:
            return None
        parts.extend((role, fingerprint, manifest.run.run_id))
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def bookmark_context(
    baseline: BundleAnalysis, variation: BundleAnalysis, replay: PairedReplay
) -> BookmarkContext | None:
    """Context for an available replay, or ``None`` when the sources lack fingerprints."""

    identity = source_pair_identity(baseline, variation)
    if identity is None or not replay.timeline.timestamps:
        return None
    return BookmarkContext(
        source_pair=identity,
        min_timestamp_s=replay.timeline.timestamps[0],
        max_timestamp_s=replay.timeline.timestamps[-1],
        baseline_vehicles=frozenset(replay.baseline.vehicle_ids),
        variation_vehicles=frozenset(replay.variation.vehicle_ids),
    )


def _stale(context: BookmarkContext, bookmark: ReplayBookmark) -> bool:
    return not (
        context.min_timestamp_s <= bookmark.timestamp_s <= context.max_timestamp_s
        and (
            bookmark.baseline_vehicle is None
            or bookmark.baseline_vehicle in context.baseline_vehicles
        )
        and (
            bookmark.variation_vehicle is None
            or bookmark.variation_vehicle in context.variation_vehicles
        )
    )


def make_bookmark(
    context: BookmarkContext,
    timestamp_s: float,
    *,
    baseline_vehicle: str | None,
    variation_vehicle: str | None,
    label: str = "",
    note: str = "",
) -> ReplayBookmark:
    """Validate a new bookmark. Surrounding spaces in the text are trimmed."""

    try:
        bookmark = ReplayBookmark(
            timestamp_s=float(timestamp_s),
            baseline_vehicle=baseline_vehicle,
            variation_vehicle=variation_vehicle,
            label=label.strip(),
            note=note.strip(),
        )
    except ValidationError:
        raise BookmarkError(
            "BOOKMARK_TEXT_INVALID",
            f"Use a single line of plain text: label up to {MAX_LABEL_CHARS} characters, "
            f"note up to {MAX_NOTE_CHARS}.",
        ) from None
    if _stale(context, bookmark):
        raise BookmarkError(
            "BOOKMARK_STALE", "This moment is outside the replay or names an unknown vehicle."
        )
    return bookmark


def add_bookmark(
    bookmarks: Iterable[ReplayBookmark], bookmark: ReplayBookmark
) -> tuple[ReplayBookmark, ...]:
    """Return the bookmarks with one added, ordered by time then vehicle choices."""

    current = tuple(bookmarks)
    if any(existing.identity == bookmark.identity for existing in current):
        raise BookmarkError(
            "BOOKMARK_DUPLICATE", "This time and vehicle choice is already bookmarked."
        )
    if len(current) >= MAX_BOOKMARKS:
        raise BookmarkError(
            "BOOKMARK_LIMIT", f"At most {MAX_BOOKMARKS} bookmarks. Remove one first."
        )
    return _ordered((*current, bookmark))


def remove_bookmark(
    bookmarks: Iterable[ReplayBookmark], bookmark: ReplayBookmark
) -> tuple[ReplayBookmark, ...]:
    """Return the bookmarks without the one sharing ``bookmark``'s moment identity."""

    return tuple(existing for existing in bookmarks if existing.identity != bookmark.identity)


def dump_bookmarks(context: BookmarkContext, bookmarks: Iterable[ReplayBookmark]) -> bytes:
    """Serialise deterministically. Raises if the result would not reopen."""

    document = BookmarkFile(
        schema_name=BOOKMARK_SCHEMA,
        version=BOOKMARK_VERSION,
        source_pair=context.source_pair,
        bookmarks=_ordered(bookmarks),
    )
    payload = json.dumps(
        document.model_dump(mode="json", by_alias=True),
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    ).encode()
    if len(payload) > MAX_FILE_BYTES:
        raise BookmarkError("BOOKMARK_FILE_TOO_LARGE", "The bookmarks are too large to save.")
    return payload + b"\n"


def load_bookmarks(context: BookmarkContext, payload: bytes) -> tuple[ReplayBookmark, ...]:
    """Parse and check a saved file for this exact source pair, or raise ``BookmarkError``."""

    if len(payload) > MAX_FILE_BYTES:
        raise BookmarkError(
            "BOOKMARK_FILE_TOO_LARGE",
            f"Bookmark files are limited to {MAX_FILE_BYTES // 1024} KiB.",
        )
    try:
        raw = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BookmarkError(
            "BOOKMARK_FILE_MALFORMED", "This is not a readable JSON file."
        ) from None
    if not isinstance(raw, dict):
        raise BookmarkError("BOOKMARK_FILE_MALFORMED", "This is not a bookmark file.")
    if raw.get("schema") != BOOKMARK_SCHEMA:
        raise BookmarkError(
            "BOOKMARK_FILE_UNSUPPORTED", "This is not a paired replay bookmark file."
        )
    if raw.get("version") != BOOKMARK_VERSION or isinstance(raw.get("version"), bool):
        raise BookmarkError(
            "BOOKMARK_FILE_UNSUPPORTED",
            f"Unsupported bookmark file version. Version {BOOKMARK_VERSION} is supported.",
        )
    bookmarks = raw.get("bookmarks")
    if isinstance(bookmarks, list) and len(bookmarks) > MAX_BOOKMARKS:
        raise BookmarkError("BOOKMARK_LIMIT", f"Bookmark files hold at most {MAX_BOOKMARKS}.")
    try:
        document = BookmarkFile.model_validate(_tuples(raw))
    except ValidationError:
        # The pydantic message can echo note text, so it is deliberately dropped.
        raise BookmarkError(
            "BOOKMARK_FILE_MALFORMED",
            "The bookmark file has missing, extra or invalid fields.",
        ) from None
    if document.source_pair != context.source_pair:
        raise BookmarkError(
            "BOOKMARK_SOURCE_MISMATCH",
            "These bookmarks were saved for a different baseline and variation pair.",
        )
    identities = [bookmark.identity for bookmark in document.bookmarks]
    if len(set(identities)) != len(identities):
        raise BookmarkError("BOOKMARK_FILE_MALFORMED", "The file repeats a bookmarked moment.")
    if any(_stale(context, bookmark) for bookmark in document.bookmarks):
        raise BookmarkError(
            "BOOKMARK_STALE",
            "A bookmark falls outside this replay or names a vehicle that is not recorded.",
        )
    return _ordered(document.bookmarks)


def _ordered(bookmarks: Iterable[ReplayBookmark]) -> tuple[ReplayBookmark, ...]:
    return tuple(
        sorted(
            bookmarks,
            key=lambda b: (b.timestamp_s, b.baseline_vehicle or "", b.variation_vehicle or ""),
        )
    )


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate key")
        result[name] = value
    return result


def _reject_constant(_: str) -> float:
    raise ValueError("non-finite number")


def _tuples(raw: dict[str, Any]) -> dict[str, Any]:
    """Strict mode expects tuples, and floats for times; JSON gives lists and may give ints."""

    bookmarks = raw.get("bookmarks")
    if not isinstance(bookmarks, list):
        return raw
    items: list[Any] = []
    for item in bookmarks:
        if isinstance(item, dict):
            time = item.get("timestamp_s")
            if isinstance(time, int) and not isinstance(time, bool):
                item = {**item, "timestamp_s": float(time)}
        items.append(item)
    return {**raw, "bookmarks": tuple(items)}
