"""Explain a recorded P95/P99 task latency from the task records behind it.

The population is exactly the one the metric engine used for
``task.latency.p95_ms``/``task.latency.p99_ms``: every task row whose recorded
latency is present, finite and non-negative (see
:func:`traffictwin.metrics.task.task_metrics`). The value is recomputed with the
same :func:`~traffictwin.metrics.statistics.percentile_linear` only to check that
the records still match the recorded measurement; the recorded value is always
what is reported. Nothing here requests or invents a percentile that the engine
did not record.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Literal

from traffictwin.metrics.results import MetricStatus, MetricValue
from traffictwin.metrics.statistics import PERCENTILE_METHOD_VERSION, percentile_linear
from traffictwin.task_timeline import TaskOutcome
from traffictwin.ui.services.models import BundleAnalysis
from traffictwin.ui.services.task_drilldown import DrilldownTask, build_task_drilldown

PercentileLabel = Literal["P95", "P99"]
PERCENTILE_LABELS: tuple[PercentileLabel, ...] = ("P95", "P99")
# Label -> (recorded metric key, exact percent). The fraction passed to the engine
# helper is ``percent / 100``, identical to the engine's 0.95/0.99 literals.
PERCENTILE_SPECS: dict[PercentileLabel, tuple[str, int]] = {
    "P95": ("task.latency.p95_ms", 95),
    "P99": ("task.latency.p99_ms", 99),
}
TAIL_LIMIT = 50
NEIGHBOURS = 3
DISTRIBUTION_BINS = 12

_REASON_TEXT = {
    "REQUIRED_TABLE_UNAVAILABLE": "task records are missing or only partly available",
    "NO_VALID_ROWS": "the run has no task records",
    "NO_LATENCY_VALUES": "no task has a recorded latency",
    "INSUFFICIENT_SAMPLE_SIZE": "too few tasks have a recorded latency",
}


@dataclass(frozen=True)
class RecordedPercentile:
    """One recorded measurement as stored by the metric engine, never recomputed."""

    label: PercentileLabel
    metric_key: str
    value: float | None
    sample_size: int | None
    status: str | None
    unavailable: str | None = None


@dataclass(frozen=True)
class RankedTask:
    """A timed task at a 1-based ``position`` in ascending latency order."""

    position: int
    task: DrilldownTask
    latency_ms: float
    ties: int  # Number of timed tasks with exactly this latency, including this one.


@dataclass(frozen=True)
class Exclusions:
    """Task rows outside the timed population, and why."""

    incomplete: int  # Not completed and no usable latency.
    untimed: int  # Completed but latency not recorded.
    invalid: int  # Latency recorded but not finite or negative.
    incomplete_timed: int  # Not completed yet timed: the engine includes these.

    @property
    def excluded(self) -> int:
        return self.incomplete + self.untimed + self.invalid


@dataclass(frozen=True)
class DistributionBin:
    low_ms: float
    high_ms: float
    count: int


@dataclass(frozen=True)
class LatencyInvestigation:
    """How one recorded percentile arises from the timed tasks of one run."""

    run_id: str | None
    fingerprint: str | None
    recorded: RecordedPercentile
    total_tasks: int
    timed: int
    exclusions: Exclusions | None
    unavailable: str | None = None
    caveats: tuple[str, ...] = ()
    position: Fraction | None = None  # Exact 1-based position 1 + (n - 1) * p.
    lower: RankedTask | None = None
    upper: RankedTask | None = None  # Same as ``lower`` when the position is whole.
    lower_weight: Fraction | None = None
    upper_weight: Fraction | None = None
    recomputed: float | None = None
    matches_recorded: bool = False
    neighbourhood: tuple[RankedTask, ...] = ()
    tail: tuple[RankedTask, ...] = ()  # At or above the recorded value, highest first.
    tail_total: int = 0
    distribution: tuple[DistributionBin, ...] = ()
    minimum_ms: float | None = None
    maximum_ms: float | None = None

    @property
    def contributors(self) -> tuple[RankedTask, ...]:
        if self.lower is None or self.upper is None:
            return ()
        if self.lower.position == self.upper.position:
            return (self.lower,)
        return (self.lower, self.upper)


def _usable(latency: float | None) -> bool:
    return latency is not None and math.isfinite(latency) and latency >= 0


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _as_count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def recorded_percentile(analysis: BundleAnalysis, label: PercentileLabel) -> RecordedPercentile:
    """Read one recorded value and its sample size without touching task rows."""

    key, percent = PERCENTILE_SPECS[label]

    def missing(reason: str, status: str | None = None) -> RecordedPercentile:
        return RecordedPercentile(label, key, None, None, status, unavailable=reason)

    if not analysis.analysis_ready:
        return missing("This run was not accepted.")
    metrics = analysis.metrics
    if metrics is None:
        return missing("This run has no recorded measurements.")
    fingerprint = analysis.validation.fingerprint
    if metrics.input_fingerprint is None or metrics.input_fingerprint != fingerprint:
        return missing("The recorded measurements belong to a different source. Reload the run.")
    metric: MetricValue | None = metrics.by_key().get(key)
    if metric is None:
        return missing(f"{label} task latency was not recorded for this run.")
    sample = _as_count(metric.metadata.get("sample_count"))
    if metric.status is MetricStatus.UNAVAILABLE or metric.value is None:
        reasons = [_REASON_TEXT.get(code.value, code.value) for code in metric.reason_codes]
        detail = "; ".join(reasons) or "no reason was recorded"
        return RecordedPercentile(
            label,
            key,
            None,
            sample,
            metric.status.value,
            unavailable=f"{label} task latency is unavailable: {detail}.",
        )
    value = _as_float(metric.value)
    fraction = _as_float(metric.metadata.get("percentile_fraction"))
    method = metric.metadata.get("percentile_method_version")
    if value is None or sample is None:
        return missing(f"The recorded {label} value or its sample size is unreadable.")
    if fraction != percent / 100 or method != PERCENTILE_METHOD_VERSION:
        return missing(f"The recorded {label} used a different percentile definition.")
    return RecordedPercentile(label, key, value, sample, metric.status.value)


def _exclusions(tasks: Sequence[DrilldownTask]) -> Exclusions:
    counts: Counter[str] = Counter()
    for task in tasks:
        complete = task.outcome is not TaskOutcome.INCOMPLETE
        if _usable(task.latency_ms):
            if not complete:
                counts["incomplete_timed"] += 1
        elif task.latency_ms is not None:
            counts["invalid"] += 1
        elif complete:
            counts["untimed"] += 1
        else:
            counts["incomplete"] += 1
    return Exclusions(
        counts["incomplete"], counts["untimed"], counts["invalid"], counts["incomplete_timed"]
    )


def rank_tasks(tasks: Sequence[DrilldownTask]) -> tuple[RankedTask, ...]:
    """Timed tasks in ascending latency; ties ordered by arrival, task ID, source row."""

    timed = sorted(
        (t for t in tasks if _usable(t.latency_ms)),
        key=lambda t: (t.latency_ms, t.arrival_s, t.task_id, t.source_row),
    )
    ties = Counter(t.latency_ms for t in timed)
    return tuple(
        RankedTask(i + 1, t, float(t.latency_ms or 0.0), ties[t.latency_ms])
        for i, t in enumerate(timed)
    )


def distribution(
    values: Sequence[float], bins: int = DISTRIBUTION_BINS
) -> tuple[DistributionBin, ...]:
    """Equal-width counts; the last bin is closed so the maximum is counted once."""

    if not values:
        return ()
    low, high = min(values), max(values)
    if low == high:
        return (DistributionBin(low, high, len(values)),)
    width = (high - low) / bins
    counts = [0] * bins
    for value in values:
        counts[min(int((value - low) / width), bins - 1)] += 1
    edges = [low + width * i for i in range(bins)] + [high]
    return tuple(DistributionBin(edges[i], edges[i + 1], counts[i]) for i in range(bins))


def investigate(
    tasks: Sequence[DrilldownTask],
    recorded: RecordedPercentile,
    *,
    run_id: str | None = None,
    fingerprint: str | None = None,
    trustworthy: bool = True,
) -> LatencyInvestigation:
    """Locate the tasks that produce ``recorded`` within the engine's population."""

    exclusions = _exclusions(tasks)
    ranked = rank_tasks(tasks)
    n = len(ranked)
    caveats: list[str] = []
    if not trustworthy:
        caveats.append("Task records are incomplete, so no percentile was recorded.")
    if exclusions.incomplete_timed:
        caveats.append(
            f"{exclusions.incomplete_timed:,} unfinished tasks carry a recorded latency and are "
            "counted in the measurement, as the metric engine does."
        )
    base = LatencyInvestigation(
        run_id=run_id,
        fingerprint=fingerprint,
        recorded=recorded,
        total_tasks=len(tasks),
        timed=n,
        exclusions=exclusions,
        caveats=tuple(caveats),
        distribution=distribution([r.latency_ms for r in ranked]),
        minimum_ms=ranked[0].latency_ms if ranked else None,
        maximum_ms=ranked[-1].latency_ms if ranked else None,
    )
    if recorded.unavailable or recorded.value is None:
        return replace(base, unavailable=recorded.unavailable or "No value was recorded.")
    if recorded.sample_size != n:
        return replace(
            base,
            unavailable=(
                f"The recorded {recorded.label} used {recorded.sample_size:,} timed tasks but "
                f"the loaded records contain {n:,}. Reload the run."
            ),
        )
    _, percent = PERCENTILE_SPECS[recorded.label]
    rank = Fraction(n - 1) * Fraction(percent, 100)  # Zero-based, exact.
    low_i, high_i = math.floor(rank), math.ceil(rank)
    upper_weight = rank - low_i
    recomputed = percentile_linear([r.latency_ms for r in ranked], percent / 100)
    matches = recomputed == recorded.value
    if not matches:
        return replace(
            base,
            recomputed=recomputed,
            unavailable=(
                f"The loaded task records give a different {recorded.label} from the recorded "
                "value. Reload the run."
            ),
        )
    value = recorded.value
    tail_all = [r for r in reversed(ranked) if r.latency_ms >= value]
    start = max(0, low_i - NEIGHBOURS)
    stop = min(n, high_i + NEIGHBOURS + 1)
    return replace(
        base,
        position=rank + 1,
        lower=ranked[low_i],
        upper=ranked[high_i],
        lower_weight=1 - upper_weight,
        upper_weight=upper_weight,
        recomputed=recomputed,
        matches_recorded=True,
        neighbourhood=ranked[start:stop],
        tail=tuple(tail_all[:TAIL_LIMIT]),
        tail_total=len(tail_all),
    )


def build_latency_investigation(
    analysis: BundleAnalysis, label: PercentileLabel
) -> LatencyInvestigation:
    """Index one accepted run's tasks and explain its recorded percentile."""

    if label not in PERCENTILE_SPECS:
        raise ValueError(f"Unsupported percentile: {label!r}")
    recorded = recorded_percentile(analysis, label)
    drilldown = build_task_drilldown(analysis)
    if drilldown.unavailable:
        return LatencyInvestigation(
            run_id=drilldown.run_id,
            fingerprint=drilldown.fingerprint,
            recorded=recorded,
            total_tasks=0,
            timed=0,
            exclusions=None,
            unavailable=drilldown.unavailable,
        )
    return investigate(
        drilldown.tasks,
        recorded,
        run_id=drilldown.run_id,
        fingerprint=drilldown.fingerprint,
        trustworthy=drilldown.trustworthy,
    )


def format_weight(weight: Fraction) -> str:
    """Exact decimal for weights with denominator 100 (always so for P95/P99)."""

    if weight.denominator in (1, 2, 4, 5, 10, 20, 25, 50, 100):
        text = f"{float(weight):.2f}".rstrip("0").rstrip(".")
        return text or "0"
    return f"{weight.numerator}/{weight.denominator}"


def format_position(position: Fraction) -> str:
    return format_weight(position)


def ranked_rows(
    rows: Sequence[RankedTask], investigation: LatencyInvestigation
) -> list[dict[str, object]]:
    """Readable rows; task ID and source row stay separate columns."""

    weights: dict[int, Fraction] = {}
    if investigation.lower and investigation.lower_weight is not None:
        weights[investigation.lower.position] = investigation.lower_weight
    if investigation.upper and investigation.upper_weight is not None:
        weights[investigation.upper.position] = (
            weights.get(investigation.upper.position, Fraction(0)) + investigation.upper_weight
        )
        if weights[investigation.upper.position] == 0:
            del weights[investigation.upper.position]
    return [
        {
            "Position": r.position,
            "Latency (ms)": r.latency_ms,
            "Weight": format_weight(weights[r.position]) if r.position in weights else None,
            "Same latency": r.ties if r.ties > 1 else None,
            "Task": r.task.task_id,
            "Vehicle": r.task.vehicle_id,
            "Outcome": r.task.outcome.value,
            "Arrival (s)": r.task.arrival_s,
            "Source row": r.task.source_row,
        }
        for r in rows
    ]
