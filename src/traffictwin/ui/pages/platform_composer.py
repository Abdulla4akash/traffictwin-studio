"""What-If Composer page: scenario form, prediction card, draft download.

The composer UI over :mod:`traffictwin.platform.whatif_composer`. The page
writes no repository, workspace, or registry file and spends no compute:
drafts leave only as deterministic downloads, and signing and execution are
instructions for a human outside the app — never buttons or background
calls. The optional DeepSeek field requires explicit per-request consent and
only translates bounded prose into the same strict form; the form/template
path remains complete without it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import streamlit as st

from traffictwin.platform.outcome_predictor import (
    BASELINE_ACTOR,
    FULL_ACTOR,
    TRACE_DEMAND,
    LoadedFit,
    load_outcome_predictor_fit,
)
from traffictwin.platform.whatif_composer import (
    ComposerDraft,
    ComposerForm,
    WhatifComposerError,
    compose_from_natural_language,
    compose_scenario,
    llm_socket_status,
    render_prediction_card,
)
from traffictwin.ui.components.badges import badge_row
from traffictwin.ui.state import UiConfig


def render(config: UiConfig) -> None:
    del config
    st.title("What-If Composer")
    badge_row(["PREDICTION — NOT EVIDENCE", "DRAFT-ONLY", "NO EXECUTION"])
    st.caption(
        "Explore synthetic demand on eight vehicles. Full service uses all capacity each tick, "
        "reserve-quarter uses 75%. Unused capacity expires. The preview interpolates between "
        "example capacities from 0.25 to 3.0 and ignores proposed seeds. "
        "Downloads are unsigned. Signing is a human act outside this app."
    )
    loaded = load_outcome_predictor_fit()

    if _render_deepseek_composer(loaded):
        _render_honesty_table()
        return

    st.subheader("Structured scenario")
    with st.form("whatif-scenario-form"):
        trace = st.selectbox("Trace", sorted(TRACE_DEMAND))
        capacity = st.number_input(
            "Capacity per vehicle per tick",
            min_value=0.01,
            max_value=5.0,
            value=0.75,
            step=0.05,
        )
        actor = st.selectbox("Service policy", (FULL_ACTOR, BASELINE_ACTOR))
        seeds_text = st.text_input(
            "Proposed fresh fleet seeds (comma-separated; a human fixes them at signing)",
            value="30, 31, 32",
        )
        submitted = st.form_submit_button("Predict and draft")

    if not submitted:
        _render_honesty_table()
        return

    try:
        seeds = tuple(int(part.strip()) for part in seeds_text.split(",") if part.strip())
    except ValueError:
        st.warning("Seeds must be integers separated by commas; nothing was drafted.")
        _render_honesty_table()
        return
    try:
        form = ComposerForm(
            trace=str(trace), capacity=float(capacity), actor=str(actor), fleet_seeds=seeds
        )
        draft = compose_scenario(form, loaded, generated_at_utc=datetime.now(UTC).isoformat())
    except (WhatifComposerError, ValueError) as error:
        st.warning(f"The composer refused: {error}")
        _render_honesty_table()
        return

    _render_draft(draft)
    _render_honesty_table()


def _render_deepseek_composer(loaded: LoadedFit) -> bool:
    st.subheader("Natural-language scenario agent")
    status = llm_socket_status()
    configured = status["configured"] is True
    if configured:
        st.success("DeepSeek is configured locally; no request is sent until you consent below.")
    else:
        st.info(
            "DeepSeek is not configured in this process. Source the ignored `.env.local` before "
            "launching the dashboard; the structured form remains fully available."
        )
    st.caption(
        "Only the scenario text below is sent to DeepSeek for JSON form extraction. No evidence, "
        "repository files, BODS data, participant material or credentials are included. DeepSeek "
        "does not calculate the prediction and cannot approve or execute anything."
    )
    consent = st.checkbox(
        "Allow this scenario text to be sent to DeepSeek for this request only",
        value=False,
    )
    text = st.text_area(
        "Natural-language what-if scenario",
        placeholder="What if RSU capacity is 0.75 on the burst trace?",
        max_chars=1_000,
    )
    submitted = st.button("Translate, predict and draft")
    if not submitted:
        return False
    if not consent:
        st.warning("Explicit DeepSeek consent is required; no external request was sent.")
        return True
    if not configured:
        st.warning("DEEPSEEK_API_KEY is unavailable in this dashboard process; nothing was sent.")
        return True
    try:
        translation = compose_from_natural_language(text, activation_enabled=True)
        draft = compose_scenario(
            translation.form,
            loaded,
            generated_at_utc=datetime.now(UTC).isoformat(),
            translation=translation,
        )
    except (WhatifComposerError, ValueError) as error:
        st.warning(f"The natural-language composer refused: {error}")
        return True
    st.caption(
        f"Validated `{translation.model}` form extraction; prompt/input/response digests are "
        "recorded without retaining the prose transcript or key."
    )
    _render_draft(draft)
    return True


def _render_draft(draft: ComposerDraft) -> None:
    outcome = draft.prediction if draft.prediction is not None else draft.prediction_refusal
    assert outcome is not None
    st.markdown(render_prediction_card(outcome))
    st.subheader("Download the synthetic comparison plan")
    st.caption(
        "Both documents are DRAFT/UNSIGNED and deterministic. Signing requires a "
        "typed human approver and the predeclaration's final SHA-256 in the "
        "campaign instrument; execution happens outside this app after a "
        "separate explicit owner decision."
    )
    st.download_button(
        "Download design draft (JSON)",
        data=json.dumps(draft.model_dump(mode="json"), indent=2, sort_keys=True),
        file_name=f"{draft.slug}_design_draft.json",
        mime="application/json",
    )
    st.download_button(
        "Download predeclaration draft (Markdown)",
        data=draft.predeclaration_markdown,
        file_name=f"{draft.slug}_predeclaration_draft.md",
        mime="text/markdown",
    )


def _render_honesty_table() -> None:
    st.subheader("Predictions versus measurements")
    st.caption(
        "No measurements are included. Synthetic predictions cannot establish campaign results."
    )
