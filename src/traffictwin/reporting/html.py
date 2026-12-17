"""Self-contained HTML rendering for deterministic reports."""

from __future__ import annotations

from html import escape
from pathlib import Path

from traffictwin.reporting.models import ReportClaimAvailability, ReportClaimKind, ResearchReport
from traffictwin.reporting.readout import format_measurement


def _inline_code(line: str) -> str:
    """Only pair backticks from the report formatter. Treat everything else as text."""

    escaped = escape(line)
    parts = escaped.split("`")
    if len(parts) % 2 == 0:
        return escaped
    return "".join(f"<code>{part}</code>" if i % 2 else part for i, part in enumerate(parts))


def _is_command_line(line: str) -> bool:
    """Return True when a line is a single backtick-wrapped command or code line."""

    stripped = line.strip()
    return (
        len(stripped) > 2
        and stripped.startswith("`")
        and stripped.endswith("`")
        and stripped.count("`") == 2
    )


def _highlights(report: ResearchReport) -> str:
    """Summarise only typed claims already in the report, without parsing its prose."""

    comparisons = {
        claim.artifact_key: claim
        for claim in report.claim_snapshots
        if claim.claim_kind is ReportClaimKind.METRIC_COMPARISON
    }
    claims = comparisons or {
        claim.artifact_key: claim
        for claim in report.claim_snapshots
        if claim.claim_kind is ReportClaimKind.METRIC_RESULT
    }
    labels = {
        "task.completion.rate": "Task completion",
        "task.latency.p99_ms": "P99 task latency",
        "trip.duration.p95_s": "P95 trip time",
        "infra.queue_length.max": "Peak queue",
    }
    rows = []
    for key, label in labels.items():
        claim = claims.get(key)
        if claim is None:
            continue
        available = claim.availability is ReportClaimAvailability.AVAILABLE
        if comparisons:
            values = claim.value if available and isinstance(claim.value, dict) else {}
            cells = [
                (
                    field,
                    format_measurement(
                        values.get(field), claim.unit, change=field == "absolute_delta"
                    ),
                )
                for field in ("baseline", "variation", "absolute_delta")
            ]
        else:
            cells = [("value", format_measurement(claim.value if available else None, claim.unit))]
        cell_html = []
        for field, text in cells:
            classes = ["num"]
            if field == "baseline":
                classes.append("col-baseline")
            elif field == "variation":
                classes.append("col-variation")
            elif field == "absolute_delta":
                classes.append("col-change")
            if text == "Unavailable":
                classes.append("is-unavailable")
            class_attr = " ".join(classes)
            cell_html.append(f'<td class="{class_attr}">{escape(text)}</td>')
        rows.append(f'<tr><th scope="row">{label}</th>{"".join(cell_html)}</tr>')
    if not rows:
        return ""
    if comparisons:
        columns = (
            '<th scope="col" class="num col-baseline">Baseline</th>'
            '<th scope="col" class="num col-variation">Variation</th>'
            '<th scope="col" class="num col-change">Change</th>'
        )
    else:
        columns = '<th scope="col" class="num">Value</th>'
    note = (
        " Change is variation minus baseline. Rates use percentage points (pp)."
        if comparisons
        else ""
    )
    caption = "Run comparison" if comparisons else "Run highlights"
    return (
        '<section class="highlights" aria-label="Results summary">\n'
        f'<div class="table-wrap" role="region" aria-label="{caption} table" tabindex="0">\n'
        f"<table><caption>{caption}</caption>\n"
        f'<thead><tr><th scope="col">Measurement</th>{columns}</tr></thead>\n'
        f"<tbody>{''.join(rows)}</tbody></table>\n"
        "</div>\n"
        f'<p class="highlights-note">P99 and P95 are the 99th and 95th percentiles.{note}</p>\n'
        "</section>"
    )


def report_to_html(report: ResearchReport) -> str:
    """Render the report model directly with local styles and no scripts or remote assets."""

    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    title = escape(report.title)
    links = []
    sections = []
    for index, (heading, items) in enumerate(report.sections, 1):
        label = escape(heading)
        links.append(f'<li><a href="#section-{index}">{label}</a></li>')
        list_items = []
        for item in items:
            if _is_command_line(item):
                list_items.append(f'<li class="command-item">{_inline_code(item)}</li>')
            else:
                list_items.append(f"<li>{_inline_code(item)}</li>")
        body = f'<ul class="report-list">{"".join(list_items)}</ul>' if list_items else ""
        sections.append(
            f'<section id="section-{index}" class="report-section"><h2>{label}</h2>{body}</section>'
        )
    if report.analyst_annotations:
        links.append('<li><a href="#annotations">Analyst annotations</a></li>')
    warnings = ""
    if report.warnings:
        warning_items = "".join(
            f'<p class="warning"><strong>Warning</strong> <span>{escape(w)}</span></p>'
            for w in report.warnings
        )
        warnings = (
            '<div class="warnings" role="region" aria-label="Report warnings">'
            f"{warning_items}</div>"
        )
    synthetic = "Synthetic data" if report.synthetic else "Check individual source declarations"
    scope = f"{escape(report.report_type.value)} · {synthetic}"
    generated_iso = escape(report.generated_at.isoformat())
    toc = (
        '<nav aria-label="Report sections">'
        "<strong>Contents</strong>"
        f'<ol class="toc-list">{"".join(links)}</ol>'
        "</nav>"
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<a class="skip-link" href="#report-content">Skip to report content</a>
<header id="top" class="masthead">
<div class="container">
<p class="eyebrow"><strong>TrafficTwin</strong><span class="scope">{scope}</span></p>
<h1>{title}</h1>
<dl class="provenance">
<div><dt>Report ID</dt><dd><code>{escape(report.report_id)}</code></dd></div>
<div><dt>Generated at</dt><dd><time datetime="{generated_iso}">{generated_iso}</time></dd></div>
<div><dt>Source</dt><dd><code>{escape(report.source_reference)}</code></dd></div>
</dl>
</div>
</header>
<main class="container">
{warnings}
{_highlights(report)}
<div class="grid">
{toc}
<div id="report-content" class="report-body">
{"".join(sections)}
{_annotation_html(report)}
<footer class="report-footer">
<a href="#top">Back to top</a> · TrafficTwin · Standalone report
</footer>
</div>
</div>
</main>
</body>
</html>
"""


def _annotation_html(report: ResearchReport) -> str:
    if not report.analyst_annotations:
        return ""
    parts = [
        '<section id="annotations" class="analyst-annotations" aria-label="Analyst annotations">\n',
        "  <h2>Analyst Annotations — Non-computed</h2>\n",
        (
            '  <p class="annotation-boundary"><strong>Analyst-authored append-only commentary.'
            "</strong> These entries are not computed findings and do not change metrics, rules, "
            "provenance, or claim counts.</p>\n"
        ),
    ]
    for annotation in report.analyst_annotations:
        created_iso = escape(annotation.created_at.isoformat())
        parts.extend(
            [
                '  <article class="analyst-annotation">\n',
                (
                    f"    <h3>Annotation {annotation.sequence}: "
                    f"{escape(annotation.decision_label.value)}</h3>\n"
                ),
                '    <dl class="annotation-meta">\n',
                (
                    "      <div><dt>Author</dt><dd><code>"
                    f"{escape(annotation.author_label)}</code></dd></div>\n"
                ),
                (
                    f'      <div><dt>Timestamp</dt><dd><time datetime="{created_iso}">'
                    f"<code>{created_iso}</code></time></dd></div>\n"
                ),
                (
                    "      <div><dt>Target</dt><dd><code>"
                    f"{escape(annotation.target.key)}</code></dd></div>\n"
                ),
                (
                    "      <div><dt>Annotation ID</dt><dd><code>"
                    f"{escape(annotation.annotation_id)}</code></dd></div>\n"
                ),
                "    </dl>\n",
                f'    <p class="analyst-note">{escape(annotation.note)}</p>\n',
                "  </article>\n",
            ]
        )
    parts.append("</section>\n")
    return "".join(parts)
