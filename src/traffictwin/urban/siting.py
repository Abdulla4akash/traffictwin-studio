"""Matched comparisons of roadside site plans on the same local recording windows."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from traffictwin.env.model import EVIDENCE_LABEL
from traffictwin.env.simulator import TaskOutcome
from traffictwin.env.study_plan import canonical, digest
from traffictwin.urban.contrasts import plan_effects
from traffictwin.urban.design import Settings
from traffictwin.urban.ledger import service_ledger
from traffictwin.urban.protocol import MAX_CELLS, Prepared
from traffictwin.urban.siting_plan import (
    combine_settings,
    freeze_siting,
    prepare_siting,
)
from traffictwin.urban.study import execute_prepared

__all__ = ["combine_settings", "freeze_siting", "run_siting", "validate_siting_report"]

Row = dict[str, Any]
FORMAT = "traffictwin.urban.report.v2"
MAX_REPORT = 160_000_000
LIMITATIONS = (
    "Simulated and exploratory. The sample describes the recorded fleet only. "
    "Site effects compare fixed-capacity plans on identical simulated task arrivals, "
    "under per-vehicle Poisson demand and nominal disc coverage. Actual radio quality, "
    "changes in travel behaviour and real-world outcomes are unmeasured. "
    "Local execution can succeed outside coverage. Support counts refer to presence spans, "
    "which can include multiple spans per vehicle. Low support is a screening flag only. "
    "Zone groups pool offered tasks within each run and have no population weighting. "
    "They describe areas and cannot identify individual effects. Block independence is assumed. "
    "Review small counts, dates and locations before sharing."
)


def _compare(studies: list[Row], protocol: Row, settings: Settings) -> Row:
    def tagged(table: str) -> list[Row]:
        return [{"plan": s["plan"], **row} for s in studies for row in s["report"][table]]

    return plan_effects(
        tagged("runs"),
        tagged("cells"),
        plans=[s["plan"] for s in studies],
        groups=protocol["groups"],
        pairwise=protocol.get("pairwise", False),
        settings=settings,
    )


def _run_plan(name: str, study: Prepared, service: list[Row], loads: list[Row]) -> Row:
    settings = study.design.settings
    sites = study.plan.rsus()

    def collect(key: Row, outcomes: Sequence[TaskOutcome]) -> None:
        detail = service_ledger(
            outcomes, sites, duration_s=settings.duration_s, bin_s=settings.bin_s
        )
        bins = detail.pop("site_load")
        key = {"plan": name, **key}
        loads.extend({**key, **item} for item in bins)
        service.append({**key, **detail})

    return {"plan": name, "report": execute_prepared(study, observe=collect)}


def run_siting(protocol: bytes, traces: Sequence[bytes]) -> Row:
    """Rebuild the entire paired design and observe each run exactly once."""
    lock, prepared = prepare_siting(protocol, traces)
    service: list[Row] = []
    loads: list[Row] = []
    studies: list[Row] = []
    n_cells = 0
    for name, study in prepared:
        result = _run_plan(name, study, service, loads)
        n_cells += len(result["report"]["cells"])
        if n_cells > MAX_CELLS:
            raise ValueError("More than 150,000 zone and ingress cells across site plans")
        studies.append(result)
    report = {
        "format": FORMAT,
        "protocol": lock,
        "evidence": EVIDENCE_LABEL,
        "mobility_source_class": lock["mobility_source_class"],
        "limitations": LIMITATIONS,
        "studies": studies,
        "service": service,
        "site_load": loads,
        **_compare(studies, lock, prepared[0][1].design.settings),
    }
    report["report_sha256"] = digest(report)
    if len(canonical(report)) + 1 > MAX_REPORT:
        raise ValueError("Siting report exceeds 160 MB. Reduce the design or use wider bins")
    return report


def validate_siting_report(report: Row) -> None:
    """Check aggregate identities and arithmetic without the private trajectories."""
    from traffictwin.urban.siting_checks import check_tables

    try:
        if not isinstance(report, dict) or set(report) != {
            "format",
            "protocol",
            "evidence",
            "mobility_source_class",
            "limitations",
            "studies",
            "service",
            "site_load",
            "effects",
            "trace_means",
            "report_sha256",
        }:
            raise ValueError("Expected a complete siting report with known fields")
        if (
            report["format"] != FORMAT
            or report["evidence"] != EVIDENCE_LABEL
            or report["limitations"] != LIMITATIONS
        ):
            raise ValueError("Unknown siting format, evidence or limitations")
        if len(canonical(report)) + 1 > MAX_REPORT:
            raise ValueError("Siting report exceeds 160 MB")
        if (
            digest({k: v for k, v in report.items() if k != "report_sha256"})
            != report["report_sha256"]
        ):
            raise ValueError("Siting report digest mismatch")
        settings = check_tables(report)
        contrast = _compare(report["studies"], report["protocol"], settings)
        for key in ("effects", "trace_means"):
            if canonical(contrast[key]) != canonical(report[key]):
                raise ValueError(f"Plan {key} differ from the paired counts")
    except (AttributeError, IndexError, KeyError, OverflowError, RecursionError, TypeError):
        raise ValueError("Invalid or incomplete aggregate siting tables") from None
