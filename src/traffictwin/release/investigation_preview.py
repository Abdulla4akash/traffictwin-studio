"""Additional, source-linked measurements for the verified synthetic examples."""

import math
from itertools import product

from traffictwin.canonical.tables import CanonicalTables
from traffictwin.metrics.results import MetricCollection, MetricStatus
from traffictwin.synthetic.queue_allocation import score_allocation, targets_of
from traffictwin.synthetic.queue_lab import QueueSettings, offers_for
from traffictwin.task_timeline import TaskTimeline


def _number(metrics: MetricCollection, key: str) -> float | None:
    measurement = metrics.by_key().get(key)
    if measurement is None or measurement.status is not MetricStatus.AVAILABLE:
        return None
    value = measurement.value
    if isinstance(value, (float, int)) and math.isfinite(value):
        return float(value)
    return None


def _allocations(history: TaskTimeline) -> list[dict[str, object]]:
    """Precompute all speed-only choices for the small bundled networks."""
    jobs = offers_for(history)
    units = targets_of(jobs)
    if not 1 <= len(units) <= 3:
        return []
    settings = QueueSettings()
    rows = []
    for blocks in product(range(3), repeat=len(units)):
        allocation = dict(zip(units, blocks, strict=True))
        score = score_allocation(jobs, 0, settings, allocation)
        rows.append(
            {
                "allocation": allocation,
                "cost": score.cost,
                "cases": score.successes,
                "minimum": min(score.successes),
            }
        )
    return rows


def investigation_preview(
    history: TaskTimeline,
    tables: CanonicalTables,
    metrics: MetricCollection,
    *,
    include_plans: bool,
) -> dict[str, object]:
    """Keep source measurements independent of the optional queue model."""
    timed = sorted(
        (task.latency_ms, task.task_id)
        for task in history.tasks
        if task.latency_ms is not None and math.isfinite(task.latency_ms) and task.latency_ms >= 0
    )
    percentiles: dict[str, object] = {}
    for p in (95, 99):
        value = _number(metrics, f"task.latency.p{p}_ms")
        if value is None or not timed:
            continue
        # Use integer ranks so exact observations never receive a spurious neighbour.
        lower, remainder = divmod((len(timed) - 1) * p, 100)
        upper = lower + int(remainder != 0)
        percentiles[str(p)] = {
            "value": value,
            "lower": lower,
            "upper": upper,
            "upper_percent": remainder,
        }

    targets = {}
    for i, task in enumerate(history.tasks):
        target = history.trace(i).rsu_id
        if target is not None:
            targets[task.task_id] = target
    peaks = []
    if _number(metrics, "infra.queue_length.max") is not None:
        by_rsu: dict[str, list[tuple[float, float]]] = {}
        for row in tables.infrastructure:
            length = row.queue_length
            if length is not None and math.isfinite(length) and length >= 0:
                by_rsu.setdefault(row.rsu_id, []).append((row.timestamp_s, length))
        for name, samples in sorted(by_rsu.items()):
            maximum = max(value for _, value in samples)
            times = sorted(time for time, value in samples if value == maximum)
            peaks.append({"rsu": name, "maximum": maximum, "times": times})

    return {
        "percentiles": percentiles,
        "timed": [{"ms": ms, "task": task_id} for ms, task_id in timed],
        "targets": targets,
        "peaks": peaks,
        "allocations": _allocations(history) if include_plans else [],
    }
