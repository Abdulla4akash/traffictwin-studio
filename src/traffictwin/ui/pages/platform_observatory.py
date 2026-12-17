"""Mechanism Observatory for Manchester map-matching transitions."""

from __future__ import annotations

import streamlit as st

from traffictwin.resources.studio import ReferenceRecordsError, reference_root
from traffictwin.ui.components.badges import badge_row
from traffictwin.ui.platform_console_services import (
    PlatformConsoleError,
    SourceLink,
    load_observatory_console,
)
from traffictwin.ui.state import UiConfig


def _render_links(links: tuple[SourceLink, ...]) -> None:
    for link in links:
        st.markdown(f"- [{link.label}]({link.url}) — SHA-256 `{link.sha256}`")


def render(config: UiConfig) -> None:
    del config
    st.title("Mechanism Observatory")
    badge_row(["READ-ONLY", "EVIDENCE ROLE EXPLICIT", "NO CAUSAL DIAGNOSIS"])
    st.caption(
        "Exploratory Manchester DfT map matching, 25 July 2026. Policy acceptance "
        "identifies candidates. No analyst reviewed the matches and accuracy remains "
        "unknown."
    )
    try:
        with reference_root() as root:
            console = load_observatory_console(root)
    except (PlatformConsoleError, ReferenceRecordsError) as error:
        st.warning(f"Mechanism Observatory unavailable: {error}")
        return
    bundle = console.bundle
    st.subheader("How the exact-reference override changed candidate selection")
    st.write(
        "Policy 1.1 can relax a road class mismatch within 5 metres when motor access is "
        "allowed and a signed road number identifies a unique group. Matching names alone "
        "cannot qualify."
    )
    columns = st.columns(3)
    columns[0].metric("Sites compared", bundle.total)
    columns[1].metric("Sites accepted by override", bundle.override_sites)
    columns[2].metric("Sites queued for review", bundle.queued)
    st.caption(
        f"The override applied to {bundle.override_edges} candidate edges. Several edges "
        f"may belong to one site. The queue includes sites without a suitable candidate."
    )
    destination = st.selectbox(
        "Policy 1.1 outcome",
        ("All outcomes", *sorted({row.destination for row in bundle.transitions})),
    )
    rows = bundle.select(None if destination == "All outcomes" else destination)
    st.dataframe(
        [
            {
                "Policy 1.0": row.origin,
                "Policy 1.1": row.destination,
                "Acceptance path": row.path or "No acceptance",
                "Sites": row.observations,
            }
            for row in rows
        ],
        hide_index=True,
        width="stretch",
    )
    st.caption(
        f"Showing {sum(row.observations for row in rows)} of {bundle.total} sites. Metrics "
        f"above cover all sites."
    )
    st.subheader("Source records")
    _render_links(console.source_links)
