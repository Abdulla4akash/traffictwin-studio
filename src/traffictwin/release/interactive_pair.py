"""Private single-file offline explorer for one verified synthetic What-If pair.

Only a pair published by the What-If Studio generator is accepted. The pair is
re-opened through :func:`load_saved_whatif_pair` (receipt, identities and bundle
fingerprints) and must match the fingerprints of the runs the caller displayed.
Every number in the document is computed here by the existing deterministic
services; the embedded script only formats, selects and draws. The document
carries no local paths, notes or workspace content and makes no network request.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Literal

from traffictwin.canonical.tables import CanonicalTables
from traffictwin.demo.preview import SIGNALS, trace_samples
from traffictwin.ingestion.bundle import BundleValidationResult
from traffictwin.metrics.comparison import MetricComparison, compare_metric_collections
from traffictwin.metrics.engine import compute_metrics_for_bundle
from traffictwin.release.queue_preview import queue_preview
from traffictwin.rendering.task_timeline import trace_card
from traffictwin.synthetic.bundles import DETERMINISTIC_CREATED_AT
from traffictwin.synthetic.queue_lab import LIMITATIONS as PLANNER_LIMITATIONS
from traffictwin.synthetic.queue_lab import MODEL as PLANNER_MODEL
from traffictwin.synthetic.whatif_pair import (
    EVIDENCE_LABELS,
    STUDIO_EVIDENCE_SENTENCE,
    SavedWhatIfPair,
    WhatIfPairError,
    load_saved_whatif_pair,
)
from traffictwin.task_timeline import TaskTimeline
from traffictwin.ui.state import active_incident_labels, replay_window_counts

SCHEMA = "traffictwin.interactive_pair.v1"
GENERATOR = "TrafficTwin synthetic generator"
MAX_DOCUMENT_BYTES = 12_000_000
Role = Literal["baseline", "variation"]
ROLES: tuple[Role, Role] = ("baseline", "variation")
_TEMPLATE = "pair_explorer.html"
_STYLES = "pair_explorer.css"
_SCRIPT = "pair_explorer.js"

LIMITS = (
    "Synthetic, deterministic and local. Not Manchester observation, live traffic, SUMO or VEC.",
    "Differences describe two generated runs. They do not establish cause.",
    "Positions are recorded samples only; the explorer shows the latest sample at or "
    "before the selected time and never interpolates.",
    "Task IDs are compared within one run. The same ID in the other run is not assumed "
    "to be the same request.",
    "Queue planning shows precomputed default settings only. Other settings need the "
    "installed TrafficTwin app.",
)


class PairExportError(ValueError):
    """A typed refusal with a short user-facing message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PairSelection:
    """Optional view context captured from the app. Unmatched values are dropped."""

    signal: str | None = None
    time_s: float | None = None
    task_id: str | None = None


@dataclass(frozen=True)
class InteractivePairExport:
    """One standalone HTML document and its identity."""

    file_name: str
    document: bytes
    sha256: str
    payload_sha256: str
    pair_id: str
    notes: tuple[str, ...]


def _fixed_clock() -> datetime:
    return datetime.fromisoformat(DETERMINISTIC_CREATED_AT.replace("Z", "+00:00")).astimezone(UTC)


def _finite(value: object) -> object:
    """Keep JSON scalars; non-finite numbers become missing, never zero."""

    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def verify_whatif_pair(
    baseline_path: Path,
    variation_path: Path,
    *,
    baseline_fingerprint: str | None,
    variation_fingerprint: str | None,
) -> SavedWhatIfPair:
    """Accept only the two runs of one saved generator pair, exactly as displayed."""

    if not baseline_fingerprint or not variation_fingerprint:
        raise PairExportError("unverified", "Both runs must be validated before export.")
    if baseline_path.name != "baseline" or variation_path.name != "variation":
        raise PairExportError(
            "not_whatif_pair", "Only a pair created in What-If Studio can be exported."
        )
    try:
        root = baseline_path.parent
        if root.is_symlink() or root.resolve(strict=True) != variation_path.parent.resolve(
            strict=True
        ):
            raise PairExportError(
                "mixed_pair", "Baseline and variation come from different What-If pairs."
            )
        pair = load_saved_whatif_pair(root)
    except WhatIfPairError as exc:
        raise PairExportError("unverified", exc.args[0]) from exc
    except OSError as exc:
        raise PairExportError("unverified", "The saved pair could not be opened.") from exc
    receipt = pair.receipt
    checks = (
        receipt.baseline_bundle_fingerprint == pair.baseline.fingerprint == baseline_fingerprint,
        receipt.variation_bundle_fingerprint == pair.variation.fingerprint == variation_fingerprint,
    )
    if not all(checks):
        raise PairExportError(
            "changed_pair", "The displayed runs differ from the saved pair. Reload and retry."
        )
    base_seed, var_seed = pair.baseline.seed, pair.variation.seed
    if (
        base_seed is None
        or var_seed is None
        or base_seed.provenance.created_by != GENERATOR
        or var_seed.provenance.created_by != GENERATOR
        or var_seed.parent_seed_id != base_seed.seed_id
        or not receipt.changed_parameters
    ):
        raise PairExportError(
            "not_generated", "Only runs from the TrafficTwin synthetic generator can be exported."
        )
    return pair


def _frames(tables: CanonicalTables) -> list[dict[str, object]]:
    """Recorded positions only, grouped by their own timestamps."""

    by_time: dict[float, list[dict[str, object]]] = {}
    for row in tables.vehicles:
        if row.x is not None and row.y is not None:
            by_time.setdefault(row.timestamp_s, []).append(
                {
                    "id": row.vehicle_id,
                    "x": _finite(row.x),
                    "y": _finite(row.y),
                    "speed": _finite(row.speed_mps),
                    "lane": row.lane,
                }
            )
    frames: list[dict[str, object]] = []
    for time, vehicles in sorted(by_time.items()):
        counts = replay_window_counts(tables, time) if tables.tasks else None
        frames.append(
            {
                "time": time,
                "vehicles": sorted(vehicles, key=lambda v: str(v["id"])),
                "incidents": active_incident_labels(tables, time),
                "arrivals": counts["task_arrivals"] if counts else None,
                "completions": counts["task_completions"] if counts else None,
            }
        )
    return frames


def _plan_summary(preview: Mapping[str, object]) -> dict[str, object]:
    """Keep the computed plan outcomes; per-event replays stay in the app."""

    offers = preview["offers"]
    plans = preview["plans"]
    assert isinstance(offers, list) and isinstance(plans, list)
    return {
        "model": preview["model"],
        "settings": preview["settings"],
        "offers": len(offers),
        "excluded": preview["excluded"],
        "plans": [
            {
                "title": plan["title"],
                "cost": plan["cost"],
                "minimum": plan["minimum"],
                "cases": [
                    {k: case[k] for k in ("on_time", "gained", "lost", "rejected")}
                    for case in plan["cases"]
                ],
            }
            for plan in plans
        ],
    }


def _side(role: Role, bundle: BundleValidationResult) -> dict[str, object]:
    manifest = bundle.manifest
    assert manifest is not None
    timeline = TaskTimeline(bundle)
    planner: dict[str, object] | None
    planner_note: str | None = None
    try:
        preview = queue_preview(timeline)
    except (ValueError, ArithmeticError) as exc:
        planner, planner_note = None, f"Queue planning is unavailable for this run: {exc}"
    else:
        planner = _plan_summary(preview)
    tasks = []
    for index, task in enumerate(timeline.tasks):
        card = asdict(trace_card(timeline.trace(index)))
        tasks.append(
            {
                "id": task.task_id,
                "vehicle": task.vehicle_id,
                "time": task.arrival_time_s,
                "outcome": card["outcome"],
                "card": card,
            }
        )
    return {
        "role": role,
        "run_id": manifest.run.run_id,
        "bundle_id": manifest.bundle.bundle_id,
        "seed_id": manifest.run.seed_id,
        "algorithm": manifest.run.algorithm,
        "random_seed": manifest.run.random_seed,
        "fingerprint": bundle.fingerprint,
        "validation": bundle.report.status.value,
        "traces": {
            name: [[t, _finite(v)] for t, v in trace_samples(bundle.canonical, name)]
            for name in SIGNALS
        },
        "frames": _frames(bundle.canonical),
        "tasks": tasks,
        "planner": planner,
        "planner_note": planner_note,
    }


def _metric_row(item: MetricComparison) -> dict[str, object]:
    return {
        "key": item.metric_key,
        "baseline": _finite(item.baseline),
        "variation": _finite(item.variation),
        "unit": item.unit,
        "delta": _finite(item.absolute_delta),
        "relative": _finite(item.relative_delta),
        "direction": item.direction.value,
        "status": item.status.value,
        "reasons": [reason.value for reason in item.reason_codes],
    }


def _bounds(sides: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    times: list[float] = []
    xs: list[float] = []
    ys: list[float] = []
    for side in sides.values():
        for frame in side["frames"]:  # type: ignore[attr-defined]
            times.append(frame["time"])
            for v in frame["vehicles"]:
                xs.append(v["x"])
                ys.append(v["y"])
        for samples in side["traces"].values():  # type: ignore[attr-defined]
            times.extend(t for t, _ in samples)
        times.extend(task["time"] for task in side["tasks"])  # type: ignore[attr-defined]
    return {
        "time": [min(times), max(times)] if times else None,
        "x": [min(xs), max(xs)] if xs else None,
        "y": [min(ys), max(ys)] if ys else None,
        "frame_times": sorted(
            {f["time"] for side in sides.values() for f in side["frames"]}  # type: ignore[attr-defined]
        ),
    }


def _selection(
    selection: PairSelection | None,
    sides: Mapping[str, Mapping[str, object]],
    frame_times: list[float],
) -> dict[str, object]:
    chosen = selection or PairSelection()
    notes: list[str] = []
    signal = chosen.signal if chosen.signal in SIGNALS else None
    if chosen.signal is not None and signal is None:
        notes.append("The selected signal is not part of this export.")
    time = chosen.time_s
    if time is not None and (not math.isfinite(time) or time not in frame_times):
        notes.append("The selected time has no recorded position frame and was not kept.")
        time = None
    task = None
    task_roles: list[str] = []
    if chosen.task_id is not None:
        task_roles = [
            role
            for role, side in sides.items()
            if any(t["id"] == chosen.task_id for t in side["tasks"])  # type: ignore[attr-defined]
        ]
        if task_roles:
            task = chosen.task_id
        else:
            notes.append("The selected task is not in either run and was not kept.")
    return {
        "signal": signal or next(iter(SIGNALS)),
        "time": time,
        "task": task,
        "task_roles": task_roles,
        "notes": notes,
    }


def _canonical(payload: object) -> str:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def pair_export_payload(
    pair: SavedWhatIfPair, selection: PairSelection | None = None
) -> dict[str, object]:
    """Deterministic, path-free data for the explorer."""

    receipt = pair.receipt
    sides = {
        "baseline": _side("baseline", pair.baseline),
        "variation": _side("variation", pair.variation),
    }
    metrics = [
        compute_metrics_for_bundle(r, clock=_fixed_clock) for r in (pair.baseline, pair.variation)
    ]
    report = compare_metric_collections(
        metrics[0],
        metrics[1],
        baseline_seed=pair.baseline.seed,
        variation_seed=pair.variation.seed,
        clock=_fixed_clock,
    )
    bounds = _bounds(sides)
    payload: dict[str, object] = {
        "schema": SCHEMA,
        "pair": {
            "pair_id": receipt.pair_id,
            "request_fingerprint": receipt.request_fingerprint,
            "experiment_id": receipt.experiment_id,
            "synthetic_label": receipt.synthetic_label,
            "validation_standing": receipt.validation_standing,
            "evidence_labels": list(EVIDENCE_LABELS),
            "statement": STUDIO_EVIDENCE_SENTENCE,
            "source": "TrafficTwin What-If Studio · verified saved pair",
        },
        "changed": [
            {
                "field": item.field_path,
                "label": item.semantic_label,
                "unit": item.unit,
                "baseline": _finite(item.baseline_value),
                "variation": _finite(item.variation_value),
            }
            for item in receipt.changed_parameters
        ],
        "metrics": [_metric_row(m) for m in report.comparable_metrics],
        "unavailable_metrics": [_metric_row(m) for m in report.unavailable_comparisons],
        "warnings": [str(w) for w in report.warnings],
        "signals": dict(SIGNALS),
        "runs": sides,
        "bounds": bounds,
        "selection": _selection(selection, sides, bounds["frame_times"]),  # type: ignore[arg-type]
        "planner": {"model": PLANNER_MODEL, "scope": PLANNER_LIMITATIONS},
        "limits": list(LIMITS),
    }
    return json.loads(_canonical(payload))  # type: ignore[no-any-return]


def _script_json(payload: Mapping[str, object]) -> str:
    """JSON that can never close its script element or be parsed as markup."""

    return (
        _canonical(payload)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def _csp_hash(source: str) -> str:
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def _fill(template: str, values: Mapping[str, str]) -> str:
    """Single-pass substitution; inserted content is never rescanned."""

    parts = [template]
    for marker, value in values.items():
        head, *rest = parts[-1].split(marker)
        if len(rest) != 1:
            raise PairExportError("template", "The export template is damaged.")
        parts[-1:] = [head, value, rest[0]]
    return "".join(parts)


def render_pair_document(payload: Mapping[str, object]) -> str:
    """Assemble the dedicated template. Data sits in an inert JSON block."""

    here = Path(__file__).parent
    try:
        template = (here / _TEMPLATE).read_text(encoding="utf-8")
        styles = (here / _STYLES).read_text(encoding="utf-8")
        script = (here / _SCRIPT).read_text(encoding="utf-8")
    except OSError as exc:
        raise PairExportError("template", "The export template is not installed.") from exc
    pair = payload["pair"]
    assert isinstance(pair, Mapping)
    csp = (
        "default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; "
        f"style-src {_csp_hash(styles)}; script-src {_csp_hash(script)}"
    )
    return _fill(
        template,
        {
            "__PAIR_CSP__": escape(csp, quote=False).replace('"', "&quot;"),
            "__PAIR_TITLE__": escape(f"TrafficTwin What-If · {pair['pair_id']}"),
            "__PAIR_STYLES__": styles,
            "__PAIR_DATA__": _script_json(payload),
            "__PAIR_SCRIPT__": script,
        },
    )


def build_interactive_pair(
    baseline_path: Path,
    variation_path: Path,
    *,
    baseline_fingerprint: str | None,
    variation_fingerprint: str | None,
    selection: PairSelection | None = None,
) -> InteractivePairExport:
    """Verify, compute and assemble one offline document. Raises PairExportError."""

    pair = verify_whatif_pair(
        baseline_path,
        variation_path,
        baseline_fingerprint=baseline_fingerprint,
        variation_fingerprint=variation_fingerprint,
    )
    payload = pair_export_payload(pair, selection)
    payload_sha = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
    payload["integrity"] = {"payload_sha256": payload_sha}
    text = render_pair_document(payload)
    private = {str(baseline_path.parent.resolve()), str(Path.home())}
    if any(p and p != "/" and p in text for p in private):
        raise PairExportError("private_path", "The export would include a local path.")
    document = text.encode("utf-8")
    if len(document) > MAX_DOCUMENT_BYTES:
        raise PairExportError("too_large", "This pair is too large for a single-file export.")
    selected = payload["selection"]
    assert isinstance(selected, dict)
    return InteractivePairExport(
        file_name=f"{pair.receipt.pair_id}-interactive.html",
        document=document,
        sha256=hashlib.sha256(document).hexdigest(),
        payload_sha256=payload_sha,
        pair_id=pair.receipt.pair_id,
        notes=tuple(selected["notes"]),
    )
