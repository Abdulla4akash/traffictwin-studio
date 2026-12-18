"""Trace-level paired statistics and Holm adjustment for matched-workload studies.

Assumptions, stated once so callers do not have to infer them:

* Each outer row of ``differences`` is one independent mobility trace. The
  trace is the statistical unit; workloads inside a trace are matched
  repeated measurements and are never treated as independent replicates.
* Each inner entry is one matched workload's policy-minus-baseline difference.
  Rows may hold different numbers of workloads. ``None`` marks an unavailable
  cell. Any unavailable cell makes the whole summary ``missing_data``; cells
  are never dropped or imputed.
* Each trace is summarised by the plain mean of its workloads, and traces are
  then weighted equally, whatever their workload counts.
* The interval (paired percentile bootstrap) and the two-sided sign-flip test
  run across trace means only, reusing :mod:`traffictwin.env.bench`. Fewer than
  ``MINIMUM_TRACES`` traces report the mean without any uncertainty.
* Between- and within-trace variances are descriptive and feed no test.
* The optional equivalence test is the paired t TOST used by
  :mod:`traffictwin.env.analysis`: alpha 0.05, the 90% t interval of the trace
  means must lie strictly inside ``(-margin, margin)``. It assumes roughly
  normal trace means and is independent of ``confidence``.
* Results are unadjusted for multiplicity. Use :func:`holm` across a family.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import variance
from typing import Any

from traffictwin.env.analysis import ALPHA, MINIMUM_PAIRS, _t_critical
from traffictwin.env.bench import bootstrap_interval, sign_flip_p_value

MINIMUM_TRACES = MINIMUM_PAIRS
UNIT = "mobility trace"
INTERVAL_METHOD = (
    "Paired percentile bootstrap of the equal-weight mean of trace means; "
    "each trace mean averages that trace's matched workload differences."
)
TEST_METHOD = "Two-sided paired sign-flip test on trace means, exact up to sixteen traces."
VARIANCE_METHOD = (
    "Descriptive. Between: sample variance of trace means. "
    "Within: pooled sample variance of workload differences around their trace mean."
)
EQUIVALENCE_METHOD = (
    "Paired t TOST on trace means, alpha 0.05, 90% interval strictly within "
    "symmetric bounds. Assumes normal trace means."
)
HOLM_METHOD = (
    "Holm step-down, monotone, capped at 1. Missing p-values count towards the "
    "family size and are returned as None."
)


def _is_real(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _checked_float(value: object, name: str) -> float:
    if not _is_real(value) or not math.isfinite(value):  # type: ignore[arg-type]
        raise ValueError(f"{name} must be a finite number, not {value!r}")
    return float(value)  # type: ignore[arg-type]


def _finite(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{name} is not finite; the differences are too large")
    return value


def _mean(values: Sequence[float], name: str) -> float:
    try:
        return _finite(math.fsum(values) / len(values), name)
    except OverflowError as error:
        raise ValueError(f"{name} is not finite; the differences are too large") from error


def _validate_options(repetitions: int, seed: int, confidence: float, margin: float | None) -> None:
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError("repetitions must be a positive integer")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not _is_real(confidence) or not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be a number strictly between 0 and 1")
    if margin is not None and (not _is_real(margin) or not math.isfinite(margin) or margin <= 0):
        raise ValueError("margin must be None or a finite positive number")


def _rows(differences: Sequence[Sequence[float | None]]) -> list[list[float | None]]:
    if isinstance(differences, str | bytes | bytearray) or not isinstance(differences, Sequence):
        raise ValueError("differences must be a sequence of trace rows")
    rows: list[list[float | None]] = []
    for trace, row in enumerate(differences):
        if isinstance(row, str | bytes | bytearray) or not isinstance(row, Sequence):
            raise ValueError(f"trace {trace} must be a sequence of workload differences")
        if not row:
            raise ValueError(f"trace {trace} has no workloads")
        rows.append(
            [
                None if cell is None else _checked_float(cell, f"trace {trace} workload {index}")
                for index, cell in enumerate(row)
            ]
        )
    return rows


def _equivalence(
    trace_means: list[float], margin: float | None, status: str
) -> dict[str, Any] | None:
    if margin is None:
        return None
    record: dict[str, Any] = {
        "method": EQUIVALENCE_METHOD,
        "margin": float(margin),
        "alpha": ALPHA,
        "interval": None,
        "demonstrated": None,
    }
    if status != "available":
        return {**record, "status": status}
    n = len(trace_means)
    # Different workload counts can round mathematically identical means a
    # representable step apart. This is not evidence of variation for a t test.
    if max(trace_means) - min(trace_means) <= 4 * max(map(math.ulp, trace_means)):
        return {**record, "status": "zero_variance"}
    sd = math.sqrt(_finite(variance(trace_means), "trace mean variance"))
    if not sd:
        return {**record, "status": "zero_variance"}
    mean = math.fsum(trace_means) / n
    radius = _t_critical(n - 1) * sd / math.sqrt(n)
    lower, upper = _finite(mean - radius, "TOST bound"), _finite(mean + radius, "TOST bound")
    return {
        **record,
        "status": "available",
        "interval": [lower, upper],
        "demonstrated": lower > -margin and upper < margin,
    }


def summarize_pairs(
    differences: Sequence[Sequence[float | None]],
    *,
    repetitions: int = 10000,
    seed: int = 20261217,
    confidence: float = 0.95,
    margin: float | None = None,
) -> dict[str, Any]:
    """Summarise policy-minus-baseline differences with the trace as the unit.

    ``status`` is one of ``unavailable`` (no traces), ``missing_data`` (some
    cell is ``None``), ``too_few_traces`` (mean only) or ``available``.
    Malformed input (non-numbers, booleans, non-finite values, empty traces,
    bad options) raises ``ValueError``.
    """

    _validate_options(repetitions, seed, confidence, margin)
    rows = _rows(differences)
    missing = [
        [trace, index]
        for trace, row in enumerate(rows)
        for index, cell in enumerate(row)
        if cell is None
    ]
    trace_means: list[float | None] = []
    for trace, row in enumerate(rows):
        cells = [cell for cell in row if cell is not None]
        trace_means.append(_mean(cells, f"trace {trace} mean") if len(cells) == len(row) else None)
    n = len(rows)
    if not n:
        status = "unavailable"
    elif missing:
        status = "missing_data"
    elif n < MINIMUM_TRACES:
        status = "too_few_traces"
    else:
        status = "available"
    record: dict[str, Any] = {
        "status": status,
        "unit": UNIT,
        "n_traces": n,
        "workloads_per_trace": [len(row) for row in rows],
        "missing_cells": missing,
        "minimum_traces": MINIMUM_TRACES,
        "confidence": float(confidence),
        "repetitions": repetitions,
        "seed": seed,
        "interval_method": INTERVAL_METHOD,
        "test_method": TEST_METHOD,
        "variance_method": VARIANCE_METHOD,
        "trace_means": trace_means,
        "mean": None,
        "interval": None,
        "p_value": None,
        "between_trace_variance": None,
        "within_trace_variance": None,
        "equivalence": None,
    }
    if status in ("unavailable", "missing_data"):
        record["equivalence"] = _equivalence([], margin, status)
        return record
    means = [value for value in trace_means if value is not None]
    complete = [[cell for cell in row if cell is not None] for row in rows]
    try:
        _fill(record, complete, means, margin=margin, status=status)
    except OverflowError as error:
        raise ValueError("a statistic is not finite; the differences are too large") from error
    return record


def _fill(
    record: dict[str, Any],
    rows: list[list[float]],
    means: list[float],
    *,
    margin: float | None,
    status: str,
) -> None:
    record["mean"] = _mean(means, "mean of trace means")
    if len(means) >= 2:
        record["between_trace_variance"] = _finite(variance(means), "between-trace variance")
    within_df = sum(len(row) - 1 for row in rows)
    if within_df:
        squares = math.fsum(
            (cell - mean) ** 2 for row, mean in zip(rows, means, strict=True) for cell in row
        )
        record["within_trace_variance"] = _finite(squares / within_df, "within-trace variance")
    record["equivalence"] = _equivalence(means, margin, status)
    if status == "too_few_traces":
        return
    repetitions, seed = record["repetitions"], record["seed"]
    lower, upper = bootstrap_interval(
        means, confidence=record["confidence"], repetitions=repetitions, seed=seed
    )
    record["interval"] = [_finite(lower, "interval"), _finite(upper, "interval")]
    # The shared sign-flip helper has an absolute tie tolerance. Put the
    # largest magnitude at one so changing the unit cannot swamp a tiny effect.
    scale = max(map(abs, means)) or 1.0
    record["p_value"] = sign_flip_p_value(
        [value / scale for value in means], repetitions=repetitions, seed=seed
    )


def holm(p_values: Sequence[float | None]) -> list[float | None]:
    """Holm-adjusted p-values in the original order.

    ``None`` is a reserved hypothesis whose test is unavailable: it still counts
    towards the family size ``m`` (as if its p-value were 1), so the other
    adjustments stay conservative, and its own adjusted value stays ``None``.
    Ties keep input order and receive equal adjusted values.
    """

    if isinstance(p_values, str | bytes | bytearray) or not isinstance(p_values, Sequence):
        raise ValueError("p_values must be a sequence")
    values: list[float | None] = []
    for index, value in enumerate(p_values):
        if value is None:
            values.append(None)
            continue
        number = _checked_float(value, f"p_values[{index}]")
        if not 0.0 <= number <= 1.0:
            raise ValueError(f"p_values[{index}] must lie between 0 and 1")
        values.append(number)
    m = len(values)
    present = sorted((value, index) for index, value in enumerate(values) if value is not None)
    adjusted: list[float | None] = [None] * m
    running = 0.0
    for rank, (value, index) in enumerate(present):
        running = max(running, min(1.0, (m - rank) * value))
        adjusted[index] = running
    return adjusted
