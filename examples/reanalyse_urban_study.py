"""Recompute the point estimates of a TrafficTwin urban study package by hand.

A teaching example for scientists who want to check a study ZIP with their own
eyes. It uses only the Python standard library and does not import TrafficTwin,
so it is an independent second implementation of the published estimator.

First check that the package is intact and unmodified::

    traffictwin study verify study.zip

Then recompute its point estimates::

    python examples/reanalyse_urban_study.py study.zip

What is recomputed, from ``protocol.json``, ``runs.csv`` and ``cells.csv``:

1. For each trace and seed, pair the policy run with the baseline run of the
   same trace, seed and condition (``age_ms``, ``variant``, ``outage``). The
   difference is ``on_time / offered`` (policy) minus the same for the baseline.
   The zone scope first sums the zone's cells over time bins and ingress.
2. Trace mean: the plain mean of its seed differences.
3. Block-stratum mean: the mean of the trace means of one block in one stratum
   (stratum is ``day_type/period``).
4. Stratum mean: the mean of its block-stratum means, one vote per block.
5. Weighted estimate: ``sum(weight[stratum] * stratum mean) / sum(weights)``.

If a paired run offered no tasks, the trace mean is missing and so is every
mean built from it. Nothing is dropped or imputed. The baseline is the first
policy in the protocol settings.

The script then compares every recomputed value and ``n_units`` (independent
blocks) against ``trace_means.csv`` and ``effects.csv`` and checks that both
tables hold exactly the expected rows. Intervals and p-values are not
recomputed. A pass shows that the published point estimates follow from the
published counts; it says nothing about whether the simulation is realistic.
Results remain simulated and exploratory.

Nothing is extracted to disk. Errors name aggregate labels only (policy,
condition, zone, stratum, block, trace index), never input rows.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import sys
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

MAX_ZIP_BYTES = 220_000_000
MAX_MEMBERS = 64
MAX_ROWS = 2_000_000
TOLERANCE = 1e-9  # Absolute tolerance on fractions and fraction differences.
NEEDED = ("protocol.json", "runs.csv", "cells.csv", "trace_means.csv", "effects.csv")
INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,18})")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")

# One run: (trace, seed, policy, age_ms, variant, outage).
Run = tuple[int, int, str, int, str, bool]
# One experimental condition: (age_ms, variant, outage).
Condition = tuple[int, str, bool]
# Offered and on-time task counts per run.
Counts = dict[Run, tuple[int, int]]


class MismatchError(ValueError):
    """The package is well formed but its tables disagree with the recomputation."""


# Reading the package ------------------------------------------------------------


def read_members(raw: bytes) -> dict[str, bytes]:
    """Read the five needed members into memory, refusing anything ambiguous."""
    if not isinstance(raw, bytes) or len(raw) > MAX_ZIP_BYTES:
        raise ValueError("Package must be bytes of at most 220 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) > MAX_MEMBERS or len(names) != len(set(names)):
                raise ValueError("Package has too many or repeated member names")
            if missing := sorted(set(NEEDED) - set(names)):
                raise ValueError(f"Package lacks {missing}")
            wanted = [info for info in infos if info.filename in NEEDED]
            if sum(info.file_size for info in wanted) > MAX_ZIP_BYTES:
                raise ValueError("Package tables exceed 220 MB")
            return {info.filename: archive.read(info) for info in wanted}
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        OSError,
        EOFError,
        RuntimeError,
        NotImplementedError,
    ):
        raise ValueError("Package is not a readable ZIP archive") from None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("protocol.json repeats a key")
        result[key] = value
    return result


def _reject_constant(_: str) -> float:
    raise ValueError("protocol.json holds a non-finite number")


def read_design(raw: bytes) -> tuple[list[tuple[str, str]], dict[str, float], str]:
    """Return ``(stratum, block)`` per trace in order, stratum weights and baseline."""
    try:
        protocol = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_constant
        )
        settings = protocol["design"]["settings"]
        contexts, weights, policies = (
            settings["contexts"],
            settings["weights"],
            settings["policies"],
        )
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("protocol.json must hold design settings as unique-key JSON") from None
    if not isinstance(contexts, list) or not 1 <= len(contexts) <= 10_000:
        raise ValueError("protocol.json must list 1 to 10000 trace contexts")
    traces: list[tuple[str, str]] = []
    for index, context in enumerate(contexts, 1):
        parts = [
            context.get(k) if isinstance(context, dict) else None
            for k in ("day_type", "period", "block_id")
        ]
        if not all(isinstance(part, str) and LABEL.fullmatch(part) for part in parts):
            raise ValueError(f"Context of trace {index} lacks day_type, period or block_id")
        traces.append((f"{parts[0]}/{parts[1]}", str(parts[2])))
    if not isinstance(weights, dict) or set(weights) != {stratum for stratum, _ in traces}:
        raise ValueError("Stratum weights must cover exactly the observed strata")
    for value in weights.values():
        if type(value) not in (int, float) or not 0 < value <= 1:
            raise ValueError("Stratum weights must be numbers in (0, 1]")
    if abs(math.fsum(weights.values()) - 1) > TOLERANCE:
        raise ValueError("Stratum weights must sum to 1")
    if not isinstance(policies, list) or not policies or not isinstance(policies[0], str):
        raise ValueError("protocol.json must list the policies, baseline first")
    return traces, {key: float(value) for key, value in weights.items()}, policies[0]


def read_table(raw: bytes, name: str, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """Parse a CSV with a unique header that includes ``columns``; return text cells."""
    try:
        lines = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        raise ValueError(f"{name} is not valid UTF-8 CSV") from None
    if not lines or len(lines[0]) != len(set(lines[0])):
        raise ValueError(f"{name} needs a header with unique column names")
    header = lines[0]
    if missing := sorted(set(columns) - set(header)):
        raise ValueError(f"{name} lacks columns {missing}")
    if len(lines) - 1 > MAX_ROWS:
        raise ValueError(f"{name} has more than {MAX_ROWS} rows")
    rows = []
    for number, line in enumerate(lines[1:], 1):
        if len(line) != len(header):
            raise ValueError(f"{name} row {number} has the wrong number of fields")
        rows.append(dict(zip(header, line, strict=True)))
    return rows


def integer(text: str, where: str, low: int, high: int) -> int:
    if not INTEGER.fullmatch(text) or not low <= int(text) <= high:
        raise ValueError(f"{where} must be an integer from {low} to {high}")
    return int(text)


def fraction(text: str, where: str) -> float | None:
    """A published mean: empty means missing, otherwise a finite number in [-1, 1]."""
    if text == "":
        return None
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and -1 <= value <= 1):
        raise ValueError(f"{where} must be empty or a number from -1 to 1")
    return value


def label(text: str, where: str, *, empty: bool = False) -> str:
    if not (LABEL.fullmatch(text) or (empty and text == "")):
        raise ValueError(f"{where} must be an identifier")
    return text


def run_key(row: dict[str, str], where: str, traces: int) -> Run:
    if row["outage"] not in ("true", "false"):
        raise ValueError(f"{where}.outage must be true or false")
    return (
        integer(row["trace"], f"{where}.trace", 1, traces),
        integer(row["seed"], f"{where}.seed", -(2**63), 2**63 - 1),
        label(row["policy"], f"{where}.policy"),
        integer(row["age_ms"], f"{where}.age_ms", 0, 10**9),
        label(row["variant"], f"{where}.variant"),
        row["outage"] == "true",
    )


def counts(row: dict[str, str], where: str) -> tuple[int, int]:
    offered = integer(row["offered"], f"{where}.offered", 0, 2**53)
    return offered, integer(row["on_time"], f"{where}.on_time", 0, offered)


RUN_COLUMNS = ("trace", "seed", "policy", "age_ms", "variant", "outage", "offered", "on_time")


def read_runs(raw: bytes, traces: int) -> Counts:
    runs: Counts = {}
    for number, row in enumerate(read_table(raw, "runs.csv", RUN_COLUMNS), 1):
        where = f"runs.csv row {number}"
        key = run_key(row, where, traces)
        if key in runs:
            raise ValueError(f"{where} repeats a run")
        runs[key] = counts(row, where)
    return runs


def read_zones(raw: bytes, runs: Counts, traces: int) -> dict[str, Counts]:
    """Sum each run's cells per zone, then check they add up to the run totals."""
    zones: dict[str, Counts] = defaultdict(dict)
    for number, row in enumerate(read_table(raw, "cells.csv", (*RUN_COLUMNS, "zone_id")), 1):
        where = f"cells.csv row {number}"
        key = run_key(row, where, traces)
        if key not in runs:
            raise ValueError(f"{where} has no matching run")
        offered, on_time = counts(row, where)
        old = zones[label(row["zone_id"], f"{where}.zone_id")].get(key, (0, 0))
        zones[row["zone_id"]][key] = (old[0] + offered, old[1] + on_time)
    for key, total in runs.items():
        if zones and any(key not in zone for zone in zones.values()):
            raise ValueError(f"Trace {key[0]} has a run without rows for every zone")
        summed = tuple(sum(zone[key][i] for zone in zones.values()) for i in (0, 1))
        if zones and summed != total:
            raise ValueError(f"Trace {key[0]} cells do not add up to their run totals")
    return dict(zones)


# Recomputing the estimates --------------------------------------------------------


def mean(values: list[float | None]) -> float | None:
    """Equal-weight mean that stays missing if any input is missing."""
    if any(value is None for value in values):
        return None
    return math.fsum(v for v in values if v is not None) / len(values)


def recompute(
    traces: list[tuple[str, str]],
    weights: dict[str, float],
    baseline: str,
    runs: Counts,
    zones: dict[str, Counts],
) -> tuple[dict[tuple[Any, ...], float | None], dict[tuple[Any, ...], tuple[float | None, int]]]:
    """Return expected trace means and expected ``(mean, n_units)`` effect rows."""
    seeds: dict[int, set[int]] = defaultdict(set)
    for trace, seed, *_ in runs:
        seeds[trace].add(seed)
    policies = sorted({key[2] for key in runs})
    conditions: list[Condition] = sorted({(k[3], k[4], k[5]) for k in runs})
    if baseline not in policies or len(policies) < 2 or len(seeds) != len(traces):
        raise ValueError("runs.csv needs the baseline, another policy and every trace")
    if len(runs) != len(policies) * len(conditions) * sum(map(len, seeds.values())):
        raise ValueError("runs.csv is not a complete trace, seed, policy and condition grid")
    every_block = sorted({block for _, block in traces})
    trace_rows: dict[tuple[Any, ...], float | None] = {}
    effect_rows: dict[tuple[Any, ...], tuple[float | None, int]] = {}
    scopes = [("overall", "", runs)] + [("zone", z, zones[z]) for z in sorted(zones)]
    for scope, zone, data in scopes:
        for policy in policies:
            if policy == baseline:
                continue
            for condition in conditions:
                # Steps 1 and 2: paired seed differences, averaged per trace.
                by_cell: dict[str, dict[str, list[float | None]]] = defaultdict(
                    lambda: defaultdict(list)
                )
                for trace, (stratum, block) in enumerate(traces, 1):
                    differences: list[float | None] = []
                    for seed in sorted(seeds[trace]):
                        offered, on_time = data[(trace, seed, policy, *condition)]
                        base_offered, base_on_time = data[(trace, seed, baseline, *condition)]
                        if offered == 0 or base_offered == 0:
                            differences.append(None)  # No denominator: missing, not zero.
                        else:
                            differences.append(on_time / offered - base_on_time / base_offered)
                    value = mean(differences)
                    trace_rows[(scope, zone, stratum, trace, block, policy, *condition)] = value
                    by_cell[stratum][block].append(value)
                # Steps 3 and 4: blocks within strata, one vote per block.
                strata = {}
                for stratum, blocks in by_cell.items():
                    strata[stratum] = mean([mean(values) for values in blocks.values()])
                    key = (scope, zone, stratum, policy, *condition)
                    effect_rows[key] = (strata[stratum], len(blocks))
                # Step 5: declared weights across strata.
                terms = [(weights[s], value) for s, value in strata.items()]
                weighted = None
                if all(value is not None for _, value in terms):
                    weighted = math.fsum(w * v for w, v in terms if v is not None) / math.fsum(
                        weights.values()
                    )
                effect_rows[(scope, zone, "", policy, *condition)] = (weighted, len(every_block))
    return trace_rows, effect_rows


# Comparing with the published tables ---------------------------------------------


def same(expected: float | None, published: float | None) -> bool:
    if expected is None or published is None:
        return expected is published
    return abs(expected - published) <= TOLERANCE


def condition(row: dict[str, str], where: str) -> tuple[str, int, str, bool]:
    if row["outage"] not in ("true", "false"):
        raise ValueError(f"{where}.outage must be true or false")
    return (
        label(row["policy"], f"{where}.policy"),
        integer(row["age_ms"], f"{where}.age_ms", 0, 10**9),
        label(row["variant"], f"{where}.variant"),
        row["outage"] == "true",
    )


def compare_keys(name: str, expected: set[Any], published: set[Any], problems: list[str]) -> None:
    for key in sorted(expected - published, key=repr):
        problems.append(f"{name}: expected row {key} is missing")
    for key in sorted(published - expected, key=repr):
        problems.append(f"{name}: unexpected row {key}")


def check_trace_means(
    raw: bytes, expected: dict[tuple[Any, ...], float | None], traces: int, problems: list[str]
) -> None:
    columns = ("scope", "zone_id", "stratum", "trace", "block_id", "policy", "age_ms",
               "variant", "outage", "mean")  # fmt: skip
    published: dict[tuple[Any, ...], float | None] = {}
    for number, row in enumerate(read_table(raw, "trace_means.csv", columns), 1):
        where = f"trace_means.csv row {number}"
        key = (
            row["scope"],
            row["zone_id"],
            row["stratum"],
            integer(row["trace"], f"{where}.trace", 1, traces),
            row["block_id"],
            *condition(row, where),
        )
        if key in published:
            raise ValueError(f"{where} repeats a row")
        published[key] = fraction(row["mean"], f"{where}.mean")
    compare_keys("trace_means.csv", set(expected), set(published), problems)
    for key in sorted(set(expected) & set(published), key=repr):
        if not same(expected[key], published[key]):
            problems.append(f"trace_means.csv: mean differs for {key}")


def check_effects(
    raw: bytes, expected: dict[tuple[Any, ...], tuple[float | None, int]], problems: list[str]
) -> None:
    columns = ("scope", "zone_id", "stratum", "policy", "age_ms", "variant", "outage", "mean",
               "n_units", "status")  # fmt: skip
    published: dict[tuple[Any, ...], tuple[float | None, int, str]] = {}
    for number, row in enumerate(read_table(raw, "effects.csv", columns), 1):
        where = f"effects.csv row {number}"
        key = (row["scope"], row["zone_id"], row["stratum"], *condition(row, where))
        if key in published:
            raise ValueError(f"{where} repeats a row")
        published[key] = (
            fraction(row["mean"], f"{where}.mean"),
            integer(row["n_units"], f"{where}.n_units", 0, 10**6),
            row["status"],
        )
    compare_keys("effects.csv", set(expected), set(published), problems)
    for key in sorted(set(expected) & set(published), key=repr):
        value, n_units = expected[key]
        shown, shown_units, status = published[key]
        if not same(value, shown):
            problems.append(f"effects.csv: mean differs for {key}")
        if n_units != shown_units:
            problems.append(f"effects.csv: n_units {shown_units} should be {n_units} for {key}")
        if (value is None) != (status == "zero_denominator"):
            problems.append(f"effects.csv: status {status} disagrees with the estimate for {key}")


def reanalyse(raw: bytes) -> dict[str, int]:
    """Recompute and check every point estimate in an urban study ZIP.

    Returns row counts ``{"effects", "trace_means", "unavailable"}`` where
    ``unavailable`` counts effect rows without an estimate (zero denominator).
    Raises ``ValueError`` for malformed input or any disagreement.
    """
    members = read_members(raw)
    traces, weights, baseline = read_design(members["protocol.json"])
    runs = read_runs(members["runs.csv"], len(traces))
    zones = read_zones(members["cells.csv"], runs, len(traces))
    trace_rows, effect_rows = recompute(traces, weights, baseline, runs, zones)
    problems: list[str] = []
    check_trace_means(members["trace_means.csv"], trace_rows, len(traces), problems)
    check_effects(members["effects.csv"], effect_rows, problems)
    if problems:
        shown = "\n  ".join(problems[:10])
        raise MismatchError(
            f"{len(problems)} disagreement(s) with the published tables:\n  {shown}"
        )
    return {
        "effects": len(effect_rows),
        "trace_means": len(trace_rows),
        "unavailable": sum(value is None for value, _ in effect_rows.values()),
    }


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python examples/reanalyse_urban_study.py study.zip", file=sys.stderr)
        print("Run 'traffictwin study verify study.zip' first.", file=sys.stderr)
        return 2
    try:
        path = Path(argv[0])
        if path.stat().st_size > MAX_ZIP_BYTES:
            raise ValueError("Package must be at most 220 MB")
        result = reanalyse(path.read_bytes())
    except MismatchError as error:
        print(f"MISMATCH: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"INVALID: {error}", file=sys.stderr)
        return 1
    print(
        f"PASS: {result['effects']} effect rows and {result['trace_means']} trace means "
        f"match the recomputed point estimates ({result['unavailable']} effect rows "
        "have no estimate because a paired run offered no tasks)."
    )
    print("Intervals and p-values were not recomputed. Results remain simulated and exploratory.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
