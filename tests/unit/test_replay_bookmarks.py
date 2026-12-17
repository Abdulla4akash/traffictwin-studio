"""Paired replay bookmarks: validation, ordering and the versioned file contract."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.replay_bookmarks import (
    MAX_BOOKMARKS,
    MAX_FILE_BYTES,
    BookmarkContext,
    BookmarkError,
    ReplayBookmark,
    add_bookmark,
    dump_bookmarks,
    load_bookmarks,
    make_bookmark,
    remove_bookmark,
    source_pair_identity,
)

FIXTURES = Path("tests/fixtures/bundles")
PAIR = "a" * 64
CONTEXT = BookmarkContext(PAIR, 20.0, 150.0, frozenset({"veh-a"}), frozenset({"veh-a", "veh-b"}))
NOTE = "private note *bold* <script>x</script>"


def _mark(
    time: float, base: str | None = None, var: str | None = None, **text: str
) -> ReplayBookmark:
    return make_bookmark(CONTEXT, time, baseline_vehicle=base, variation_vehicle=var, **text)


def _code(payload: bytes, context: BookmarkContext = CONTEXT) -> str:
    with pytest.raises(BookmarkError) as caught:
        load_bookmarks(context, payload)
    assert NOTE not in caught.value.message
    return caught.value.code


def test_round_trip_keeps_exact_time_independent_vehicles_and_text() -> None:
    exact = 120.12345678901234
    marks = add_bookmark((), _mark(exact, "veh-a", "veh-b", label="Queue", note=NOTE))
    marks = add_bookmark(marks, _mark(30.0))
    assert [m.timestamp_s for m in marks] == [30.0, exact]
    payload = dump_bookmarks(CONTEXT, marks)
    assert payload == dump_bookmarks(CONTEXT, reversed(marks))  # deterministic
    assert load_bookmarks(CONTEXT, payload) == marks
    restored = load_bookmarks(CONTEXT, payload)[1]
    assert (restored.baseline_vehicle, restored.variation_vehicle) == ("veh-a", "veh-b")
    assert restored.note == NOTE  # kept verbatim as plain text, never interpreted
    assert remove_bookmark(marks, marks[0]) == (marks[1],)


def test_new_bookmarks_are_validated_and_bounded() -> None:
    assert _mark(40.0, label="  Peak  ").label == "Peak"
    for kwargs in ({"label": "x" * 61}, {"note": "x" * 281}, {"label": "a\nb"}, {"note": "‮"}):
        with pytest.raises(BookmarkError, match="plain text"):
            _mark(40.0, **kwargs)
    for time, base in ((10.0, None), (151.0, None), (float("nan"), None), (40.0, "veh-z")):
        with pytest.raises(BookmarkError):
            _mark(time, base)
    marks = add_bookmark((), _mark(40.0))
    with pytest.raises(BookmarkError) as caught:
        add_bookmark(marks, _mark(40.0, label="other text, same moment"))
    assert caught.value.code == "BOOKMARK_DUPLICATE"
    assert add_bookmark(marks, _mark(40.0, var="veh-b"))  # other vehicle choice is distinct
    full = tuple(_mark(20.0 + i) for i in range(MAX_BOOKMARKS))
    with pytest.raises(BookmarkError) as caught:
        add_bookmark(full, _mark(149.5))
    assert caught.value.code == "BOOKMARK_LIMIT"


def test_rejects_other_pair_stale_malformed_and_oversized_files() -> None:
    payload = dump_bookmarks(CONTEXT, (_mark(100.0, "veh-a", note=NOTE),))
    other = replace(CONTEXT, source_pair="b" * 64)
    assert _code(payload, other) == "BOOKMARK_SOURCE_MISMATCH"
    assert _code(payload, replace(CONTEXT, max_timestamp_s=90.0)) == "BOOKMARK_STALE"
    assert _code(payload, replace(CONTEXT, baseline_vehicles=frozenset())) == "BOOKMARK_STALE"
    assert _code(b"\xff\xfe") == "BOOKMARK_FILE_MALFORMED"
    assert _code(b"[]") == "BOOKMARK_FILE_MALFORMED"
    assert _code(b" " * (MAX_FILE_BYTES + 1)) == "BOOKMARK_FILE_TOO_LARGE"
    document = json.loads(payload)

    def variant(**changes: object) -> bytes:
        return json.dumps({**document, **changes}).encode()

    assert _code(variant(schema="other")) == "BOOKMARK_FILE_UNSUPPORTED"
    assert _code(variant(version=2)) == "BOOKMARK_FILE_UNSUPPORTED"
    assert _code(variant(version=True)) == "BOOKMARK_FILE_UNSUPPORTED"
    assert _code(variant(extra=1)) == "BOOKMARK_FILE_MALFORMED"
    item = document["bookmarks"][0]
    assert _code(variant(bookmarks=[{**item, "note": NOTE + "\x00"}])) == (
        "BOOKMARK_FILE_MALFORMED"
    )
    assert _code(variant(bookmarks=[{**item, "timestamp_s": "100"}])) == "BOOKMARK_FILE_MALFORMED"
    assert _code(variant(bookmarks=[item, item])) == "BOOKMARK_FILE_MALFORMED"
    assert _code(variant(bookmarks=[item] * (MAX_BOOKMARKS + 1))) == "BOOKMARK_LIMIT"
    assert _code(payload.replace(b"100.0", b"NaN")) == "BOOKMARK_FILE_MALFORMED"
    assert _code(b'{"schema": 1, "schema": 2}') == "BOOKMARK_FILE_MALFORMED"
    integral = variant(bookmarks=[{**item, "timestamp_s": 100}])
    assert load_bookmarks(CONTEXT, integral)[0].timestamp_s == 100.0
    assert ReplayBookmark.model_fields.keys() == {
        "timestamp_s",
        "baseline_vehicle",
        "variation_vehicle",
        "label",
        "note",
    }


def test_source_identity_is_content_based_ordered_and_requires_fingerprints() -> None:
    def analysis(name: str) -> BundleAnalysis:
        return BundleAnalysis(FIXTURES / name, validate_bundle(FIXTURES / name), None, None, None)

    base, variation = analysis("baseline_valid"), analysis("variation_valid")
    identity = source_pair_identity(base, variation)
    assert identity is not None and len(identity) == 64
    assert identity == source_pair_identity(base, variation)
    assert identity != source_pair_identity(variation, base)
    moved = BundleAnalysis(Path("/elsewhere"), base.validation, None, None, None)
    assert source_pair_identity(moved, variation) == identity  # paths are not identity
    blank = replace(base, validation=replace(base.validation, fingerprint=None))
    assert source_pair_identity(blank, variation) is None


def test_largest_allowed_set_saves_and_reopens() -> None:
    wide = "\U0001f6a6" * 200
    context = replace(
        CONTEXT, baseline_vehicles=frozenset({wide}), variation_vehicles=frozenset({wide})
    )
    marks = tuple(
        make_bookmark(
            context,
            20.0 + i,
            baseline_vehicle=wide,
            variation_vehicle=wide,
            label="\U0001f6a6" * 60,
            note='"' * 280,
        )
        for i in range(MAX_BOOKMARKS)
    )
    assert load_bookmarks(context, dump_bookmarks(context, marks)) == marks
