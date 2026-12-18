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
            try:
                if siting:
                    from traffictwin.urban.disclosure import siting_disclosure

                    inventory = siting_disclosure(report, min_offers=threshold)
                else:
                    inventory = {
                        "report_sha256": token[0],
                        "reviews": [disclosure_review(report, min_offers=threshold)],
                    }
            except ValueError:
                st.error("This report could not be screened. Check the original study inputs.")
            else:
                st.session_state[key] = (token, inventory)
        if key not in st.session_state:
            return
        inventory = st.session_state[key][1]
        reviews = inventory["reviews"]
        rows = []
        for index, review in enumerate(reviews, 1):
            for row in review["checks"]:
                rows.append(
                    {
                        **(
                            {"Plan order": index, "Plan": report["studies"][index - 1]["plan"]}
                            if siting
                            else {}
                        ),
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
                "The downloaded review uses plan order and omits plan labels. It includes "
                "presence spans, site arrivals and both local and offloaded task counts."
            )
        warnings = [w for r in reviews for w in r["warnings"]]
        for warning in dict.fromkeys([*inventory.get("warnings", []), *warnings]):
            st.text(warning)
        st.caption(inventory.get("limitations", reviews[0]["limitations"]))
        st.download_button(
            "Download disclosure review",
            json.dumps(inventory, indent=2).encode(),
            file_name="disclosure_review.json",
            mime="application/json",
            key=prefix + "disclosure_download",
        )
