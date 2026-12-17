"""Arrival pace sweep for one queue plan against the unchanged reference.

Replays the recorded synthetic V2I workload of an existing comparison at each
tested arrival pace. Only arrival gaps are divided by the pace; deadlines, work
draws and upload sizes stay fixed. Every tested pace uses the same offers and the
same five sensitivity cases as ``compare_plans``. Untested paces are never
estimated, and no monotone response is assumed. A simultaneous burst has no
arrival gaps and is refused. No workspace or network I/O.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import asdict, dataclass
from typing import Literal

from traffictwin.data_contract.fingerprint import sanitise_for_csv
from traffictwin.synthetic.queue_lab import CASES, Comparison, Plan, QueueSettings, run_queue

SWEEP_MODEL = "traffictwin.synthetic.queue_capacity.v1"
PACES: tuple[int, ...] = (1, 10, 50, 100, 200, 500, 1000)
MAX_OFFERS = 2000
SCOPE = (
    "The model divides arrival gaps by each tested pace. Deadlines, work and upload "
    "sizes stay fixed. The results describe a synthetic workload. They cannot predict "
    "the capacity of a real road, network or roadside unit."
)
# Settings that change schedules. Costs, budget and the target only change the verdict.
_SCHEDULE_FIELDS = (
    "server_mcycles_s",
    "vehicle_mcycles_s",
    "uplink_mbps",
    "return_ms",
    "waiting_spaces",
)

Role = Literal["reference", "selected"]


@dataclass(frozen=True)
class PacePoint:
    """Exact per-case counts at one tested pace. Rejections are part of the denominator."""

    pace: int
    reference_on_time: tuple[int, ...]
    selected_on_time: tuple[int, ...]
    reference_rejected: tuple[int, ...]
    selected_rejected: tuple[int, ...]

    def on_time(self, role: Role) -> tuple[int, ...]:
        return self.reference_on_time if role == "reference" else self.selected_on_time

    def rejected(self, role: Role) -> tuple[int, ...]:
        return self.reference_rejected if role == "reference" else self.selected_rejected


@dataclass(frozen=True)
class RoleSummary:
    """Tested facts only. ``recovered`` lists passes that follow a slower tested failure."""

    passing: tuple[int, ...]
    failing: tuple[int, ...]
    fastest_meeting: int | None
    first_failed: int | None
    recovered: tuple[int, ...]

    @property
    def monotone(self) -> bool:
        return not self.recovered


@dataclass(frozen=True)
class CapacitySummary:
    target_percent: int
    offers: int
    reference: RoleSummary
    selected: RoleSummary


def meets_target(on_time: int, offers: int, target_percent: int) -> bool:
    """Integer comparison identical to ``PlanResult.reaches_target`` for one count."""

    return on_time * 100 >= target_percent * offers


def _check_target(target_percent: int) -> int:
    if type(target_percent) is not int or not 1 <= target_percent <= 100:
        raise ValueError("Choose an on-time target from 1% to 100%.")
    return target_percent


@dataclass(frozen=True)
class CapacitySweep:
    sweep_id: str
    run_id: str
    fingerprint: str
    start_task: str
    settings: QueueSettings
    which: int
    plan: Plan
    offers: int
    points: tuple[PacePoint, ...]

    @property
    def paces(self) -> tuple[int, ...]:
        return tuple(p.pace for p in self.points)

    def point(self, pace: int) -> PacePoint:
        for point in self.points:
            if point.pace == pace:
                return point
        raise ValueError("This pace was not tested.")

    def meets(self, pace: int, role: Role, target_percent: int) -> bool:
        """True only when every one of the five cases reaches the target."""

        target = _check_target(target_percent)
        return all(meets_target(v, self.offers, target) for v in self.point(pace).on_time(role))

    def _role(self, role: Role, target: int) -> RoleSummary:
        flags = [(p.pace, self.meets(p.pace, role, target)) for p in self.points]
        passing = tuple(pace for pace, ok in flags if ok)
        failing = tuple(pace for pace, ok in flags if not ok)
        first_failed = failing[0] if failing else None
        recovered = tuple(
            pace for pace in passing if first_failed is not None and pace > first_failed
        )
        return RoleSummary(
            passing,
            failing,
            max(passing, default=None),
            first_failed,
            recovered,
        )

    def summary(self, target_percent: int) -> CapacitySummary:
        target = _check_target(target_percent)
        return CapacitySummary(
            target,
            self.offers,
            self._role("reference", target),
            self._role("selected", target),
        )

    def to_csv(self, target_percent: int) -> str:
        """One row per tested pace, role and case with exact counts and denominators."""

        target = _check_target(target_percent)
        schedule = json.dumps(_schedule_settings(self.settings), sort_keys=True)
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(
            (
                "model",
                "sweep_id",
                "source_fingerprint",
                "source_run",
                "score_from_task",
                "schedule_settings",
                "pace",
                "role",
                "plan",
                "case",
                "on_time",
                "late",
                "rejected",
                "scored_offers",
                "target_percent",
                "case_meets_target",
                "all_cases_meet_target",
            )
        )
        roles: tuple[tuple[Role, str], ...] = (
            ("reference", Plan().title),
            ("selected", self.plan.title),
        )
        for point in self.points:
            for role, title in roles:
                every = self.meets(point.pace, role, target)
                for case, (good, bad) in enumerate(
                    zip(point.on_time(role), point.rejected(role), strict=True)
                ):
                    writer.writerow(
                        (
                            SWEEP_MODEL,
                            self.sweep_id,
                            self.fingerprint,
                            sanitise_for_csv(self.run_id),
                            sanitise_for_csv(self.start_task),
                            schedule,
                            point.pace,
                            role,
                            title,
                            CASES[case],
                            good,
                            self.offers - good - bad,
                            bad,
                            self.offers,
                            target,
                            "yes" if meets_target(good, self.offers, target) else "no",
                            "yes" if every else "no",
                        )
                    )
        return buffer.getvalue()


def _schedule_settings(cfg: QueueSettings) -> dict[str, int]:
    return {name: getattr(cfg, name) for name in _SCHEDULE_FIELDS}


def _validate_paces(paces: tuple[int, ...]) -> tuple[int, ...]:
    if not paces or any(type(p) is not int or p not in PACES for p in paces):
        raise ValueError("Choose tested paces from the arrival rate menu.")
    if list(paces) != sorted(set(paces)):
        raise ValueError("List each tested pace once, from slowest to fastest.")
    return paces


def _validate(report: Comparison, which: int) -> None:
    if report.burst is not None:
        raise ValueError(
            "A simultaneous burst has no arrival gaps. The pace sweep uses recorded arrivals."
        )
    if not report.fingerprint:
        raise ValueError("Use a comparison with a source fingerprint.")
    if type(which) is not int or not 1 <= which < len(report.plans):
        raise ValueError("Choose an alternative plan from the comparison.")
    if not 0 <= report.start < len(report.workload) or len(report.workload) > MAX_OFFERS:
        raise ValueError("Choose a smaller run for interactive replay (up to 2,000 V2I tasks).")
    if len({o.arrival_s for o in report.workload}) < 2:
        raise ValueError("This workload has no arrival gaps to compress.")


def sweep_identity(report: Comparison, which: int, paces: tuple[int, ...] = PACES) -> str:
    """Stable ID covering the source, offers, scoring start, schedule settings and plan.

    Pace, target, budget and costs are excluded, so applying a tested pace or editing
    the target keeps a finished sweep valid.
    """

    _validate(report, which)
    data = {
        "model": SWEEP_MODEL,
        "fingerprint": report.fingerprint,
        "run": report.run_id,
        "workload": [asdict(o) for o in report.workload],
        "start": report.start,
        "settings": _schedule_settings(report.settings),
        "plan": asdict(report.plans[which].plan),
        "which": which,
        "paces": list(_validate_paces(paces)),
    }
    text = json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _scored(
    report: Comparison, cfg: QueueSettings, plan: Plan
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    good: list[int] = []
    bad: list[int] = []
    for case in CASES:
        events = run_queue(report.workload, report.start, cfg, plan, case)[report.start :]
        good.append(sum(e.on_time for e in events))
        bad.append(sum(e.admitted is False for e in events))
    return tuple(good), tuple(bad)


def sweep_capacity(report: Comparison, which: int, paces: tuple[int, ...] = PACES) -> CapacitySweep:
    """Replay the reference and one alternative at every tested pace and all five cases."""

    sweep_id = sweep_identity(report, which, paces)
    plan = report.plans[which].plan
    reference = report.plans[0].plan
    if reference != Plan():
        raise ValueError("The comparison must start with the unchanged reference.")
    points: list[PacePoint] = []
    for pace in paces:
        cfg = report.settings.model_copy(update={"pace": pace})
        ref_good, ref_bad = _scored(report, cfg, reference)
        sel_good, sel_bad = _scored(report, cfg, plan)
        if pace == report.settings.pace and (
            ref_good != report.plans[0].successes or sel_good != report.plans[which].successes
        ):
            raise ValueError("The sweep does not reproduce the current comparison.")
        points.append(PacePoint(pace, ref_good, sel_good, ref_bad, sel_bad))
    return CapacitySweep(
        sweep_id,
        report.run_id,
        report.fingerprint,
        report.workload[report.start].task,
        report.settings,
        which,
        plan,
        len(report.workload) - report.start,
        tuple(points),
    )
