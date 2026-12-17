"""Automatic per-RSU budget suggestions for the custom queue allocation.

Without local execution every task goes to its own RSU, and each RSU runs a
separate FIFO queue. The on-time count of one RSU therefore depends only on
the blocks given to that RSU. Three uniform replays (0, 1 and 2 extra blocks
everywhere) in each of the five cases give the exact response of every unit,
and the five per-case totals of any 0/1/2 allocation are sums of that table.
Same workload, same warmup, same exact FIFO model; nothing else is replayed
per candidate. Small searches are exhaustive; large ones are bounded and
labelled incomplete. No workspace or network I/O.
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from traffictwin.synthetic.queue_allocation import (
    MAX_BLOCKS,
    allocation_cost,
    run_allocation,
    targets_of,
    validate_allocation,
)
from traffictwin.synthetic.queue_lab import CASES, Comparison, Offer, QueueSettings

EXHAUSTIVE_LIMIT = 20_000
BEAM_WIDTH = 4_000
SHORTLIST = 5
OPTIMIZER = "traffictwin.synthetic.queue_optimizer.v1"
SCOPE = (
    "Searches 0, 1 or 2 extra blocks per RSU under the shared budget on the same "
    "workload, warmup and FIFO queue model, checking all five cases. Local execution "
    "is not part of this search. Costs use illustrative credits."
)

Vector = tuple[int, ...]
Response = tuple[Vector, ...]
"""On-time counts indexed by ``[blocks][case]`` for one RSU's scored tasks."""


@dataclass(frozen=True)
class Suggestion:
    id: str
    rank: int
    allocation: tuple[tuple[str, int], ...]
    blocks: int
    cost: int
    successes: tuple[int, ...]
    worst: int
    nominal: int
    reaches_target: bool
    tied_with_best: bool

    def as_mapping(self) -> dict[str, int]:
        return dict(self.allocation)


@dataclass(frozen=True)
class Recommendation:
    search_id: str
    source_fingerprint: str
    targets: tuple[str, ...]
    budget: int
    block_cost: int
    target_percent: int
    offers: int
    status: Literal["meets_target", "below_target"]
    complete: bool
    affordable: int
    evaluated: int
    ties: int
    verified: bool
    suggestions: tuple[Suggestion, ...]
    scope: str = SCOPE

    @property
    def best(self) -> Suggestion:
        return self.suggestions[0]


def unit_responses(
    workload: tuple[Offer, ...], start: int, cfg: QueueSettings
) -> dict[str, Response]:
    """Exact on-time counts per RSU, block level and case from 15 uniform replays."""
    targets = targets_of(workload)
    validate_allocation({}, targets)
    if not 0 <= start < len(workload):
        raise ValueError("Choose at least one offer to score.")
    table: dict[str, list[list[int]]] = {t: [[0] * len(CASES) for _ in range(3)] for t in targets}
    for blocks in range(MAX_BLOCKS + 1):
        uniform = dict.fromkeys(targets, blocks)
        for case in CASES:
            schedule = run_allocation(workload, start, cfg, uniform, case)
            for i in range(start, len(workload)):
                if schedule[i].on_time:
                    table[workload[i].target][blocks][case] += 1
    return {t: tuple(tuple(row) for row in table[t]) for t in targets}


def _affordable_count(units: int, max_blocks: int) -> int:
    """Number of 0/1/2 vectors of this length whose block sum is within budget."""
    ways = [1] + [0] * (2 * units)
    for _ in range(units):
        ways = [sum(ways[j - k] for k in range(3) if j - k >= 0) for j in range(len(ways))]
    return sum(ways[: max_blocks + 1])


def _totals(responses: Sequence[Response], vector: Sequence[int], cases: int) -> tuple[int, ...]:
    return tuple(sum(r[b][c] for r, b in zip(responses, vector, strict=True)) for c in range(cases))


def _exhaustive(units: int, max_blocks: int) -> list[tuple[int, ...]]:
    return [v for v in itertools.product(range(3), repeat=units) if sum(v) <= max_blocks]


def _bounded(
    responses: Sequence[Response], max_blocks: int, cases: int, width: int
) -> list[tuple[int, ...]]:
    """Beam over units. Keeps the strongest prefixes for every spend level."""
    tail = [(0,) * cases] * (len(responses) + 1)
    for u in range(len(responses) - 1, -1, -1):
        tail[u] = tuple(tail[u + 1][c] + responses[u][0][c] for c in range(cases))
    states: dict[tuple[int, ...], tuple[int, ...]] = {(): (0,) * cases}
    per_level = max(1, width // (max_blocks + 1))
    for u, response in enumerate(responses):
        grown: dict[int, list[tuple[tuple[int, int, tuple[int, ...]], Vector, Vector]]] = {}
        for prefix, partial in states.items():
            spent = sum(prefix)
            for b in range(min(MAX_BLOCKS, max_blocks - spent) + 1):
                vector = (*prefix, b)
                sums = tuple(partial[c] + response[b][c] for c in range(cases))
                # Rank prefixes by their zero-completion: a real affordable allocation.
                done = [sums[c] + tail[u + 1][c] for c in range(cases)]
                key = (min(done), done[0], tuple(-x for x in vector))
                grown.setdefault(spent + b, []).append((key, vector, sums))
        states = {
            vector: sums
            for level in sorted(grown)
            for _, vector, sums in heapq.nlargest(per_level, grown[level], key=lambda i: i[0])
        }
    return list(states)


def _ident(vector: Sequence[int]) -> str:
    """Stable ID: blocks per RSU in sorted target order, for example ``alloc-210``."""
    return "alloc-" + "".join(str(b) for b in vector)


def search_identity(
    workload: tuple[Offer, ...],
    start: int,
    cfg: QueueSettings,
    *,
    budget: int,
    fingerprint: str,
) -> str:
    """Deterministic ID of the search inputs. A different ID means stale suggestions."""
    return hashlib.sha256(
        json.dumps(
            {
                "optimizer": OPTIMIZER,
                "fingerprint": fingerprint,
                "settings": cfg.model_dump(),
                "budget": budget,
                "start": start,
                "tasks": [o.task for o in workload],
                "targets": targets_of(workload),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()[:16]


def recommend(
    workload: tuple[Offer, ...],
    start: int,
    cfg: QueueSettings,
    *,
    budget: int | None = None,
    fingerprint: str = "",
    limit: int = SHORTLIST,
    exhaustive_limit: int = EXHAUSTIVE_LIMIT,
    beam_width: int = BEAM_WIDTH,
) -> Recommendation:
    """Rank affordable 0/1/2 per-RSU allocations across all five cases.

    When some allocation reaches the on-time target in every case, the
    cheapest such allocations come first (worst case, nominal, ID break ties).
    Otherwise the strongest affordable alternatives are ranked by worst case,
    then nominal, then cost, then ID.
    """
    targets = targets_of(workload)
    spend = cfg.budget if budget is None else budget
    if type(spend) is not int or spend < 0:
        raise ValueError("Budget must be a whole number of credits.")
    if type(limit) is not int or limit < 1:
        raise ValueError("Shortlist needs at least one row.")
    if type(exhaustive_limit) is not int or exhaustive_limit < 1 or type(beam_width) is not int:
        raise ValueError("Search limit must be positive.")
    table = unit_responses(workload, start, cfg)
    responses = [table[t] for t in targets]
    cases = len(CASES)
    scored = len(workload) - start
    max_blocks = min(spend // cfg.block_cost, MAX_BLOCKS * len(targets))
    affordable = _affordable_count(len(targets), max_blocks)
    complete = affordable <= exhaustive_limit
    vectors = (
        _exhaustive(len(targets), max_blocks)
        if complete
        else _bounded(responses, max_blocks, cases, beam_width)
    )
    seeds = [tuple([b] * len(targets)) for b in range(3) if b * len(targets) <= max_blocks]
    vectors = sorted(set(vectors) | set(seeds))
    complete = complete or len(vectors) == affordable

    def meets(sums: tuple[int, ...]) -> bool:
        return min(sums) * 100 >= cfg.target_percent * scored

    rows = []
    for vector in vectors:
        sums = _totals(responses, vector, cases)
        rows.append((vector, sums, sum(vector), meets(sums)))
    hits = [row for row in rows if row[3]]
    status: Literal["meets_target", "below_target"]
    if hits:
        status = "meets_target"
        pool = hits

        def key(row: tuple[tuple[int, ...], tuple[int, ...], int, bool]) -> tuple[int, ...]:
            return (row[2], -min(row[1]), -row[1][0])
    else:
        status = "below_target"
        pool = rows

        def key(row: tuple[tuple[int, ...], tuple[int, ...], int, bool]) -> tuple[int, ...]:
            return (-min(row[1]), -row[1][0], row[2])

    pool = sorted(pool, key=lambda row: (key(row), _ident(row[0])))
    top = key(pool[0])
    ties = sum(key(row) == top for row in pool) - 1
    suggestions = tuple(
        Suggestion(
            _ident(vector),
            rank,
            tuple(zip(targets, vector, strict=True)),
            blocks,
            allocation_cost(dict(zip(targets, vector, strict=True)), cfg),
            sums,
            min(sums),
            sums[0],
            hit,
            key((vector, sums, blocks, hit)) == top,
        )
        for rank, (vector, sums, blocks, hit) in enumerate(pool[:limit], start=1)
    )
    best = suggestions[0]
    replayed = tuple(
        sum(
            e.on_time for e in run_allocation(workload, start, cfg, best.as_mapping(), case)[start:]
        )
        for case in CASES
    )
    search_id = search_identity(workload, start, cfg, budget=spend, fingerprint=fingerprint)
    return Recommendation(
        search_id,
        fingerprint,
        tuple(targets),
        spend,
        cfg.block_cost,
        cfg.target_percent,
        scored,
        status,
        complete,
        affordable,
        len(rows),
        ties,
        replayed == best.successes,
        suggestions,
    )


def recommend_for(report: Comparison, *, budget: int | None = None) -> Recommendation:
    """Suggestions for a planner report on its own workload, warmup and settings."""
    return recommend(
        report.workload,
        report.start,
        report.settings,
        budget=budget,
        fingerprint=report.fingerprint,
    )
