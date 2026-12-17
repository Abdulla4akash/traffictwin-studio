"""Opt-in bookmarks for linked replay: add, jump, remove, save and reopen.

Bookmarks live in this browser session only and are discarded when the source
pair changes. Labels, notes and vehicle identifiers are rendered with ``st.text``
so user or source text is never interpreted as markdown or HTML, and they are
never logged. All state changes run in widget callbacks, so a jump updates the
shared clock and both vehicle choices before those widgets are drawn.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.paired_replay import PairedReplay
from traffictwin.ui.services.replay_bookmarks import (
    BOOKMARK_FILE_NAME,
    MAX_BOOKMARKS,
    MAX_LABEL_CHARS,
    MAX_NOTE_CHARS,
    BookmarkContext,
    BookmarkError,
    ReplayBookmark,
    add_bookmark,
    bookmark_context,
    dump_bookmarks,
    load_bookmarks,
    make_bookmark,
    remove_bookmark,
)
from traffictwin.ui.state import ReplayClockState

# Session-state suffixes owned here; the replay discards them when the pair changes.
BOOKMARK_STATE = ("bookmarks", "bm_label", "bm_note", "bm_message", "bm_upload")
_SIDES = ("baseline", "variation")


def render_replay_bookmarks(
    baseline: BundleAnalysis,
    variation: BundleAnalysis,
    replay: PairedReplay,
    *,
    key: str,
    all_vehicles: str,
) -> None:
    """Render the opt-in bookmark panel for an open linked replay.

    Reads and writes ``{key}_clock`` and ``{key}_{side}_vehicle``, the replay's own
    clock and vehicle-choice state. ``all_vehicles`` is the "whole fleet" option.
    """

    if not st.toggle(
        "Bookmarks",
        key=f"{key}_bookmarks_enabled",
        help="Mark moments to return to. Kept for this session and this pair only.",
    ):
        return
    context = bookmark_context(baseline, variation, replay)
    if context is None:
        st.caption("Bookmarks need both runs to have a validated source fingerprint.")
        return
    bookmarks = _items(key, context)
    with st.container(key=f"{key}_bookmarks", gap="small"):
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            st.text_input(
                "Bookmark label",
                key=f"{key}_bm_label",
                max_chars=MAX_LABEL_CHARS,
                placeholder="Optional",
                width=220,
            )
            st.text_input(
                "Note",
                key=f"{key}_bm_note",
                max_chars=MAX_NOTE_CHARS,
                placeholder="Optional, plain text",
            )
            st.button(
                "Bookmark this moment",
                key=f"{key}_bm_add",
                on_click=_add,
                args=(key, context, all_vehicles),
                icon=":material/bookmark_add:",
                disabled=len(bookmarks) >= MAX_BOOKMARKS,
                help="Keeps the shared time and each side's vehicle choice. Playback continues.",
            )
        message = st.session_state.pop(f"{key}_bm_message", None)
        if message is not None:
            kind, text = message
            (st.error if kind == "error" else st.success)(text)
        for index, bookmark in enumerate(bookmarks):
            _render_row(key, context, bookmark, index, all_vehicles)
        if not bookmarks:
            st.caption("No bookmarks yet.")
        _render_file_controls(key, context, bookmarks)


def _render_row(
    key: str, context: BookmarkContext, bookmark: ReplayBookmark, index: int, all_vehicles: str
) -> None:
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.button(
            f"Jump · {bookmark.timestamp_s:,.3f} s",
            key=f"{key}_bm_jump_{index}",
            on_click=_jump,
            args=(key, context, bookmark, all_vehicles),
            icon=":material/bookmark:",
            help="Pause both runs at this exact time and restore both vehicle choices.",
        )
        st.text(
            f"{bookmark.label or 'Untitled'} — baseline: "
            f"{bookmark.baseline_vehicle or all_vehicles.lower()} · variation: "
            f"{bookmark.variation_vehicle or all_vehicles.lower()}",
            width="content",
        )
        st.button(
            "Remove",
            key=f"{key}_bm_remove_{index}",
            on_click=_remove,
            args=(key, context, bookmark),
            icon=":material/close:",
            type="tertiary",
        )
    if bookmark.note:
        st.text(bookmark.note)


def _render_file_controls(
    key: str, context: BookmarkContext, bookmarks: tuple[ReplayBookmark, ...]
) -> None:
    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        payload = b""
        if bookmarks:
            try:
                payload = dump_bookmarks(context, bookmarks)
            except BookmarkError as error:
                st.error(error.message)
        st.download_button(
            "Save bookmarks",
            data=payload,
            file_name=BOOKMARK_FILE_NAME,
            mime="application/json",
            key=f"{key}_bm_save",
            on_click="ignore",
            icon=":material/download:",
            disabled=not payload,
            help="A small JSON file that reopens only for this exact baseline and variation.",
        )
        upload_key = _upload_key(key, context)
        st.file_uploader(
            "Open saved bookmarks",
            type=["json"],
            key=upload_key,
            max_upload_size=1,
            width=320,
        )
        st.button(
            "Open",
            key=f"{key}_bm_open",
            on_click=_open,
            args=(key, context, upload_key),
            icon=":material/upload_file:",
            disabled=st.session_state.get(upload_key) is None,
            help="Replaces this session's bookmarks after checking the file.",
        )


def _upload_key(key: str, context: BookmarkContext) -> str:
    generation = int(st.session_state.get(f"{key}_bm_upload", 0))
    return f"{key}_bm_file_{context.source_pair[:16]}_{generation}"


def _items(key: str, context: BookmarkContext) -> tuple[ReplayBookmark, ...]:
    """Bookmarks stored for this exact pair; anything else is discarded."""

    stored: Any = st.session_state.get(f"{key}_bookmarks")
    if not isinstance(stored, dict) or stored.get("pair") != context.source_pair:
        st.session_state.pop(f"{key}_bookmarks", None)
        return ()
    return tuple(stored["items"])


def _store(key: str, context: BookmarkContext, bookmarks: tuple[ReplayBookmark, ...]) -> None:
    st.session_state[f"{key}_bookmarks"] = {"pair": context.source_pair, "items": bookmarks}


def _say(key: str, kind: str, text: str) -> None:
    st.session_state[f"{key}_bm_message"] = (kind, text)


def _vehicle(key: str, side: str, all_vehicles: str) -> str | None:
    value = st.session_state.get(f"{key}_{side}_vehicle")
    return None if value in (None, all_vehicles) else str(value)


def _clock(key: str) -> ReplayClockState | None:
    stored = st.session_state.get(f"{key}_clock")
    return None if stored is None else ReplayClockState.model_validate(stored)


def _add(key: str, context: BookmarkContext, all_vehicles: str) -> None:
    clock = _clock(key)
    if clock is None:
        return
    try:
        bookmark = make_bookmark(
            context,
            clock.current_timestamp_s,
            baseline_vehicle=_vehicle(key, "baseline", all_vehicles),
            variation_vehicle=_vehicle(key, "variation", all_vehicles),
            label=str(st.session_state.get(f"{key}_bm_label", "")),
            note=str(st.session_state.get(f"{key}_bm_note", "")),
        )
        _store(key, context, add_bookmark(_items(key, context), bookmark))
    except BookmarkError as error:
        _say(key, "error", error.message)
        return
    st.session_state[f"{key}_bm_label"] = ""
    st.session_state[f"{key}_bm_note"] = ""


def _jump(key: str, context: BookmarkContext, bookmark: ReplayBookmark, all_vehicles: str) -> None:
    clock = _clock(key)
    if clock is None or bookmark not in _items(key, context):
        return
    st.session_state[f"{key}_clock"] = (
        clock.scrub(bookmark.timestamp_s).pause().model_dump(mode="json")
    )
    choices = (bookmark.baseline_vehicle, bookmark.variation_vehicle)
    for side, vehicle in zip(_SIDES, choices, strict=True):
        st.session_state[f"{key}_{side}_vehicle"] = vehicle or all_vehicles


def _remove(key: str, context: BookmarkContext, bookmark: ReplayBookmark) -> None:
    _store(key, context, remove_bookmark(_items(key, context), bookmark))


def _open(key: str, context: BookmarkContext, upload_key: str) -> None:
    upload = st.session_state.get(upload_key)
    if upload is None:
        return
    try:
        bookmarks = load_bookmarks(context, upload.getvalue())
    except BookmarkError as error:
        _say(key, "error", error.message)
        return
    _store(key, context, bookmarks)
    st.session_state[f"{key}_bm_upload"] = int(st.session_state.get(f"{key}_bm_upload", 0)) + 1
    _say(key, "success", f"Opened {len(bookmarks)} bookmark{'s' if len(bookmarks) != 1 else ''}.")
