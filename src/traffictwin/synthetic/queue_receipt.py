"""Reproduce a saved queue comparison against the selected source, without writing it."""

from __future__ import annotations

import json
from dataclasses import dataclass

from traffictwin.integration.sumo_recording import Recording
from traffictwin.synthetic.queue_lab import (
    CASES,
    MODEL,
    BurstSettings,
    Comparison,
    QueueSettings,
    compare_burst,
    compare_plans,
)
from traffictwin.task_timeline import TaskTimeline

MAX_RECEIPT_MIB = 8


@dataclass(frozen=True)
class Reproduced:
    report: Comparison
    which: int
    case: int
    focus: int | None


def verify_comparison(source: TaskTimeline | Recording, document: bytes) -> Reproduced:
    """Regenerate the full versioned JSON. A match verifies reproducibility only.

    All task IDs, vehicles, arrival times and execution targets come from the
    selected input. A receipt cannot supply paths, code or a substitute trace.
    """

    if not 0 < len(document) <= MAX_RECEIPT_MIB * 1024 * 1024:
        raise ValueError(f"Choose an original comparison up to {MAX_RECEIPT_MIB} MiB.")
    try:
        data = json.loads(document.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Choose the original queue comparison JSON.") from exc
    if not isinstance(data, dict) or data.get("model") != MODEL:
        raise ValueError("This file is not a supported queue comparison.")
    if not source.fingerprint or data.get("source_fingerprint") != source.fingerprint:
        raise ValueError("The input fingerprint differs. Reopen the same run or XML files.")
    try:
        settings = QueueSettings.model_validate(data["settings"])
        which, case = data["selected_index"], data["selected_case"]
        if type(which) is not int or type(case) is not int or case not in CASES:
            raise ValueError
        if isinstance(source, Recording):
            number = data["frame"]["frame_number"]
            if type(number) is not int:
                raise ValueError
            first = data["workload"][0]
            burst = BurstSettings(
                size_bytes=first["size_bytes"],
                cycles=first["cycles"],
                deadline_ms=first["deadline_ms"],
            )
            report = compare_burst(source, number - 1, burst, settings)
        else:
            anchor = data["score_from_task"]
            if not isinstance(anchor, str):
                raise ValueError
            report = compare_plans(source, settings, from_task=anchor)
        focus = None
        if data["focus_task"] is not None:
            focus = next(i for i, o in enumerate(report.workload) if o.task == data["focus_task"])
        rebuilt = report.export(which, case, focus=focus).encode("utf-8")
    except (KeyError, IndexError, StopIteration, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            "The saved settings or selection cannot be replayed on this input."
        ) from exc
    if rebuilt != document:
        raise ValueError(
            "The regenerated comparison differs from the file. Check the original download, "
            "including its formatting."
        )
    return Reproduced(report, which, case, focus)
