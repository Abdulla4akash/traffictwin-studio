"""Independent arithmetic checks for local tables, horizons and paired estimates."""

from __future__ import annotations

from typing import Any

import pytest

from traffictwin.env.bench import PolicySet, run_policy_set
from traffictwin.env.model import ExplicitTask, Link, MobilityTrace, Scenario
from traffictwin.urban.design import Settings
from traffictwin.urban.inference import TraceContext, blocked_effects
from traffictwin.urban.tables import parse_classes, parse_sites

SITES = (
    b"site_id,x_m,y_m,coverage_m,units,max_units,unit_speed_mcycles_s,waiting_spaces\n"
    b"west,500000,5900000,100,1,2,1000,1\n"
    b"east,500200,5900000,100,1,2,1000,1\n"
)
DEMAND = b"name,cycles,size_bytes,deadline_ms,weight\nrequest,100000000,1250,300,1\n"


def test_one_more_unit_changes_only_west_admissions() -> None:
    arrivals = ("west", "west", "west", "east")
    task = parse_classes(DEMAND)[0]
    vehicles = [f"probe-{i}" for i in range(4)]
    trace = MobilityTrace(
        "test",
        1_000_000,
        dict.fromkeys(vehicles, (0,)),
        dict.fromkeys(vehicles, (500000.0,)),
        dict.fromkeys(vehicles, (5900000.0,)),
    )

    def scenario(raw: bytes) -> Scenario:
        return Scenario(
            name="paired",
            description="Capacity fixture",
            duration_s=1,
            mobility=trace,
            rsus=tuple(s.as_rsu() for s in parse_sites(raw)),
            link=Link(model="fixed", fixed_uplink_mbps=10, return_ms=5),
            explicit_tasks=tuple(
                ExplicitTask(
                    task_id=f"q{i}",
                    vehicle_id=vehicles[i],
                    ingress=site,
                    deadline_us=1000 * task.deadline_ms,
                    arrival_us=0,
                    cycles=task.cycles,
                    task_class=task.name,
                    size_bytes=task.size_bytes,
                )
                for i, site in enumerate(arrivals)
            ),
        )

    before = scenario(SITES)
    after = scenario(SITES.replace(b"100,1,2", b"100,2,2", 1))
    assert before.fingerprint() != after.fingerprint()
    old = run_policy_set(before, PolicySet("ingress"), 0)
    new = run_policy_set(after, PolicySet("ingress"), 0)
    assert [o.completion_us for o in old.outcomes] == [106_000, 206_000, None, 106_000]
    assert [o.completion_us for o in new.outcomes] == [106_000, 106_000, 206_000, 106_000]
    assert old.outcomes[2].drop_reason == "queue_full"
    assert new.outcomes[2].admitted_us == 1000
    assert old.outcomes[-1].admitted_us == new.outcomes[-1].admitted_us == 1000


@pytest.mark.parametrize(
    "bad",
    [
        SITES.replace(b"max_units", b"units"),
        SITES.replace(b"100,1,2", b"100,3,2"),
        SITES.replace(b"500200", b"500000"),
        SITES.replace(b"east", b"west"),
        SITES.replace(b"100,1,2", b"nan,1,2"),
        SITES.replace(b"100,1,2", b"100,-1,2"),
        SITES.replace(b"100,1,2", b"100,1.0,2"),
        SITES.replace(b"west", b"=formula"),
        SITES + b"extra,column\n",
        SITES.replace(b"100,1,2", b"100,1,2,0"),
    ],
)
def test_reject_invalid_sites(bad: bytes) -> None:
    with pytest.raises(ValueError):
        parse_sites(bad)


@pytest.mark.parametrize(
    "bad",
    [
        DEMAND.replace(b",1\n", b",0.5\n"),
        DEMAND.replace(b",1\n", b",1e2000\n"),
        DEMAND.replace(b"300", b"0"),
        DEMAND.replace(b"cycles", b"bytes"),
        DEMAND.replace(b"1250", b"-123"),
        DEMAND + b"request,42,50,50,1\n",
        b"\xff",
    ],
)
def test_reject_invalid_classes(bad: bytes) -> None:
    with pytest.raises(ValueError):
        parse_classes(bad)


def test_dates_are_local_to_the_study_not_the_host() -> None:
    ctx = TraceContext(recorded_date="2026-08-02", day_type="Sunday", period="am", block_id="one")
    s = Settings(
        contexts=(ctx,),
        weights={"Sunday/am": 1.0},
        time_zone="Europe/London",
        duration_s=3600,
        bin_s=900,
        rate=0.25,
    )
    assert s.local_date("2026-08-01T23:30:00Z") == "2026-08-02"
    with pytest.raises(ValueError, match="UTC"):
        s.local_date("2026-08-01T23:30:00")


def test_weighted_block_effect_has_opposite_sign_to_flat_trace_mean() -> None:
    samples = ((0, 4), (4,), (6,), (20,), (-14, -10), (-8,), (-4,), (-16,))
    contexts = []
    runs: list[dict[str, Any]] = []
    for trace, (block, points) in enumerate(zip((1, 1, 1, 2, 3, 3, 3, 4), samples, strict=True), 1):
        contexts.append(
            TraceContext(
                recorded_date=f"2026-12-0{block}",
                day_type="workday",
                period="AM" if block < 3 else "PM",
                block_id=f"day-{block}",
            )
        )
        for seed, delta in enumerate(points):
            for policy, n in (("ingress", 50), ("random", 50 + delta)):
                runs.append(
                    {
                        "trace": trace,
                        "seed": seed,
                        "age_ms": 0,
                        "policy": policy,
                        "variant": "fixed",
                        "outage": False,
                        "offered": 100,
                        "on_time": n,
                    }
                )
    result = blocked_effects(
        runs,
        [],
        contexts=contexts,
        weights={"workday/AM": 0.75, "workday/PM": 0.25},
        baseline="ingress",
        repetitions=1000,
        seed=7,
    )
    effects = {r["stratum"]: r for r in result["effects"]}
    assert effects["workday/AM"]["mean"] == pytest.approx(0.12)
    assert effects["workday/PM"]["mean"] == pytest.approx(-0.12)
    assert effects[""]["mean"] == pytest.approx(0.06)
    assert effects[""]["n_units"] == 4
    assert effects[""]["lower"] is None
    assert sum(row["mean"] for row in result["trace_means"]) / 8 == pytest.approx(-0.01)
