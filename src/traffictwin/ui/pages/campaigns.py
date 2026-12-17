"""Read-only campaign inventory."""

from dataclasses import asdict
from hashlib import sha256

import plotly.graph_objects as go
import streamlit as st

from traffictwin.ui.campaigns_services import EXAMPLE, STATUSES, parse_campaign
from traffictwin.ui.components.badges import badge_row
from traffictwin.ui.state import UiConfig


def render(_config: UiConfig) -> None:
    st.title("Campaigns")
    badge_row(["READ-ONLY", "NOT LIVE"])
    st.caption(
        "Paste one campaign with unique run IDs and up to 10,000 rows. "
        f"Use {', '.join(STATUSES)} for status. Leave unknown seconds or bytes blank. "
        "These records describe execution only. This page cannot verify approvals or results."
    )
    with st.expander("Synthetic CSV example"):
        st.code(EXAMPLE, language=None)
        st.caption(
            "Use IDs of 1–64 letters or digits (ASCII), with dots, underscores or hyphens "
            "allowed after the first character. Use nonnegative numbers and a decimal point "
            "for fractions. Limit input to 1,000,000 characters."
        )
    text = st.text_area("Campaign CSV", key="campaigns_csv")
    if not text.strip():
        return
    try:
        campaign = parse_campaign(text)
    except ValueError as exc:
        st.error(str(exc))
        return
    source = "Synthetic example" if text.strip() == EXAMPLE.strip() else "User input"
    st.text(f"{source} · {campaign.name} · SHA-256 {sha256(text.encode()).hexdigest()}")
    summaries = campaign.summaries()
    columns = st.columns(4)
    columns[0].metric("Recorded runs", len(campaign.runs))
    columns[1].metric("Variants", len(summaries))
    seconds, size = campaign.elapsed_s, campaign.output_bytes
    columns[2].metric("Sum of run times (s)", seconds if seconds is not None else "Unavailable")
    columns[3].metric("Output bytes", str(size) if size is not None else "Unavailable")
    st.caption(
        "Totals require a value for every run. Concurrent runs can overlap, so summed "
        "run times may exceed wall time. Budget limits are unavailable."
    )
    st.subheader("Outcomes by variant")
    figure = go.Figure()
    for status in STATUSES:
        figure.add_bar(
            name=status,
            x=[row["Variant"] for row in summaries],
            y=[row[status] for row in summaries],
        )
    figure.update_layout(barmode="stack", yaxis_title="Runs", xaxis_type="category")
    st.plotly_chart(figure, width="stretch")
    st.dataframe(summaries, hide_index=True, width="stretch")
    st.subheader("Recorded runs")
    st.dataframe([asdict(run) for run in campaign.runs], hide_index=True, width="stretch")
