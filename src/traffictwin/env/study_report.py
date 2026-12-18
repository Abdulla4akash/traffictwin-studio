"""Plain Markdown export of the same paired estimates shown in Studio."""

from __future__ import annotations

from typing import Any


def _points(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.2f}"


def _number(value: float | None) -> str:
    return "—" if value is None else f"{value:.4g}"


def _interval(row: dict[str, Any]) -> str:
    if not row["interval"]:
        return "—"
    lo, hi = row["interval"]
    return f"{_points(lo)} to {_points(hi)}"


def _condition(row: dict[str, Any]) -> str:
    return str(row["variant"]) + (" · outage" if row["outage"] else "")


def study_markdown(report: dict[str, Any]) -> str:
    """Render a complete study without any external paths or executable content."""
    protocol = report["protocol"]
    plan = protocol["plan"]
    n = len(protocol["trace_sha256"])
    lines = [
        "# Placement across traffic traces",
        "",
        f"**{report['evidence']}** · {n} traffic traces · "
        f"{plan['seeds_per_trace']} workloads per trace · {protocol['run_count']} runs",
        "",
        report["limitations"],
        "",
        report["protocol_status"],
        *(
            [
                f"Parent protocol `{protocol['parent_sha256']}`. See protocol.json for the "
                "amendment reason."
            ]
            if protocol["parent_sha256"]
            else []
        ),
        "",
        f"Primary measure **{plan['primary']}** · Baseline **{report['baseline']}**. "
        "Differences are percentage points. Positive values favour the alternative. "
        "A dash marks an unavailable or inapplicable estimate.",
        "",
        "## Effects and changes since fresh information",
        "",
        "The change column subtracts each policy advantage at 0 ms from its advantage "
        "at the tested queue age. A decrease alone does not show a reversal.",
        "",
        "| Link | Age (ms) | Placement | Difference | 95% interval | Holm p | Change | "
        "Change Holm p |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for point in report["contrasts"]:
        if point["metric"] != plan["primary"]:
            continue
        change = point["interaction"] or {}
        lines.append(
            f"| {_condition(point)} | {point['age_ms']} | {point['policy']} | "
            f"{_points(point['mean'])} | {_interval(point)} | {_number(point['holm_p_value'])} | "
            f"{_points(change.get('mean'))} | {_number(change.get('holm_p_value'))} |"
        )
    if plan["margin"] is not None:
        lines.extend(
            [
                "",
                "## Equivalence",
                "",
                report["method"]["equivalence"],
                "",
                "| Link | Age (ms) | Placement | 90% interval | Within margin |",
                "| --- | ---: | --- | ---: | --- |",
            ]
        )
        for point in report["contrasts"]:
            if point["metric"] != plan["primary"]:
                continue
            test = point["equivalence"]
            verdict = {True: "Yes", False: "No", None: test["status"]}[test["demonstrated"]]
            lines.append(
                f"| {_condition(point)} | {point['age_ms']} | {point['policy']} | "
                f"{_interval(test)} | {verdict} |"
            )
    lines.extend(["", "## Reversals", ""])
    for finding in report["crossovers"]:
        brackets = ", ".join(f"{a}–{b} ms" for a, b in finding["brackets"])
        support = ", ".join(f"{a}–{b} ms" for a, b in finding["supported_brackets"])
        lines.append(
            f"- **{finding['policy']}** · {_condition(finding)} · {finding['status']}"
            + (f" · observed {brackets}" if brackets else "")
            + (f" · supported {support}" if support else "")
        )
    lines.extend(
        [
            "",
            "## Class differences",
            "",
            "| Link | Age (ms) | Placement | Measure | Difference | 95% interval |",
            "| --- | ---: | --- | --- | ---: | ---: |",
        ]
    )
    for point in report["contrasts"]:
        if point["metric"] in ("outage_window", "recovery"):
            continue
        lines.append(
            f"| {_condition(point)} | {point['age_ms']} | {point['policy']} | "
            f"{point['metric']} | {_points(point['mean'])} | {_interval(point)} |"
        )
    if report["outage_effects"]:
        lines.extend(
            [
                "",
                "## Outage minus uninterrupted service",
                "",
                "| Link | Age (ms) | Placement | Measure | Difference | 95% interval |",
                "| --- | ---: | --- | --- | ---: | ---: |",
            ]
        )
        for point in report["outage_effects"]:
            lines.append(
                f"| {point['variant']} | {point['age_ms']} | {point['policy']} | "
                f"{point['metric']} | {_points(point['mean'])} | {_interval(point)} |"
            )
    lines.extend(
        [
            "",
            "## Sensitivity to the link model",
            "",
            "Each order is descriptive, best first. Agreement compares each row with the first "
            "link variant at the same age and outage setting.",
            "",
            "| Link | Age (ms) | Order | Rank agreement | Direction agreement |",
            "| --- | ---: | --- | ---: | ---: |",
        ]
    )
    for cell in report["robustness"]:
        order = " → ".join(cell["ranking"]) or "—"
        lines.append(
            f"| {_condition(cell)} | {cell['age_ms']} | {order} | "
            f"{_number(cell['rank_agreement'])} | {_number(cell['sign_agreement'])} |"
        )
    if len(plan["variants"]) > 1:
        lines.extend(
            [
                "",
                "### Direction across link models",
                "",
                "Agreement includes the first model. Zero is a tie. Missing estimates are "
                "excluded from the available count.",
                "",
                "| Condition | Age (ms) | Placement | Agree with first | Available | Planned |",
                "| --- | ---: | --- | ---: | ---: | ---: |",
            ]
        )
        for cell in report["directions"]:
            state = "Outage" if cell["outage"] else "Uninterrupted"
            agreement = "—" if cell["agree"] is None else str(cell["agree"])
            lines.append(
                f"| {state} | {cell['age_ms']} | {cell['policy']} | "
                f"{agreement} | {cell['available']} | {cell['total']} |"
            )
    holdout = report["holdout"]
    if holdout:
        lines.extend(
            [
                "",
                "## Training overlap",
                "",
                f"**{holdout['status']}**",
                "",
                holdout.get("scope", holdout.get("reason", "")),
            ]
        )
        if "declared" in holdout:
            rule = holdout["segment_check"]
            lines.extend(
                [
                    "",
                    f"Tuning history · {holdout['declared']['tuning']}. "
                    "Scenario fingerprints are self-reported and unverified.",
                    "",
                    f"Segment check · {rule['window_samples']} samples per hash, "
                    f"winnowing width {rule['winnow_window']}, "
                    f"{rule['min_shared_samples']} samples per shared run, "
                    f"{rule['min_shared_fraction']:.1%} of evaluation vehicles.",
                ]
            )
        gap = holdout.get("generalisation_gap")
        if gap and gap["status"] == "available":
            lines.extend(
                [
                    "",
                    f"Evaluation minus training **{_points(gap['gap_evaluation_minus_training'])} "
                    f"percentage points** across {gap['evaluation_traces']} evaluation and "
                    f"{gap['training_traces']} training traces.",
                    "",
                ]
            )
            if gap["ci95"]:
                lines.append(
                    f"95% trace bootstrap interval {_interval({'interval': gap['ci95']})} "
                    "percentage points. Training and evaluation were resampled separately."
                )
            elif gap["uncertainty_note"]:
                lines.append(gap["uncertainty_note"])
        elif gap:
            lines.extend(["", gap["reason"]])
        if holdout.get("notes"):
            largest = max(note["matched_fraction"] for note in holdout["notes"])
            lines.extend(
                ["", f"The largest partial match involved {largest:.1%} of evaluation vehicles."]
            )
            lines.extend(
                [
                    "",
                    f"{len(holdout['notes'])} partial matches below the rejection "
                    "threshold. Review the overlap notes in study.json.",
                ]
            )
        if holdout.get("unchecked"):
            lines.extend(["", "Limits of this check", ""])
            lines.extend(f"- {item}" for item in holdout["unchecked"])
    lines.extend(["", "## Methods and identity", ""])
    lines.extend(f"- {value}" for _, value in sorted(report["method"].items()))
    lines.extend(
        [
            "",
            f"Protocol `{protocol['protocol_sha256']}`",
            "",
            f"Study report `{report['report_sha256']}`",
            "",
            "The JSON report includes every denominator, run identity, variance estimate and "
            "adjustment. Retain the original inputs and protocol when sharing a comparison.",
            "",
        ]
    )
    return "\n".join(lines)
