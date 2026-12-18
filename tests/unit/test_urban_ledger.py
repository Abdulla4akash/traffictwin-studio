"""Per-site service ledger: hand-calculated engine runs, boundaries and rejections."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from typing import Any

import pytest

from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import ExplicitTask, Link, MobilityTrace, Outage, Rsu, Scenario
from traffictwin.env.policies import AlwaysOffload, Ingress, LeastLoaded
from traffictwin.env.scenarios import scenario_from_mobility
from traffictwin.env.simulator import (
    Placement,
    PlacementRequest,
    Simulation,
    Task,
    TaskOutcome,
    simulate,
)
from traffictwin.urban.ledger import LEDGER_KEYS, SITE_LOAD_KEYS, service_ledger

Field = int | float | str | None

A = Rsu(
    rsu_id="a", x_m=0.0, y_m=0.0, units=1, max_units=1, waiting_spaces=1, unit_speed_mcycles_s=1000
)
B = Rsu(
    rsu_id="b", x_m=50.0, y_m=0.0, units=1, max_units=1, waiting_spaces=0, unit_speed_mcycles_s=1000
)
HALF_S = 500_000_000  # cycles: 0.5 s on a 1000 Mcycle/s unit


class ForwardF:
    """Send tasks whose ID starts with ``f`` to ``b``; serve the rest at their ingress."""

    name = "forward-f"

    def reset(self, scenario: Scenario, seed: int) -> None:
        return None

    def place(self, request: PlacementRequest) -> str:
        return "b" if request.task.task_id.startswith("f") else request.ingress


def _task(task_id: str, at: int, ingress: str | None, cycles: int = HALF_S) -> ExplicitTask:
    return ExplicitTask(
        task_id=task_id,
        vehicle_id=f"veh-{task_id}",
        arrival_us=at,
        deadline_us=600_000,
        cycles=cycles,
        size_bytes=1000,
        ingress=ingress,
    )


def scenario() -> Scenario:
    """Two seconds, two sites, uploads of exactly 1 ms (8000 bits at 8 Mbit/s)."""
    tasks = (
        _task("t1", 0, "a"),  # served [1 ms, 501 ms), done 511 ms: on time
        _task("t2", 1_000, "a"),  # waits, served [501 ms, 1001 ms): late
        _task("t3", 2_000, "a"),  # one unit busy, one space taken: queue full
        _task("f4", 3_000, "a"),  # forwarded, reaches b at 9 ms, served [9, 509) ms
        _task("t8", 3_500, "a"),  # a's channel busy until 4 ms: dropped
        _task("t7", 100_000, None, cycles=3_000_000),  # no coverage, local 10 ms
        _task("t6", 1_200_000, "b"),  # b in outage: rejected unavailable
        _task("t5", 1_500_000, "a", cycles=2 * HALF_S),  # served past the horizon
    )
    vehicles = [task.vehicle_id for task in tasks]
    far = dict.fromkeys(vehicles, (9_000.0,))
    link = Link(
        model="fixed", fixed_uplink_mbps=8, return_ms=10, backhaul_ms=5, shared_wait_limit_us=0
    )
    return Scenario(
        name="ledger",
        description="Hand-calculated ledger fixture",
        duration_s=2,
        mobility=MobilityTrace("test", 1_000_000, dict.fromkeys(vehicles, (0,)), far, far),
        rsus=(A, B),
        link=link,
        explicit_tasks=tasks,
        outages=(Outage(rsu_id="b", start_us=1_000_000, end_us=2_000_000),),
    )


def _row(site: str, start: int, busy_us: int, **counts: int) -> dict[str, Any]:
    base = dict.fromkeys(SITE_LOAD_KEYS[2:9], 0)
    base.update(counts)
    seconds = busy_us / 1_000_000
    return {
        "site_id": site,
        "bin_start_us": start,
        **base,
        "busy_unit_s": seconds,
        "utilisation": seconds,  # one unit, one-second bins
    }


def _run() -> tuple[TaskOutcome, ...]:
    return simulate(
        scenario(), seed=0, vehicle_policy=AlwaysOffload(), placement=ForwardF()
    ).outcomes


def test_engine_run_matches_hand_calculation() -> None:
    outcomes = _run()
    by_id = {o.task.task_id: o for o in outcomes}
    assert by_id["t2"].started_us == by_id["t1"].finished_us == 501_000  # same-instant handoff
    assert by_id["t3"].drop_reason == "queue_full"
    assert by_id["t8"].drop_reason == "channel_busy"
    assert by_id["t6"].drop_reason == "rsu_unavailable"
    assert (by_id["f4"].target, by_id["f4"].admitted_us) == ("b", 9_000)
    assert by_id["t5"].completion_us == 2_511_000  # created in bin 1, finishes after horizon

    ledger = service_ledger(outcomes, (B, A), duration_s=2, bin_s=1)
    assert tuple(ledger) == LEDGER_KEYS
    assert ledger["site_load"] == [
        # t1 500 ms + t2 499 ms of service in clock bin 0
        _row(
            "a",
            0,
            999_000,
            arrivals=3,
            admitted=2,
            rejected_queue_full=1,
            compute_completed=2,
            on_time=1,
        ),
        # t2's last 1 ms + t5 clipped at the horizon to 499 ms
        _row("a", 1_000_000, 500_000, arrivals=1, admitted=1, compute_completed=1),
        _row(
            "b", 0, 500_000, arrivals=1, admitted=1, forwarded_in=1, compute_completed=1, on_time=1
        ),
        _row("b", 1_000_000, 0, arrivals=1, rejected_unavailable=1),
    ]
    assert {k: v for k, v in ledger.items() if k != "site_load"} == {
        "local_on_time": 1,
        "offered_local": 1,
        "offered_v2i": 7,
        "in_flight": 0,
        "channel_busy": 1,
    }
    for row in ledger["site_load"]:
        assert tuple(row) == SITE_LOAD_KEYS
        rejected = row["rejected_queue_full"] + row["rejected_unavailable"]
        assert row["arrivals"] == row["admitted"] + rejected


def test_output_is_invariant_to_outcome_and_site_order_and_names_no_tasks() -> None:
    outcomes = _run()
    expected = service_ledger(outcomes, (A, B), duration_s=2, bin_s=1)
    shuffled = list(outcomes)
    random.Random(4).shuffle(shuffled)  # noqa: S311 - test order only
    assert service_ledger(shuffled, [B, A], duration_s=2, bin_s=1) == expected
    text = json.dumps(expected)
    assert "veh-" not in text and "t1" not in text and "f4" not in text


def test_partial_engine_run_counts_unplaced_and_en_route_tasks_in_flight() -> None:
    simulation = Simulation(scenario(), seed=0, vehicle_policy=AlwaysOffload())
    while (request := simulation.advance()) is not None and request.task.task_id != "f4":
        simulation.place(ForwardF().place(request))
    assert request is not None
    created = simulation.outcomes[:4]  # t1, t2, t3 and f4; later tasks are not created yet
    with pytest.raises(ValueError, match="not yet created|was the task created"):
        service_ledger(simulation.outcomes, (A, B), duration_s=2, bin_s=1)
    pending = service_ledger(created, (A, B), duration_s=2, bin_s=1)
    simulation.place("b")  # forwarded with 5 ms backhaul, not yet arrived
    en_route = service_ledger(created, (A, B), duration_s=2, bin_s=1)
    assert pending == en_route
    assert en_route["in_flight"] == 1
    assert en_route["offered_v2i"] == 4
    assert sum(row["arrivals"] for row in en_route["site_load"]) == 3
    assert sum(row["forwarded_in"] for row in en_route["site_load"]) == 0


def _outcome(index: int, created: int, **fields: Field) -> TaskOutcome:
    task = Task(
        index=index,
        task_id=f"secret-{index}",
        vehicle_id="veh-secret",
        task_class="c",
        arrival_us=created,
        deadline_us=1_000_000,
        cycles=1,
        size_bytes=0,
    )
    return replace(TaskOutcome(task), **fields)  # type: ignore[arg-type]


def _served(index: int, start: int, end: int, *, site: str = "a", created: int = 0) -> TaskOutcome:
    return _outcome(
        index,
        created,
        decision="v2i",
        ingress=site,
        target=site,
        admitted_us=start,
        started_us=start,
        finished_us=end,
        completion_us=end,
    )


def test_service_straddling_several_clock_bins_is_split_exactly() -> None:
    two = A.model_copy(update={"units": 2, "max_units": 2})
    outcomes = [_served(0, 500_000, 3_250_001), _served(1, 3_999_999, 9_000_000)]
    rows = service_ledger(outcomes, [two], duration_s=4, bin_s=1)["site_load"]
    assert [r["busy_unit_s"] for r in rows] == [0.5, 1.0, 1.0, 0.250002]
    assert [r["utilisation"] for r in rows] == [0.25, 0.5, 0.5, 0.125001]
    assert [r["arrivals"] for r in rows] == [2, 0, 0, 0]  # both created at 0
    assert [r["on_time"] for r in rows] == [0, 0, 0, 0]  # 3.25 s and 9 s > 1 s deadline


def test_bin_edges_are_half_open() -> None:
    outcomes = [
        _served(0, 999_999, 1_000_000, created=999_999),
        _served(1, 1_000_000, 1_000_001, created=1_000_000),
    ]
    rows = service_ledger(outcomes, [A], duration_s=2, bin_s=1)["site_load"]
    assert [(r["arrivals"], r["busy_unit_s"]) for r in rows] == [(1, 0.000001), (1, 0.000001)]


def test_empty_run_lists_every_site_and_bin() -> None:
    ledger = service_ledger([], [B, A], duration_s=6, bin_s=2)
    assert [(r["site_id"], r["bin_start_us"]) for r in ledger["site_load"]] == [
        (s, t) for s in "ab" for t in (0, 2_000_000, 4_000_000)
    ]
    assert all(r["utilisation"] == 0 and r["arrivals"] == 0 for r in ledger["site_load"])
    assert ledger["offered_local"] == ledger["offered_v2i"] == 0


def test_capacity_and_waiting_violations_are_rejected() -> None:
    with pytest.raises(ValueError, match="compute units"):
        service_ledger([_served(0, 10, 20), _served(1, 19, 30)], [A], duration_s=1, bin_s=1)
    service_ledger([_served(0, 10, 20), _served(1, 20, 30)], [A], duration_s=1, bin_s=1)
    queued = [
        _served(0, 5, 10, site="b"),
        _outcome(1, 0, decision="v2i", ingress="b", target="b", admitted_us=5),
    ]
    with pytest.raises(ValueError, match="waiting spaces"):
        service_ledger(queued, [B], duration_s=1, bin_s=1)
    roomy = B.model_copy(update={"waiting_spaces": 1})
    assert service_ledger(queued, [roomy], duration_s=1, bin_s=1)["site_load"][0]["admitted"] == 2


def _v2i(**fields: Field) -> TaskOutcome:
    return replace(_served(0, 10, 20), **fields)  # type: ignore[arg-type]


def _local(**fields: Field) -> TaskOutcome:
    return _outcome(0, 5, **({"started_us": 5, "finished_us": 6, "completion_us": 6} | fields))


INVALID: list[tuple[list[Any], str]] = [
    ([_v2i(decision="v2v")], "unsupported decision"),
    ([_v2i(decision="")], "unsupported decision"),
    ([_v2i(ingress=None)], "ingress"),
    ([_v2i(ingress="secret-rsu")], "ingress"),
    ([_v2i(target="secret-rsu")], "unknown target"),
    (
        [
            _v2i(
                admitted_us=None,
                started_us=None,
                finished_us=None,
                completion_us=None,
                drop_reason="secret",
            )
        ],
        "drop reason",
    ),
    ([_v2i(completion_us=None, drop_reason="queue_full")], "rejected outcome"),
    ([_v2i(drop_reason="queue_full")], "both completed and dropped"),
    (
        [_v2i(admitted_us=None, started_us=None, finished_us=None, completion_us=None)],
        "neither admitted",
    ),
    ([_v2i(started_us=5)], "before it is admitted"),
    ([_v2i(finished_us=10)], "finishes before"),
    ([_v2i(finished_us=None)], "start without a finish"),
    ([_v2i(completion_us=19)], "completes before"),
    ([_v2i(admitted_us=True)], "non-integer"),
    ([_v2i(started_us=10.0)], "non-integer"),
    ([_v2i(admitted_us=-1)], "before its task was created"),
    ([_local(ingress="a")], "local outcome"),
    ([_local(completion_us=None)], "start without|service record"),
    ([_outcome(0, 5)], "service record"),
    (
        [_outcome(0, 5, decision="v2i", ingress="a", drop_reason="channel_busy", target="a")],
        "channel_busy",
    ),
    ([_outcome(0, 5, decision="v2i", ingress="a", started_us=6, finished_us=7)], "in-flight"),
    ([_local(), _local()], "repeat"),
    ([_outcome(0, 1_000_000)], "outside"),
    ([_outcome(0, -1)], "outside"),
    (["veh-secret"], "TaskOutcome"),
]


@pytest.mark.parametrize(("outcomes", "message"), INVALID)
def test_invalid_outcomes_are_rejected_without_identifiers(
    outcomes: list[Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message) as error:
        service_ledger(outcomes, [A, B], duration_s=1, bin_s=1)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    ("sites", "duration_s", "bin_s", "message"),
    [
        ([A], 3, 2, "divide"),
        ([A], True, 1, "duration_s"),
        ([A], 0, 1, "duration_s"),
        ([A], 2, 3, "bin_s"),
        ([A], 2, 1.0, "bin_s"),
        ([], 1, 1, "non-empty"),
        ([A, A], 1, 1, "unique"),
        (["a"], 1, 1, "Rsu"),
        ("a", 1, 1, "non-empty"),
        ([A], 200_000, 1, "too many"),
    ],
)
def test_invalid_settings_are_rejected(
    sites: list[object], duration_s: object, bin_s: object, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        service_ledger([], sites, duration_s=duration_s, bin_s=bin_s)  # type: ignore[arg-type]


@pytest.mark.parametrize("placement", [Ingress(), LeastLoaded()])
def test_generated_engine_run_reconciles(placement: Placement) -> None:
    mobility = grid_mobility(
        vehicles=12, blocks=2, spacing_m=100, speed_m_s=10, duration_s=20, seed=3
    )
    sites = (
        Rsu(rsu_id="a", x_m=0.0, y_m=0.0, coverage_m=90.0, waiting_spaces=2),
        Rsu(rsu_id="b", x_m=200.0, y_m=200.0, coverage_m=90.0, units=2, waiting_spaces=1),
    )
    built = scenario_from_mobility(
        "s", mobility, sites, duration_s=20, arrival_rate_per_vehicle_s=2.0
    )
    outcomes = simulate(built, seed=1, vehicle_policy=AlwaysOffload(), placement=placement).outcomes
    ledger = service_ledger(outcomes, sites, duration_s=20, bin_s=5)
    rows = ledger["site_load"]
    arrivals = sum(r["arrivals"] for r in rows)
    assert len(outcomes) > 100 and arrivals > 50 and ledger["offered_local"] > 0
    assert ledger["offered_local"] + ledger["offered_v2i"] == len(outcomes)
    assert ledger["offered_v2i"] == ledger["channel_busy"] + ledger["in_flight"] + arrivals
    assert ledger["in_flight"] == 0  # the simulator drains every placed task
    on_time = sum(o.on_time for o in outcomes)
    assert sum(r["on_time"] for r in rows) + ledger["local_on_time"] == on_time
    queue_full = sum(o.drop_reason == "queue_full" for o in outcomes)
    assert sum(r["rejected_queue_full"] for r in rows) == queue_full
    assert (queue_full > 0) == isinstance(placement, Ingress)  # forwarding relieves the queue
    forwarded = sum(o.target is not None and o.target != o.ingress for o in outcomes)
    assert sum(r["forwarded_in"] for r in rows) == forwarded
    assert (forwarded == 0) == isinstance(placement, Ingress)
    assert all(0 <= r["utilisation"] <= 1 for r in rows)
    busy_us = sum(
        min(o.finished_us, 20_000_000) - min(o.started_us, 20_000_000)
        for o in outcomes
        if o.decision == "v2i" and o.started_us is not None and o.finished_us is not None
    )
    assert round(sum(r["busy_unit_s"] for r in rows) * 1_000_000) == busy_us
