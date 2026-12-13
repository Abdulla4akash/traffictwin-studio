"""Registry selection shared by the local import tools."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from traffictwin.ui.services.models import ServiceError
from traffictwin.ui.services.registry import registry_destination_for_ui
from traffictwin.ui.state import UiConfig


def registry_input(config: UiConfig, *, key: str, label: str = "Registry path") -> Path | None:
    """Keep unfinished paths local to this form until an import succeeds."""

    raw = st.text_input(
        label,
        value=str(st.session_state.get("active_registry_path", config.registry_path)),
        key=key,
        help="Select a TrafficTwin SQLite file or enter a new filename. "
        "Browsing leaves the file unchanged.",
    )
    destination = registry_destination_for_ui(raw)
    if isinstance(destination, ServiceError):
        st.warning(destination.message)
        if destination.detail:
            st.code(destination.detail, language=None)
        return None
    if destination.notice:
        st.caption(destination.notice)
    else:
        st.session_state["active_registry_path"] = str(destination.path)
    return destination.path


def clear_stale_result(key: str, *inputs: object) -> None:
    """Only show a saved result while the inputs that produced it are still selected."""

    selection = f"_tt_selection_{key}"
    if st.session_state.get(selection) != inputs:
        st.session_state.pop(key, None)
        st.session_state[selection] = inputs
