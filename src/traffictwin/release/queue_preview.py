"""Project the same synthetic schedules into the offline demo, without new inputs."""

from __future__ import annotations

from dataclasses import asdict

from traffictwin.synthetic.queue_lab import (
    CASES,
    LIMITATIONS,
    MODEL,
    QueueSettings,
    compare_plans,
    explain_change,
)
from traffictwin.task_timeline import TaskTimeline


def queue_preview(timeline: TaskTimeline) -> dict[str, object]:
    """Only used after the builder verifies the bundled example byte for byte."""

    comparison = compare_plans(timeline, QueueSettings())
    plans = []
    for index, result in enumerate(comparison.plans):
        cases = []
        for case in CASES:
            pair = comparison.match(index, case)
            cases.append(
                {
                    "on_time": result.successes[case],
                    "gained": len(pair.gained),
                    "lost": len(pair.lost),
                    "rejected": pair.rejected,
                    "events": [
                        {
                            "path": event.path,
                            "status": event.status,
                            "stages_us": event.stages(),
                            "explanation": explain_change(pair.reference[i], event),
                        }
                        for i, event in enumerate(pair.alternative)
                    ],
                }
            )
        plans.append(
            {
                "title": result.plan.title,
                "cost": result.cost,
                "minimum": min(result.successes),
                "cases": cases,
            }
        )
    return {
        "model": MODEL,
        "scope": LIMITATIONS,
        "settings": comparison.settings.model_dump(),
        "offers": [asdict(offer) for offer in comparison.workload],
        "excluded": comparison.excluded,
        "plans": plans,
    }
