"""Descriptive sign counts of primary contrasts across link variants. Software checks only."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from traffictwin.env.model import Outage
from traffictwin.env.study_analysis import analyse
from traffictwin.env.study_plan import StudyPlan, canonical, read_record

Rate = Callable[[str, bool, int, str, int], float | None]
KEYS = {"outage", "age_ms", "policy", "reference", "signs", "agree", "available", "total"}
VARIANTS = ("independent", "shared", "fixed-rate")


def _plan(**options: object) -> StudyPlan:
    defaults = {
        "vehicles": 4,
        "duration_s": 10,
        "ages_ms": (0, 200),
        "repetitions": 1000,
        "mobility_seeds": (0, 1, 2),
        "seeds_per_trace": 1,
        "variants": VARIANTS,
        "policies": ("ingress", "least-loaded", "random"),
    }
    return read_record(StudyPlan, canonical({**defaults, **options}))


def _report(plan: StudyPlan, rate: Rate) -> dict[str, Any]:
    states = (False, True) if plan.outages else (False,)
    rows = []
    for trace in range(1, len(plan.mobility_seeds) + 1):
        for variant in plan.variants:
            for outage in states:
                for age in plan.ages_ms:
                    for policy in plan.policies:
                        value = rate(variant, outage, age, policy, trace)
                        group = {"on_time_rate": value}
                        rows.append(
                            {
                                "trace": trace,
                                "seed": trace,
                                "age_ms": age,
                                "policy": policy,
                                "outage": outage,
                                "variant": variant,
                                "on_time_rate": 0.5 if value is None else value,
                                "macro_on_time_rate": value,
                                "classes": {c: dict(group) for c in ("T1", "T2", "T3")},
                                "window": group,
                                "recovery": group,
                            }
                        )
    return analyse(plan, rows)


def _cells(report: dict[str, Any]) -> dict[tuple[bool, int, str], dict[str, Any]]:
    return {(d["outage"], d["age_ms"], d["policy"]): d for d in report["directions"]}


def test_agreement_disagreement_and_ties_count_against_the_first_variant() -> None:
    gains = {
        "least-loaded": {"independent": 0.1, "shared": -0.1, "fixed-rate": 0.2},
        "random": {"independent": 0.0, "shared": 0.0, "fixed-rate": 0.05},
    }

    def rate(variant: str, outage: bool, age: int, policy: str, trace: int) -> float:
        base = 0.4 + 0.01 * trace
        return base if policy == "ingress" else base + gains[policy][variant]

    report = _report(_plan(), rate)
    assert {"contrasts", "robustness", "crossovers", "outage_effects", "primary_tests"} <= set(
        report
    )
    directions = report["directions"]
    assert [(d["outage"], d["age_ms"], d["policy"]) for d in directions] == [
        (False, 0, "least-loaded"),
        (False, 0, "random"),
        (False, 200, "least-loaded"),
        (False, 200, "random"),
    ]
    assert all(set(d) == KEYS for d in directions)
    agree = _cells(report)[(False, 200, "least-loaded")]
    assert agree["reference"] == "independent"
    assert list(agree["signs"].items()) == [("independent", 1), ("shared", -1), ("fixed-rate", 1)]
    assert (agree["agree"], agree["available"], agree["total"]) == (2, 3, 3)
    tie = _cells(report)[(False, 0, "random")]
    assert tie["signs"] == {"independent": 0, "shared": 0, "fixed-rate": 1}
    assert (tie["agree"], tie["available"], tie["total"]) == (2, 3, 3)
    assert report == _report(_plan(), rate)


def test_missing_class_means_are_unavailable_not_zero() -> None:
    def rate(variant: str, outage: bool, age: int, policy: str, trace: int) -> float | None:
        if (
            policy == "least-loaded"
            and trace == 2
            and (variant, age)
            in {
                ("independent", 0),
                ("shared", 200),
            }
        ):
            return None
        return 0.3 if policy == "ingress" else 0.4

    report = _report(_plan(primary="T1"), rate)
    first_missing = _cells(report)[(False, 0, "least-loaded")]
    assert first_missing["signs"] == {"independent": None, "shared": 1, "fixed-rate": 1}
    assert (first_missing["agree"], first_missing["available"]) == (None, 2)
    other_missing = _cells(report)[(False, 200, "least-loaded")]
    assert other_missing["signs"] == {"independent": 1, "shared": None, "fixed-rate": 1}
    assert (other_missing["agree"], other_missing["available"], other_missing["total"]) == (2, 2, 3)
    assert _cells(report)[(False, 0, "random")]["agree"] == 3


def test_outage_conditions_are_summarised_separately() -> None:
    outage = Outage(rsu_id="rsu-01", start_us=1_000_000, end_us=2_000_000).model_dump()
    plan = _plan(variants=("shared", "independent"), ages_ms=(0,), outages=(outage,))

    def rate(variant: str, outage: bool, age: int, policy: str, trace: int) -> float:
        if policy == "ingress":
            return 0.5
        return 0.4 if outage and variant == "independent" else 0.6

    cells = _cells(_report(plan, rate))
    assert set(cells) == {
        (False, 0, "least-loaded"),
        (False, 0, "random"),
        (True, 0, "least-loaded"),
        (True, 0, "random"),
    }
    calm, down = cells[(False, 0, "least-loaded")], cells[(True, 0, "least-loaded")]
    assert calm["reference"] == down["reference"] == "shared"
    assert calm["signs"] == {"shared": 1, "independent": 1} and calm["agree"] == 2
    assert down["signs"] == {"shared": 1, "independent": -1} and down["agree"] == 1
    assert list(down["signs"]) == ["shared", "independent"]
