"""Local disclosure inventory shared by the two study views."""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from traffictwin.urban.disclosure import disclosure_review


def sharing_review(report: dict[str, Any], *, siting: bool = False) -> None:
    """Make repeated releases, small cells and precise locations visible before export."""
    prefix = "siting_" if siting else "urban_"
    with st.expander("Review disclosure before sharing"):
        st.caption(
            "Screen for small positive counts. Counts of tasks do not measure how many people "
            "are represented. A threshold cannot establish anonymity."
        )
        threshold = int(
            st.number_input(
                "Flag counts below",
                min_value=2,
                max_value=1000,
                value=5,
                key=prefix + "review_threshold",
            )
        )
        key = prefix + "disclosure"
        token = (report.get("report_sha256"), threshold)
        record = st.session_state.get(key)
        if record is not None and record[0] != token:
            st.session_state.pop(key, None)
        if st.button("Check disclosure", key=prefix + "check_disclosure"):
            studies = [s["report"] for s in report["studies"]] if siting else [report]
            try:
                reviews = [disclosure_review(s, min_offers=threshold) for s in studies]
            except ValueError:
                st.error("This report could not be screened. Check the original study inputs.")
            else:
                st.session_state[key] = (token, reviews)
        if key not in st.session_state:
            return
        reviews = st.session_state[key][1]
        rows = []
        for index, review in enumerate(reviews, 1):
            for row in review["checks"]:
                rows.append(
                    {
                        **({"Plan order": index} if siting else {}),
                        "Table": row["scope"].replace("_", " ").capitalize(),
                        "Counted": row["unit"].replace("_", " "),
                        "Rows": row["rows"],
                        "Empty": row["empty"],
                        "Below threshold": row["below_threshold"],
                        "Smallest positive": row["min_positive"],
                    }
                )
        st.dataframe(rows, hide_index=True, key=prefix + "disclosure_table")
        if siting:
            st.caption(
                "Rows follow the study order, starting with the reference. The screen "
                "covers each underlying study. Review support and site load separately."
            )
        for warning in dict.fromkeys(w for r in reviews for w in r["warnings"]):
            st.text(warning)
        st.caption(reviews[0]["limitations"])
        st.download_button(
            "Download disclosure review",
            json.dumps({"report_sha256": token[0], "reviews": reviews}, indent=2).encode(),
            file_name="disclosure_review.json",
            mime="application/json",
            key=prefix + "disclosure_download",
        )
