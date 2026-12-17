"""Automatic per-RSU budget suggestions checked against brute-force replays."""

from __future__ import annotations

import itertools

import pytest

from traffictwin.synthetic.queue_allocation import score_allocation, targets_of
from traffictwin.synthetic.queue_lab import CASES, Offer, QueueSettings
from traffictwin.synthetic.queue_optimizer import (
    recommend,
    recommend_for,
    search_identity,
    unit_responses,
)

BASE = QueueSettings(
    pace=1,
    server_mcycles_s=1,
    vehicle_mcycles_s=2,
    uplink_mbps=1,
    return_ms=1,
    waiting_spaces=1,
    block_cost=5,
    budget=15,
    target_percent=50,
)


def offer(name: str, target: str, at: float, deadline: float = 19, cycles: int = 10000) -> Offer:
    return Offer(name, "v1", target, at, deadline, cycles, 1000)


def workload() -> tuple[Offer, ...]:
    return (
        offer("r0", "a", 0),
        offer("r1", "b", 0),
        offer("r2", "c", 0, cycles=4000),
        offer("r3", "a", 0.001),
        offer("r4", "b", 0.002, deadline=25),
        offer("r5", "c", 0.002),
        offer("r6", "a", 0.003, deadline=30),
        offer("r7", "b", 0.004),
    )


def brute(
    jobs: tuple[Offer, ...], start: int, cfg: QueueSettings, budget: int
) -> list[tuple[dict[str, int], tuple[int, ...], int, bool]]:
    targets = targets_of(jobs)
    rows = []
    for vector in itertools.product(range(3), repeat=len(targets)):
        allocation = dict(zip(targets, vector, strict=True))
        score = score_allocation(jobs, start, cfg, allocation, budget=budget)
        if score.on_budget:
            rows.append((allocation, score.successes, score.cost, score.reaches_target))
    return rows


def expected_order(
    rows: list[tuple[dict[str, int], tuple[int, ...], int, bool]],
) -> list[tuple[str, tuple[int, ...]]]:
    hits = [r for r in rows if r[3]]

    def ident(r: tuple[dict[str, int], tuple[int, ...], int, bool]) -> str:
        return "alloc-" + "".join(str(r[0][k]) for k in sorted(r[0]))

    if hits:
        ranked = sorted(hits, key=lambda r: (r[2], -min(r[1]), -r[1][0], ident(r)))
    else:
        ranked = sorted(rows, key=lambda r: (-min(r[1]), -r[1][0], r[2], ident(r)))
    return [(ident(r), r[1]) for r in ranked]


@pytest.mark.parametrize("start", [0, 3])
def test_unit_table_sums_match_every_direct_replay(start: int) -> None:
    jobs = workload()
    table = unit_responses(jobs, start, BASE)
    targets = targets_of(jobs)
    for vector in itertools.product(range(3), repeat=len(targets)):
        allocation = dict(zip(targets, vector, strict=True))
        direct = score_allocation(jobs, start, BASE, allocation).successes
        summed = tuple(sum(table[t][allocation[t]][c] for t in targets) for c in CASES)
        assert summed == direct


@pytest.mark.parametrize(
    ("start", "budget", "target"),
    [(0, 15, 50), (0, 30, 100), (3, 10, 60), (0, 40, 75), (3, 0, 10), (0, 5, 100)],
)
def test_ranking_matches_brute_force(start: int, budget: int, target: int) -> None:
    jobs = workload()
    cfg = BASE.model_copy(update={"target_percent": target})
    rows = brute(jobs, start, cfg, budget)
    order = expected_order(rows)
    found = recommend(jobs, start, cfg, budget=budget, limit=len(rows))
    assert found.complete and found.evaluated == found.affordable == len(rows)
    assert [(s.id, s.successes) for s in found.suggestions] == order
    assert found.status == ("meets_target" if any(r[3] for r in rows) else "below_target")
    assert found.verified and found.offers == len(jobs) - start
    assert [s.rank for s in found.suggestions] == list(range(1, len(order) + 1))
    for s in found.suggestions:
        assert s.cost == s.blocks * cfg.block_cost <= budget
        assert s.worst == min(s.successes) and s.nominal == s.successes[0]


def test_no_budget_reports_only_the_reference() -> None:
    jobs = workload()
    cfg = BASE.model_copy(update={"target_percent": 100})
    found = recommend(jobs, 0, cfg, budget=4)
    assert found.affordable == found.evaluated == 1 and found.complete
    assert found.status == "below_target"
    assert [s.id for s in found.suggestions] == ["alloc-000"]
    assert found.best.cost == 0 and found.ties == 0


def test_ties_are_counted_and_broken_by_id() -> None:
    # Two identical unconstrained RSUs: any single block placement ties.
    jobs = (offer("x0", "p", 0, deadline=1000), offer("x1", "q", 0, deadline=1000))
    cfg = BASE.model_copy(update={"target_percent": 100})
    found = recommend(jobs, 0, cfg, budget=20)
    assert found.status == "meets_target"
    assert found.best.id == "alloc-00" and found.best.cost == 0 and found.ties == 0
    tight = (offer("y0", "p", 0, deadline=14), offer("y1", "q", 0, deadline=14))
    found = recommend(tight, 0, cfg.model_copy(update={"target_percent": 50}), budget=5)
    assert [s.id for s in found.suggestions] == ["alloc-01", "alloc-10", "alloc-00"]
    assert found.ties == 1
    assert [s.tied_with_best for s in found.suggestions] == [True, True, False]


def test_warmup_is_respected() -> None:
    jobs = workload()
    early = recommend(jobs, 0, BASE, budget=15, limit=50)
    later = recommend(jobs, 3, BASE, budget=15, limit=50)
    assert early.offers == 8 and later.offers == 5
    assert early.search_id != later.search_id
    assert later.verified


def test_bounded_search_is_labelled_incomplete_and_stays_affordable() -> None:
    jobs = workload()
    rows = brute(jobs, 0, BASE, 40)
    found = recommend(jobs, 0, BASE, budget=40, exhaustive_limit=3, beam_width=4)
    assert found.evaluated < found.affordable
    assert not found.complete and found.affordable == len(rows)
    assert 1 <= found.evaluated <= found.affordable
    assert all(s.cost <= 40 for s in found.suggestions)
    assert found.verified
    wide = recommend(jobs, 0, BASE, budget=40, exhaustive_limit=3, beam_width=10_000)
    assert wide.complete and wide.evaluated == wide.affordable
    exact = recommend(jobs, 0, BASE, budget=40)
    assert wide.suggestions == exact.suggestions
    assert found.best.worst <= exact.best.worst


def test_deterministic_and_inputs_untouched() -> None:
    jobs = workload()
    snapshot = (jobs, BASE.model_dump())
    one = recommend(jobs, 0, BASE, fingerprint="fp")
    two = recommend(jobs, 0, BASE, fingerprint="fp")
    assert one == two and snapshot == (jobs, BASE.model_dump())
    assert one.search_id == search_identity(jobs, 0, BASE, budget=15, fingerprint="fp")
    assert one.search_id != search_identity(jobs, 0, BASE, budget=10, fingerprint="fp")
    assert one.search_id != search_identity(jobs, 0, BASE, budget=15, fingerprint="other")


def test_report_entry_and_validation() -> None:
    from traffictwin.synthetic.queue_lab import _compare

    report = _compare(workload(), BASE, 0, "run", "fp", 0)
    found = recommend_for(report)
    assert found.source_fingerprint == "fp" and found.budget == BASE.budget
    with pytest.raises(ValueError, match="Budget"):
        recommend(workload(), 0, BASE, budget=-1)
    with pytest.raises(ValueError, match="score"):
        recommend(workload(), 8, BASE)
    with pytest.raises(ValueError):
        recommend((), 0, BASE)
