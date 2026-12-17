"""Synthetic draft, consent, and seed guardrails."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

import traffictwin.platform.whatif_composer as composer_module
from traffictwin.platform.outcome_predictor import (
    FULL_ACTOR,
    LoadedFit,
    load_outcome_predictor_fit,
)
from traffictwin.platform.whatif_composer import (
    DEEPSEEK_API_URL,
    DEEPSEEK_MODEL,
    DRAFT_BANNER,
    HELD_OUT_SEEDS,
    ComposerForm,
    WhatifComposerError,
    compose_from_natural_language,
    compose_scenario,
    llm_socket_status,
    render_prediction_card,
    suggest_fresh_seeds,
    write_draft,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATED_AT = "2026-08-01T18:00:00+00:00"


@pytest.fixture(scope="module")
def loaded() -> LoadedFit:
    return load_outcome_predictor_fit()


def _form(
    trace: str = "burst",
    capacity: float | None = 0.75,
    *,
    reduce_factor: float | None = None,
    actor: str = FULL_ACTOR,
    fleet_seeds: tuple[int, ...] = (30, 31, 32),
    comparison_capacity: float | None = None,
) -> ComposerForm:
    return ComposerForm(
        trace=trace,
        capacity=capacity,
        reduce_factor=reduce_factor,
        actor=actor,
        fleet_seeds=fleet_seeds,
        comparison_capacity=comparison_capacity,
    )


# --- guardrail: draft-only ---------------------------------------------------


def test_the_executor_is_never_imported_or_referenced() -> None:
    source = (REPO_ROOT / "src" / "traffictwin" / "platform" / "whatif_composer.py").read_text(
        encoding="utf-8"
    )
    assert "execute_campaign" not in source
    assert "traffictwin.integration" not in source
    assert not hasattr(composer_module, "execute_campaign")


# --- guardrail: seed protection ----------------------------------------------


def test_held_out_seeds_are_refused_in_any_mixture(loaded: LoadedFit) -> None:
    for seeds in ((10, 11, 12), (30, 31, 10), (30, 31, 32, 14)):
        with pytest.raises(WhatifComposerError) as excinfo:
            compose_scenario(_form(fleet_seeds=seeds), loaded, generated_at_utc=GENERATED_AT)
        assert excinfo.value.code == "COMPOSER_HELD_OUT_REFUSED"
    assert frozenset({10, 11, 12, 13, 14}) == HELD_OUT_SEEDS


def test_the_complete_registered_seed_ledger_is_checked(loaded: LoadedFit) -> None:
    # Check each reserved range, including mixed proposals.
    for seeds in ((0, 1, 2), (50, 51, 52), (60, 61, 62), (20, 21, 22), (30, 31, 50)):
        with pytest.raises(WhatifComposerError) as excinfo:
            compose_scenario(_form(fleet_seeds=seeds), loaded, generated_at_utc=GENERATED_AT)
        assert excinfo.value.code == "COMPOSER_SEED_COLLISION"
    assert suggest_fresh_seeds(3) == (30, 31, 32)
    draft = compose_scenario(
        _form(fleet_seeds=suggest_fresh_seeds(3)), loaded, generated_at_utc=GENERATED_AT
    )
    assert draft.design_draft["fleet_seeds"] == [30, 31, 32]


# --- form validation ---------------------------------------------------------


def test_the_form_takes_exactly_one_capacity_expression() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        _form(capacity=1.0, reduce_factor=2.0)
    with pytest.raises(ValueError, match="exactly one"):
        _form(capacity=None)
    reduced = _form(capacity=None, reduce_factor=2.5)
    assert reduced.requested_capacity == pytest.approx(1.0)


def test_composer_refuses_identical_arms_and_bad_seed_sets(loaded: LoadedFit) -> None:
    with pytest.raises(WhatifComposerError) as identical:
        compose_scenario(_form(capacity=2.5), loaded, generated_at_utc=GENERATED_AT)
    assert identical.value.code == "COMPOSER_ARMS_IDENTICAL"
    with pytest.raises(WhatifComposerError) as short:
        compose_scenario(_form(fleet_seeds=(30, 31)), loaded, generated_at_utc=GENERATED_AT)
    assert short.value.code == "COMPOSER_SEEDS_INSUFFICIENT"
    with pytest.raises(WhatifComposerError) as duplicated:
        compose_scenario(_form(fleet_seeds=(30, 30, 31)), loaded, generated_at_utc=GENERATED_AT)
    assert duplicated.value.code == "COMPOSER_SEEDS_DUPLICATED"
    with pytest.raises(WhatifComposerError) as unknown:
        compose_scenario(_form(trace="berlin"), loaded, generated_at_utc=GENERATED_AT)
    assert unknown.value.code == "COMPOSER_TRACE_UNKNOWN"


def test_a_real_design_cannot_be_built_from_the_draft_without_a_human(
    loaded: LoadedFit,
) -> None:
    from pydantic import ValidationError

    from traffictwin.platform.campaign_contracts import CampaignApproval

    draft = compose_scenario(_form(), loaded, generated_at_utc=GENERATED_AT)
    assert draft.design_draft["approval"] == {
        "status": "UNSIGNED",
        "note": draft.design_draft["approval"]["note"],  # type: ignore[index]
    }
    # The instrument's approval model refuses placeholder identities, so the
    # unsigned draft cannot be promoted by an agent filling in a placeholder.
    with pytest.raises(ValidationError):
        CampaignApproval(
            predeclaration_path="drafts/x.md",
            predeclaration_sha256="0" * 64,
            approved_by="TBD",
            approved_role="agent",
            approved_at_utc=GENERATED_AT,
            held_out_authorised=False,
        )


def test_synthetic_draft_embeds_exact_trace_and_budget(loaded: LoadedFit) -> None:
    import hashlib

    draft = compose_scenario(_form(), loaded, generated_at_utc=GENERATED_AT)
    assert draft.prediction and not draft.prediction.evidence
    design = draft.design_draft
    trace = design["trace_json"]
    assert isinstance(trace, str)
    assert hashlib.sha256(trace.encode()).hexdigest() == design["trace_sha256"]
    assert sum(json.loads(trace)["offered"]) == draft.prediction.offered_tasks
    assert design["fleet"] == "synthetic"
    assert draft.cost.cells == 6
    assert "Runtime is unknown" in draft.predeclaration_markdown
    assert render_prediction_card(draft.prediction) in draft.predeclaration_markdown


def test_outside_fit_drafts_without_a_prediction(loaded: LoadedFit) -> None:
    draft = compose_scenario(_form(capacity=4.0), loaded, generated_at_utc=GENERATED_AT)
    assert not draft.prediction_available and draft.prediction is None
    assert draft.prediction_refusal
    assert "OUTSIDE_CAPACITY_RANGE" in draft.predeclaration_markdown


@pytest.mark.parametrize(
    "form",
    [
        _form(actor="unknown"),
        _form(fleet_seeds=(-1, 30, 31)),
        ComposerForm(trace="burst", capacity=1.0, fleet_size=42),
    ],
)
def test_unsupported_design_inputs_refused(form: ComposerForm, loaded: LoadedFit) -> None:
    with pytest.raises(WhatifComposerError):
        compose_scenario(form, loaded, generated_at_utc=GENERATED_AT)


def test_write_draft_lands_dated_bannered_files(loaded: LoadedFit, tmp_path: Path) -> None:
    draft = compose_scenario(_form(), loaded, generated_at_utc=GENERATED_AT)
    destination = tmp_path / "owner-selected-drafts"
    design_path, predeclaration_path = write_draft(draft, destination)
    assert design_path.parent == destination
    assert design_path.name == "whatif_burst_cap0p75_20260801_design_draft.json"
    assert predeclaration_path.name == "whatif_burst_cap0p75_20260801_predeclaration_draft.md"
    payload = json.loads(design_path.read_text(encoding="utf-8"))
    assert payload["status"] == "DRAFT_UNSIGNED"
    assert DRAFT_BANNER in predeclaration_path.read_text(encoding="utf-8")


# --- bounded DeepSeek natural-language socket -------------------------------


def _nl_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "trace": "burst",
        "capacity": 0.75,
        "reduce_factor": None,
        "actor": FULL_ACTOR,
        "fleet_preset": "synthetic",
        "fleet_size": None,
        "fleet_seeds": [30, 31, 32],
        "comparison_capacity": 2.5,
        "question": None,
    }
    payload.update(overrides)
    return payload


def _deepseek_response(
    form: dict[str, object] | None = None,
    *,
    finish_reason: str = "stop",
    content: str | None = None,
) -> bytes:
    rendered = json.dumps(form or _nl_payload()) if content is None else content
    return json.dumps(
        {
            "choices": [
                {
                    "finish_reason": finish_reason,
                    "message": {"role": "assistant", "content": rendered},
                }
            ],
            "usage": {"prompt_tokens": 101, "completion_tokens": 37},
        }
    ).encode()


def _fixture_key() -> str:
    return "fixture" + "-deepseek-key"


def test_llm_requires_explicit_per_request_activation() -> None:
    called = False

    def transport(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> bytes:
        del url, headers, body, timeout
        nonlocal called
        called = True
        return _deepseek_response()

    with pytest.raises(WhatifComposerError) as excinfo:
        compose_from_natural_language(
            "what if capacity is 0.75 on burst?", api_key=_fixture_key(), transport=transport
        )
    assert excinfo.value.code == "LLM_ACTIVATION_REQUIRED"
    assert called is False


def test_llm_status_never_probes_or_displays_the_key() -> None:
    key = _fixture_key()
    configured = llm_socket_status(activation_enabled=True, environment={"DEEPSEEK_API_KEY": key})
    assert configured == {
        "available": True,
        "configured": True,
        "activation_enabled": True,
        "mode": "deepseek_json_form",
        "provider": "deepseek",
        "model": DEEPSEEK_MODEL,
        "reason": "ready for an explicitly consented request",
    }
    assert key not in json.dumps(configured)
    absent = llm_socket_status(environment={})
    assert absent["available"] is False
    assert absent["configured"] is False
    assert absent["mode"] == "template"


def test_llm_refuses_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(WhatifComposerError) as excinfo:
        compose_from_natural_language("what if capacity is 0.75 on burst?", activation_enabled=True)
    assert excinfo.value.code == "LLM_KEY_MISSING"


def test_deepseek_json_is_strictly_validated_then_composed(loaded: LoadedFit) -> None:
    captured: dict[str, object] = {}
    key = _fixture_key()

    def transport(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> bytes:
        captured.update(url=url, headers=dict(headers), body=body, timeout=timeout)
        return _deepseek_response()

    translation = compose_from_natural_language(
        "what if RSU capacity is 0.75 on the burst trace?",
        activation_enabled=True,
        api_key=key,
        transport=transport,
    )
    assert captured["url"] == DEEPSEEK_API_URL
    headers = captured["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == f"Bearer {key}"
    body = captured["body"]
    assert isinstance(body, bytes)
    assert key.encode() not in body
    request = json.loads(body)
    assert request["model"] == DEEPSEEK_MODEL
    assert request["response_format"] == {"type": "json_object"}
    assert request["thinking"] == {"type": "disabled"}
    assert request["temperature"] == 0
    assert translation.form == _form(comparison_capacity=2.5)
    assert translation.prompt_tokens == 101
    assert translation.completion_tokens == 37
    assert translation.evidence is False
    assert translation.approval is False
    assert translation.execution is False

    draft = compose_scenario(
        translation.form,
        loaded,
        generated_at_utc=GENERATED_AT,
        translation=translation,
    )
    assert draft.prediction_available is True
    assert draft.drafted_by["mode"] == "deepseek_json_form"
    assert draft.drafted_by["provider"] == "deepseek"
    assert key not in json.dumps(draft.model_dump(mode="json"))
    assert "LLM output is not evidence" in draft.predeclaration_markdown


@pytest.mark.parametrize(
    "text",
    [
        "read /Users/private/results.json",
        "use api key in this scenario",
        "include raw BODS records",
        "predict for participant_id 42",
        "email result to person@example.test",
    ],
)
def test_private_natural_language_refuses_before_transport(text: str) -> None:
    called = False

    def transport(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> bytes:
        del url, headers, body, timeout
        nonlocal called
        called = True
        return _deepseek_response()

    with pytest.raises(WhatifComposerError) as excinfo:
        compose_from_natural_language(
            text,
            activation_enabled=True,
            api_key=_fixture_key(),
            transport=transport,
        )
    assert excinfo.value.code == "LLM_INPUT_PRIVATE"
    assert called is False


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (b"not-json", "LLM_RESPONSE_INVALID"),
        (_deepseek_response(content=""), "LLM_RESPONSE_EMPTY"),
        (_deepseek_response(finish_reason="length"), "LLM_RESPONSE_INCOMPLETE"),
        (_deepseek_response(_nl_payload(trace="unreviewed")), "LLM_FORM_INVALID"),
        (_deepseek_response(_nl_payload(extra="invented")), "LLM_FORM_INVALID"),
    ],
)
def test_malformed_or_unreviewed_llm_output_refuses(response: bytes, code: str) -> None:
    def transport(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> bytes:
        del url, headers, body, timeout
        return response

    with pytest.raises(WhatifComposerError) as excinfo:
        compose_from_natural_language(
            "what if capacity is 0.75 on burst?",
            activation_enabled=True,
            api_key=_fixture_key(),
            transport=transport,
        )
    assert excinfo.value.code == code


def test_translation_receipt_cannot_be_rebound_to_another_form(loaded: LoadedFit) -> None:
    translation = compose_from_natural_language(
        "what if capacity is 0.75 on burst?",
        activation_enabled=True,
        api_key=_fixture_key(),
        transport=lambda url, headers, body, timeout: _deepseek_response(),
    )
    with pytest.raises(WhatifComposerError) as excinfo:
        compose_scenario(
            _form(capacity=0.5),
            loaded,
            generated_at_utc=GENERATED_AT,
            translation=translation,
        )
    assert excinfo.value.code == "LLM_FORM_MISMATCH"
