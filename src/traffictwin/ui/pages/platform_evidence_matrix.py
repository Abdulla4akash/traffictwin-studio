"""Evidence Matrix: coverage and provenance, never pooled effects."""

from __future__ import annotations

import streamlit as st

from traffictwin.resources.studio import ReferenceRecordsError, reference_root
from traffictwin.ui.components.badges import badge_row
from traffictwin.ui.platform_console_services import (
    PlatformConsoleError,
    SourceLink,
    load_evidence_console,
)
from traffictwin.ui.state import UiConfig


def _render_links(links: tuple[SourceLink, ...]) -> None:
    for link in links:
        st.markdown(f"- [{link.label}]({link.url}) — SHA-256 `{link.sha256}`")


def render(config: UiConfig) -> None:
    del config
    st.title("Evidence Matrix")
    badge_row(["READ-ONLY COVERAGE", "NO META-ANALYSIS", "STANDING PRESERVED"])
    st.caption(
        "Manchester public records. The two map-matching policies cover the same sites. "
        "Snapshot counts describe a bus collection plan. Keep these denominators "
        "separate."
    )
    try:
        with reference_root() as root:
            complete = load_evidence_console(root)
    except (PlatformConsoleError, ReferenceRecordsError) as error:
        st.warning(f"Evidence Matrix unavailable: {error}")
        return

    matrix = complete.matrix
    standing = st.selectbox(
        "Evidence standing", ("All records", *sorted({row.standing for row in matrix.rows}))
    )
    rows = tuple(
        row for row in matrix.rows if standing == "All records" or row.standing == standing
    )
    st.metric("Included records", len(rows))
    st.dataframe(
        [row.model_dump(exclude={"source"}) for row in rows], hide_index=True, width="stretch"
    )
    st.caption(f"Full matrix SHA-256 `{matrix.digest()}`")
    st.subheader("Selected sources")
    _render_links(
        tuple(
            link
            for link in complete.source_links
            if any(row.source.path == link.relative_path for row in rows)
        )
    )
