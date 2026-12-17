"""Paired replay bookmarks in the UI: opt-in, jump, remove, reopen and pair reset."""

from __future__ import annotations

import pytest
from streamlit.testing.v1 import AppTest

LABEL = "Queue **peak** <b>x</b>"


def _app() -> None:
    import streamlit as st
    from tests.ui.test_paired_replay import _purpose_pair

    from traffictwin.ui.components.paired_replay import render_paired_replay

    base, variation = _purpose_pair()
    if st.session_state.get("swap"):
        base, variation = variation, base
    render_paired_replay(base, variation, key="pr")


def _texts(app: AppTest) -> list[str]:
    return [element.value for element in app.text]


def _open_replay() -> AppTest:
    app = AppTest.from_function(_app).run()
    app.toggle(key="pr_enabled").set_value(True).run()
    assert not app.exception
    assert not app.text_input  # bookmarks are opt-in
    app.toggle(key="pr_bookmarks_enabled").set_value(True).run()
    assert not app.exception
    return app


def test_bookmark_restores_exact_time_and_both_vehicle_choices() -> None:
    app = _open_replay()
    assert "No bookmarks yet." in [c.value for c in app.caption]
    app.number_input(key="pr_jump").set_value(117.25).run()
    app.selectbox(key="pr_baseline_vehicle").set_value("veh-a").run()
    app.text_input(key="pr_bm_label").input(LABEL)
    app.text_input(key="pr_bm_note").input("Check the RSU")
    app.button(key="pr_bm_add").click().run()
    assert not app.exception and not app.error
    assert app.text_input(key="pr_bm_label").value == ""
    assert any(text.startswith(LABEL + " — baseline: veh-a") for text in _texts(app))
    assert "Check the RSU" in _texts(app)  # plain text elements, never markdown
    assert all(LABEL not in m.value for m in app.markdown)

    app.number_input(key="pr_jump").set_value(30.0).run()
    app.selectbox(key="pr_baseline_vehicle").set_value("All vehicles").run()
    app.selectbox(key="pr_variation_vehicle").set_value("veh-a").run()
    app.button(key="pr_bm_jump_0").click().run()
    assert not app.exception
    assert app.number_input(key="pr_jump").value == 117.25
    assert app.selectbox(key="pr_baseline_vehicle").value == "veh-a"
    assert app.selectbox(key="pr_variation_vehicle").value == "All vehicles"
    assert app.button(key="pr_play")  # paused on the bookmark

    app.button(key="pr_bm_add").click().run()
    assert [e.value for e in app.error] == ["This time and vehicle choice is already bookmarked."]
    app.button(key="pr_bm_remove_0").click().run()
    assert not app.exception
    assert "No bookmarks yet." in [c.value for c in app.caption]


def test_bookmarks_are_session_only_and_reset_when_the_pair_changes() -> None:
    app = _open_replay()
    app.number_input(key="pr_jump").set_value(150.0).run()
    app.button(key="pr_bm_add").click().run()
    assert app.button(key="pr_bm_jump_0")
    app.session_state["swap"] = True
    app.run()
    assert not app.exception
    assert "No bookmarks yet." in [c.value for c in app.caption]
    assert "pr_bm_jump_0" not in [b.key for b in app.button]


class _Upload:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def getvalue(self) -> bytes:
        return self._payload


def test_saved_file_reopens_for_this_pair_and_rejects_other_files_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import streamlit as st
    from tests.ui.test_paired_replay import _purpose_pair

    from traffictwin.ui.services.paired_replay import PairedReplay, build_paired_replay
    from traffictwin.ui.services.replay_bookmarks import (
        bookmark_context,
        dump_bookmarks,
        make_bookmark,
    )

    base, variation = _purpose_pair()
    replay = build_paired_replay(base, variation)
    assert isinstance(replay, PairedReplay)
    context = bookmark_context(base, variation, replay)
    assert context is not None
    mark = make_bookmark(
        context, 101.5, baseline_vehicle=None, variation_vehicle="veh-a", note="secret"
    )
    upload_key = f"pr_bm_file_{context.source_pair[:16]}_0"
    # AppTest cannot upload files, so the widget is replaced and its state set directly.
    monkeypatch.setattr(st, "file_uploader", lambda *args, **kwargs: None)
    app = _open_replay()
    assert app.button(key="pr_bm_open").disabled
    app.session_state[upload_key] = _Upload(b'{"schema": "x"}')
    app.run()
    app.button(key="pr_bm_open").click().run()
    assert [e.value for e in app.error] == ["This is not a paired replay bookmark file."]
    app.session_state[upload_key] = _Upload(dump_bookmarks(context, (mark,)))
    app.run()
    app.button(key="pr_bm_open").click().run()
    assert not app.exception
    assert [s.value for s in app.success] == ["Opened 1 bookmark."]
    app.button(key="pr_bm_jump_0").click().run()
    assert app.number_input(key="pr_jump").value == 101.5
    assert app.selectbox(key="pr_variation_vehicle").value == "veh-a"
