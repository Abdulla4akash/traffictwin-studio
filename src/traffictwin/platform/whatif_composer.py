"""Compose unsigned synthetic scenarios locally, with optional consented form extraction."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal, cast
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import Field, ValidationError, model_validator

from traffictwin.platform.campaign_contracts import (
    CAMPAIGN_METHOD_VERSION,
    CampaignArm,
    CampaignBudget,
)
from traffictwin.platform.outcome_predictor import (
    BASELINE_ACTOR,
    FLEET_PRESET,
    FLEET_SIZE,
    FULL_ACTOR,
    PRIMARY_METRIC,
    TRACE_DEMAND,
    LoadedFit,
    PredictionRecord,
    PredictionRefusal,
    PredictorModel,
    VecScenario,
    predict,
    trace_json,
)

COMPOSER_METHOD_VERSION: Literal["synthetic-composer-1"] = "synthetic-composer-1"
DEEPSEEK_API_URL: Literal["https://api.deepseek.com/chat/completions"] = (
    "https://api.deepseek.com/chat/completions"
)
DEEPSEEK_MODEL: Literal["deepseek-v4-flash"] = "deepseek-v4-flash"
DEEPSEEK_MAX_INPUT_CHARACTERS = 1_000
DEEPSEEK_MAX_RESPONSE_BYTES = 16_384
DEEPSEEK_TIMEOUT_SECONDS = 20.0

BASELINE_REFERENCE_CAPACITY = 2.5

# Keep the platform-wide reservations shared with the benchmark protocol.
HELD_OUT_SEEDS = frozenset({10, 11, 12, 13, 14})

REGISTERED_SEED_COHORTS: dict[str, frozenset[int]] = {
    "held-out": HELD_OUT_SEEDS,
    "reserved": frozenset({0, 1, 2, 20, 21, 22, 23, 24, 50, 51, 52, 60, 61, 62}),
}

DRAFT_BANNER = (
    "DRAFT — UNSIGNED. This document was drafted by the what-if composer and "
    "approves nothing. Execution requires the campaign instrument's byte-bound "
    "approval: a typed human approver and this document's final SHA-256, which "
    "no composer output can supply."
)

_PREDICTION_BANNER = "PREDICTION — NOT EVIDENCE"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,80}$")
_NL_PRIVATE_PATTERNS = (
    re.compile(r"/(?:Users|home)/", re.IGNORECASE),
    re.compile(r"[A-Za-z]:\\Users\\", re.IGNORECASE),
    re.compile(r"\b(?:api[_ -]?key|password|credential|bearer|private[_ -]?key)\b", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b", re.IGNORECASE),
    re.compile(r"\braw\s+BODS\b", re.IGNORECASE),
    re.compile(r"\bparticipant(?:[_ -]?(?:id|code|response|data))?\b", re.IGNORECASE),
    re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE),
)

_DEEPSEEK_SYSTEM_PROMPT = f"""Translate one TrafficTwin what-if request into JSON only.
Return exactly these keys: trace, capacity, reduce_factor, actor, fleet_preset,
fleet_size, fleet_seeds, comparison_capacity, question. Allowed traces are
{", ".join(TRACE_DEMAND)}. Allowed actors are {FULL_ACTOR} and
{BASELINE_ACTOR}. fleet_preset must be {FLEET_PRESET}. Use exactly one
of capacity or reduce_factor; use null for the other. Defaults when omitted:
actor={FULL_ACTOR}, fleet_preset={FLEET_PRESET}, fleet_size=null,
fleet_seeds=[30,31,32], comparison_capacity=2.5, question=null. Do not infer
facts, outcomes, evidence, approval or execution. Example JSON:
{{"trace":"burst","capacity":0.75,"reduce_factor":null,
"actor":"{FULL_ACTOR}","fleet_preset":"{FLEET_PRESET}",
"fleet_size":null,"fleet_seeds":[30,31,32],"comparison_capacity":2.5,
"question":null}}"""
DEEPSEEK_PROMPT_TEMPLATE_DIGEST = hashlib.sha256(
    _DEEPSEEK_SYSTEM_PROMPT.encode("utf-8")
).hexdigest()

DeepSeekTransport = Callable[[str, Mapping[str, str], bytes, float], bytes]


class WhatifComposerError(RuntimeError):
    """Typed composer refusal; drafting fails closed, never silently."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class ComposerForm(PredictorModel):
    """The structured scenario form. NL never bypasses this schema (P-D1)."""

    trace: str
    capacity: float | None = None
    reduce_factor: float | None = None
    actor: str = FULL_ACTOR
    fleet_preset: str = FLEET_PRESET
    fleet_size: int | None = None
    fleet_seeds: tuple[int, ...] = (30, 31, 32)
    comparison_capacity: float | None = None
    question: str | None = Field(default=None, min_length=1, max_length=2000)

    @model_validator(mode="after")
    def validate_form(self) -> ComposerForm:
        if (self.capacity is None) == (self.reduce_factor is None):
            raise ValueError(
                "give exactly one of capacity or reduce_factor ('reduce xN' divides "
                f"the {BASELINE_REFERENCE_CAPACITY:g} reference capacity by N)"
            )
        if self.reduce_factor is not None and self.reduce_factor <= 1.0:
            raise ValueError("reduce_factor must be greater than 1")
        return self

    @property
    def requested_capacity(self) -> float:
        if self.capacity is not None:
            return self.capacity
        assert self.reduce_factor is not None
        return BASELINE_REFERENCE_CAPACITY / self.reduce_factor

    @property
    def baseline_capacity(self) -> float:
        if self.comparison_capacity is not None:
            return self.comparison_capacity
        return BASELINE_REFERENCE_CAPACITY


class DraftCost(PredictorModel):
    """Proposed hard limits only. Runtime and actual output are unknown."""

    cells: int
    max_total_output_bytes: int
    timeout_seconds: int = 60


class ComposerDraft(PredictorModel):
    """One composed scenario: tier-1 answer plus the tier-2 escalation pair."""

    record_type: Literal["whatif_scenario_draft"] = "whatif_scenario_draft"
    status: Literal["DRAFT_UNSIGNED"] = "DRAFT_UNSIGNED"
    method_version: Literal["synthetic-composer-1"] = COMPOSER_METHOD_VERSION
    synthetic: Literal[True] = True
    generated_at_utc: str
    slug: str
    form: ComposerForm
    prediction_available: bool
    prediction: PredictionRecord | None
    prediction_refusal: PredictionRefusal | None
    fit_digest: str
    design_draft: dict[str, object]
    predeclaration_markdown: str
    cost: DraftCost
    drafted_by: dict[str, str]


class NaturalLanguageTranslation(PredictorModel):
    provider: Literal["deepseek"] = "deepseek"
    model: Literal["deepseek-v4-flash"] = DEEPSEEK_MODEL
    prompt_template_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    response_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    form: ComposerForm
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    llm_output: Literal[True] = True
    evidence: Literal[False] = False
    approval: Literal[False] = False
    execution: Literal[False] = False
    external_transfer: Literal[True] = True


def _screen_natural_language(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise WhatifComposerError("LLM_INPUT_EMPTY", "enter a scenario before translation")
    if len(cleaned) > DEEPSEEK_MAX_INPUT_CHARACTERS:
        raise WhatifComposerError(
            "LLM_INPUT_TOO_LARGE",
            f"scenario text exceeds {DEEPSEEK_MAX_INPUT_CHARACTERS} characters",
        )
    if any(pattern.search(cleaned) for pattern in _NL_PRIVATE_PATTERNS):
        raise WhatifComposerError(
            "LLM_INPUT_PRIVATE",
            "scenario text contains private, credential, participant or raw-data material",
        )
    return cleaned


def _default_deepseek_transport(
    url: str, headers: Mapping[str, str], body: bytes, timeout_seconds: float
) -> bytes:
    request = Request(url, data=body, headers=dict(headers), method="POST")  # noqa: S310
    try:
        with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
            raw = cast(bytes, response.read(DEEPSEEK_MAX_RESPONSE_BYTES + 1))
    except HTTPError as error:
        if error.code in {401, 403}:
            code = "LLM_AUTH_FAILED"
        elif error.code == 402:
            code = "LLM_BILLING_UNAVAILABLE"
        elif error.code == 429:
            code = "LLM_RATE_LIMITED"
        else:
            code = "LLM_PROVIDER_UNAVAILABLE"
        raise WhatifComposerError(code, f"DeepSeek returned HTTP {error.code}") from error
    except (TimeoutError, URLError) as error:
        raise WhatifComposerError(
            "LLM_PROVIDER_UNAVAILABLE", "DeepSeek could not be reached within the timeout"
        ) from error
    if len(raw) > DEEPSEEK_MAX_RESPONSE_BYTES:
        raise WhatifComposerError("LLM_RESPONSE_TOO_LARGE", "DeepSeek response exceeded the limit")
    return raw


def _response_content(raw: bytes) -> tuple[str, int | None, int | None]:
    try:
        decoded = cast(object, json.loads(raw))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise WhatifComposerError(
            "LLM_RESPONSE_INVALID", "DeepSeek returned invalid JSON"
        ) from error
    if not isinstance(decoded, dict):
        raise WhatifComposerError("LLM_RESPONSE_INVALID", "DeepSeek response is not an object")
    choices = decoded.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise WhatifComposerError("LLM_RESPONSE_INVALID", "DeepSeek returned no single choice")
    choice = choices[0]
    if choice.get("finish_reason") != "stop":
        raise WhatifComposerError(
            "LLM_RESPONSE_INCOMPLETE", "DeepSeek output did not finish cleanly"
        )
    message = choice.get("message")
    if not isinstance(message, dict):
        raise WhatifComposerError("LLM_RESPONSE_INVALID", "DeepSeek returned no message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise WhatifComposerError("LLM_RESPONSE_EMPTY", "DeepSeek returned empty content")
    usage = decoded.get("usage")
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    if isinstance(usage, dict):
        raw_prompt_tokens = usage.get("prompt_tokens")
        raw_completion_tokens = usage.get("completion_tokens")
        if isinstance(raw_prompt_tokens, int) and raw_prompt_tokens >= 0:
            prompt_tokens = raw_prompt_tokens
        if isinstance(raw_completion_tokens, int) and raw_completion_tokens >= 0:
            completion_tokens = raw_completion_tokens
    return content, prompt_tokens, completion_tokens


def compose_from_natural_language(
    text: str,
    *,
    activation_enabled: bool = False,
    api_key: str | None = None,
    transport: DeepSeekTransport = _default_deepseek_transport,
) -> NaturalLanguageTranslation:
    """Translate bounded prose into the existing form; never predict or execute here."""

    if not activation_enabled:
        raise WhatifComposerError(
            "LLM_ACTIVATION_REQUIRED",
            "explicit per-request DeepSeek activation is required before external transfer",
        )
    cleaned = _screen_natural_language(text)
    key = api_key or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise WhatifComposerError("LLM_KEY_MISSING", "DEEPSEEK_API_KEY is not configured")
    request_payload = {
        "model": DEEPSEEK_MODEL,
        "messages": (
            {"role": "system", "content": _DEEPSEEK_SYSTEM_PROMPT},
            {"role": "user", "content": cleaned},
        ),
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
        "temperature": 0,
        "max_tokens": 256,
        "stream": False,
    }
    body = json.dumps(request_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    raw = transport(
        DEEPSEEK_API_URL,
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        body,
        DEEPSEEK_TIMEOUT_SECONDS,
    )
    content, prompt_tokens, completion_tokens = _response_content(raw)
    try:
        form = ComposerForm.model_validate_json(content)
    except ValidationError as error:
        raise WhatifComposerError(
            "LLM_FORM_INVALID", "DeepSeek output failed the strict ComposerForm schema"
        ) from error
    if form.trace not in TRACE_DEMAND:
        raise WhatifComposerError("LLM_FORM_INVALID", "DeepSeek selected an unreviewed trace")
    if form.actor not in {FULL_ACTOR, BASELINE_ACTOR}:
        raise WhatifComposerError("LLM_FORM_INVALID", "DeepSeek selected an unreviewed actor")
    if form.fleet_preset != FLEET_PRESET:
        raise WhatifComposerError("LLM_FORM_INVALID", "DeepSeek selected an unreviewed fleet")
    form = form.model_copy(update={"question": None})
    return NaturalLanguageTranslation(
        prompt_template_digest=DEEPSEEK_PROMPT_TEMPLATE_DIGEST,
        input_digest=hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
        response_digest=hashlib.sha256(raw).hexdigest(),
        form=form,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


def llm_socket_status(
    *,
    activation_enabled: bool = False,
    environment: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Report configuration without probing, displaying or hashing the key."""

    source = environment if environment is not None else os.environ
    configured = bool(source.get("DEEPSEEK_API_KEY"))
    return {
        "available": configured and activation_enabled,
        "configured": configured,
        "activation_enabled": activation_enabled,
        "mode": "deepseek_json_form" if configured else "template",
        "provider": "deepseek",
        "model": DEEPSEEK_MODEL,
        "reason": (
            "ready for an explicitly consented request"
            if configured and activation_enabled
            else "local structured form remains available; no external request is automatic"
        ),
    }


def compose_scenario(
    form: ComposerForm,
    loaded: LoadedFit,
    *,
    generated_at_utc: str,
    translation: NaturalLanguageTranslation | None = None,
) -> ComposerDraft:
    """Form in; prediction (or its refusal) plus the escalation drafts out."""

    if translation is not None and translation.form != form:
        raise WhatifComposerError(
            "LLM_FORM_MISMATCH", "translation receipt does not bind the supplied form"
        )
    if form.trace not in TRACE_DEMAND:
        raise WhatifComposerError("COMPOSER_TRACE_UNKNOWN", "Select a built-in synthetic trace.")
    if form.actor not in (FULL_ACTOR, BASELINE_ACTOR):
        raise WhatifComposerError("COMPOSER_ACTOR_UNKNOWN", "Select a synthetic service policy.")
    if form.fleet_preset != FLEET_PRESET or form.fleet_size not in (None, FLEET_SIZE):
        raise WhatifComposerError(
            "COMPOSER_FLEET_UNKNOWN", "Only the synthetic fleet is supported."
        )
    if len(form.fleet_seeds) > 64 or any(not 0 <= seed <= 2147483647 for seed in form.fleet_seeds):
        raise WhatifComposerError(
            "COMPOSER_SEEDS_INVALID", "Use up to 64 non-negative 31-bit seeds."
        )
    named_held_out = sorted(set(form.fleet_seeds) & HELD_OUT_SEEDS)
    if named_held_out:
        raise WhatifComposerError(
            "COMPOSER_HELD_OUT_REFUSED",
            f"Drafts cannot use reserved held-out seeds {named_held_out}.",
        )
    collisions = {
        cohort: sorted(set(form.fleet_seeds) & seeds)
        for cohort, seeds in REGISTERED_SEED_COHORTS.items()
        if set(form.fleet_seeds) & seeds
    }
    if collisions:
        fresh = suggest_fresh_seeds(len(form.fleet_seeds))
        raise WhatifComposerError(
            "COMPOSER_SEED_COLLISION",
            f"the proposed seeds collide with registered cohorts {collisions}; a draft "
            f"proposes fresh seeds (for example {fresh}) and a human fixes them at "
            "signing — the complete registered ledger is checked, not one hard-coded set",
        )
    if len(form.fleet_seeds) < 3:
        raise WhatifComposerError(
            "COMPOSER_SEEDS_INSUFFICIENT",
            "the campaign schema requires at least three fleet seeds "
            "(fewer cannot support the predeclared paired analysis)",
        )
    if len(set(form.fleet_seeds)) != len(form.fleet_seeds):
        raise WhatifComposerError(
            "COMPOSER_SEEDS_DUPLICATED", "fleet seeds must not contain duplicates"
        )
    requested = form.requested_capacity
    baseline = form.baseline_capacity
    if requested == baseline:
        raise WhatifComposerError(
            "COMPOSER_ARMS_IDENTICAL",
            f"the requested capacity {requested:g} equals the comparison arm "
            f"{baseline:g}; arms must be distinct cells — pick a different "
            "comparison_capacity",
        )

    scenario = VecScenario(
        trace=form.trace,
        capacity=requested,
        actor=form.actor,
        fleet_preset=form.fleet_preset,
        fleet_size=form.fleet_size,
    )
    outcome = predict(scenario, loaded)
    prediction: PredictionRecord | None = None
    refusal: PredictionRefusal | None = None
    if isinstance(outcome, PredictionRecord):
        prediction = outcome
    else:
        refusal = outcome

    slug = _slug(form, generated_at_utc)
    cells = 2 * len(form.fleet_seeds)
    cost = DraftCost(cells=cells, max_total_output_bytes=cells * 1024 * 1024)
    design_draft = _design_draft(form, slug, cost, generated_at_utc)
    drafted_by = (
        {
            "mode": "deepseek_json_form",
            "provider": translation.provider,
            "model": translation.model,
            "prompt_template_digest": translation.prompt_template_digest,
            "input_digest": translation.input_digest,
            "response_digest": translation.response_digest,
        }
        if translation is not None
        else {"mode": "template", "method_version": COMPOSER_METHOD_VERSION}
    )
    predeclaration = _predeclaration_markdown(
        form, design_draft, outcome, cost, generated_at_utc, drafted_by["mode"]
    )
    return ComposerDraft(
        generated_at_utc=generated_at_utc,
        slug=slug,
        form=form,
        prediction_available=prediction is not None,
        prediction=prediction,
        prediction_refusal=refusal,
        fit_digest=loaded.digest,
        design_draft=design_draft,
        predeclaration_markdown=predeclaration,
        cost=cost,
        drafted_by=drafted_by,
    )


def suggest_fresh_seeds(count: int) -> tuple[int, ...]:
    """The lowest seeds colliding with no registered cohort, starting at 30."""

    registered = frozenset().union(*REGISTERED_SEED_COHORTS.values())
    fresh: list[int] = []
    candidate = 30
    while len(fresh) < count:
        if candidate not in registered:
            fresh.append(candidate)
        candidate += 1
    return tuple(fresh)


def _slug(form: ComposerForm, generated_at_utc: str) -> str:
    capacity_text = f"{form.requested_capacity:g}".replace(".", "p")
    date_text = generated_at_utc[:10].replace("-", "")
    slug = f"whatif_{form.trace}_cap{capacity_text}_{date_text}"
    if not _SLUG_RE.fullmatch(slug):
        raise WhatifComposerError("COMPOSER_SLUG_INVALID", f"draft slug '{slug}' is not usable")
    return slug


def _design_draft(
    form: ComposerForm,
    slug: str,
    cost: DraftCost,
    generated_at_utc: str,
) -> dict[str, object]:
    content = trace_json(form.trace)
    requested = form.requested_capacity
    baseline_arm = CampaignArm(
        label="baseline",
        rsu_capacity_per_vehicle=form.baseline_capacity,
    )
    variation_arm = CampaignArm(label="variation", rsu_capacity_per_vehicle=requested)
    budget = CampaignBudget(
        max_cells=cost.cells,
        max_total_output_bytes=cost.max_total_output_bytes,
        halt_on_failure=True,
    )
    experiment_id = slug.replace("_", "-")
    run_id_prefix = slug.replace("_", "-")[:40]
    return {
        "record_type": "synthetic_campaign_design_draft",
        "status": "DRAFT_UNSIGNED",
        "banner": DRAFT_BANNER,
        "schema_mirrors": CAMPAIGN_METHOD_VERSION,
        "generated_at_utc": generated_at_utc,
        "experiment_id": experiment_id,
        "research_question": form.question
        or (
            f"What does capacity {requested:g} measure on the '{form.trace}' trace "
            f"for actor {form.actor}, against the cap-{form.baseline_capacity:g} "
            "comparison arm?"
        ),
        "run_id_prefix": run_id_prefix,
        "phase": "pilot",
        "approval": {
            "status": "UNSIGNED",
            "note": (
                "the campaign instrument requires a typed human approver and the "
                "final predeclaration SHA-256; placeholder identities are refused "
                "at the model boundary, so this draft cannot be executed as-is"
            ),
        },
        "trace_file": f"synthetic/{form.trace}.json",
        "trace_json": content,
        "trace_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "actor_id": form.actor,
        "fleet": FLEET_PRESET,
        "evaluator_seed": 0,
        "max_steps": len(TRACE_DEMAND[form.trace]),
        "timeout_seconds": cost.timeout_seconds,
        "baseline_arm": baseline_arm.model_dump(mode="json"),
        "variation_arms": [variation_arm.model_dump(mode="json")],
        "pairing_seed_source": "fleet_seed",
        "fleet_seeds": sorted(form.fleet_seeds),
        "primary_metric_key": PRIMARY_METRIC,
        "budget": budget.model_dump(mode="json"),
        "cost": cost.model_dump(mode="json"),
    }


def render_prediction_card(outcome: PredictionRecord | PredictionRefusal) -> str:
    if isinstance(outcome, PredictionRefusal):
        return f"**SYNTHETIC PREDICTION REFUSED** — `{outcome.code}` {outcome.detail}"
    scenario = outcome.scenario
    return (
        f"**{_PREDICTION_BANNER}**\n\n"
        f"Synthetic served fraction **{outcome.point:.1%}** of {outcome.offered_tasks} tasks "
        f"on `{scenario.trace}` at capacity {scenario.capacity:g} with `{scenario.actor}`. "
        f"Linear interpolation between capacities {outcome.capacity_bracket[0]:g} and "
        f"{outcome.capacity_bracket[1]:g}. Fit SHA-256 `{outcome.fit_digest}`."
    )


def _predeclaration_markdown(
    form: ComposerForm,
    design: dict[str, object],
    outcome: PredictionRecord | PredictionRefusal,
    cost: DraftCost,
    generated_at_utc: str,
    mode: str,
) -> str:
    return f"""# Synthetic what-if comparison

**{DRAFT_BANNER}**

Drafted {generated_at_utc} by {COMPOSER_METHOD_VERSION} ({mode}). LLM output is not evidence.

## Question

{design["research_question"]}

## Inputs and comparison

- Embedded trace `{design["trace_file"]}` (UTF-8 SHA-256 `{design["trace_sha256"]}`)
- Offered tasks by tick are {list(TRACE_DEMAND[form.trace])}.
- Policy `{form.actor}` on {FLEET_SIZE} synthetic vehicles.
- Compare capacity {form.requested_capacity!r} against {form.baseline_capacity!r} per vehicle.
- Pair arms by proposed fleet seeds {sorted(form.fleet_seeds)}. Recheck reservations before signing.
- Report paired differences in `{PRIMARY_METRIC}` with exclusions. No significance claim.
- Limit to {cost.cells} cells, {cost.timeout_seconds} seconds per cell and
  {cost.max_total_output_bytes} bytes total. Halt on failure. Runtime is unknown.

## Synthetic preview

{render_prediction_card(outcome)}

The example divides total served demand by total offered demand. Each tick expires
unused capacity. Full service uses all capacity and reserve-quarter uses 75%.
The preview ignores proposed seeds and supplies no measurements or uncertainty estimates.

## Human approval required

Leave unsigned until review. Approval must bind the final predeclaration SHA-256,
approver name, role and time. This draft grants no authority to execute.
"""


def write_draft(draft: ComposerDraft, destination_directory: Path) -> tuple[Path, Path]:
    """Write only to an explicit destination."""
    if not _SLUG_RE.fullmatch(draft.slug):
        raise WhatifComposerError("COMPOSER_SLUG_INVALID", "Invalid draft slug")
    directory = destination_directory
    directory.mkdir(parents=True, exist_ok=True)
    design_path = directory / f"{draft.slug}_design_draft.json"
    predeclaration_path = directory / f"{draft.slug}_predeclaration_draft.md"
    design_path.write_text(
        json.dumps(draft.model_dump(mode="json"), indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    predeclaration_path.write_text(draft.predeclaration_markdown, encoding="utf-8")
    return design_path, predeclaration_path
