"""Export one verified What-If pair as a private offline interactive HTML file."""

from __future__ import annotations

import streamlit as st

from traffictwin.release.interactive_pair import (
    InteractivePairExport,
    PairExportError,
    PairSelection,
    build_interactive_pair,
)
from traffictwin.ui.services.models import BundleAnalysis


def _identity(
    baseline: BundleAnalysis, variation: BundleAnalysis, selection: PairSelection
) -> tuple[object, ...]:
    return (
        str(baseline.source_path),
        str(variation.source_path),
        baseline.validation.fingerprint,
        variation.validation.fingerprint,
        selection,
    )


def render_pair_export(
    baseline: BundleAnalysis,
    variation: BundleAnalysis,
    *,
    key: str,
    signal: str | None = None,
    time_s: float | None = None,
    task_id: str | None = None,
) -> None:
    """Prepare on request, then offer the download. Stale results are never offered."""

    selection = PairSelection(signal=signal, time_s=time_s, task_id=task_id)
    identity = _identity(baseline, variation, selection)
    state_key = f"{key}_pair_export"
    stored = st.session_state.get(state_key)
    if not isinstance(stored, tuple) or len(stored) != 2 or stored[0] != identity:
        stored = None
    candidate = (
        baseline.source_path.name == "baseline" and variation.source_path.name == "variation"
    )
    if stored is None and st.button(
        "Export interactive comparison",
        key=f"{key}_pair_export_prepare",
        icon=":material/ios_share:",
        disabled=not candidate,
        help=(
            "Create one offline HTML file to explore both runs."
            if candidate
            else "Available for pairs created in What-If Studio."
        ),
    ):
        try:
            with st.spinner("Verifying the pair and preparing the file…"):
                result: InteractivePairExport | str = build_interactive_pair(
                    baseline.source_path,
                    variation.source_path,
                    baseline_fingerprint=baseline.validation.fingerprint,
                    variation_fingerprint=variation.validation.fingerprint,
                    selection=selection,
                )
        except PairExportError as exc:
            result = exc.message
        st.session_state[state_key] = (identity, result)
        stored = (identity, result)
    if stored is None:
        return
    ready = stored[1]
    if isinstance(ready, str):
        st.warning(f"Interactive export unavailable. {ready}")
        return
    st.download_button(
        "Download interactive comparison",
        data=ready.document,
        file_name=ready.file_name,
        mime="text/html",
        key=f"{key}_pair_export_download",
        icon=":material/download:",
        on_click="ignore",
        help="Works offline. Contains both synthetic runs, no paths or notes.",
    )
    caption = (
        f"Verified synthetic pair `{ready.pair_id}` · file SHA-256 `{ready.sha256[:16]}…` · "
        "differences do not establish cause."
    )
    if ready.notes:
        caption += " " + " ".join(ready.notes)
    st.caption(caption)
