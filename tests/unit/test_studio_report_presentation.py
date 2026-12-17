"""Focused presentation, accessibility, print, and sanitizer tests for HTML reports."""

from __future__ import annotations

from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

from traffictwin.annotations import (
    AnalystAnnotationRequest,
    AnalystAnnotationTargetKind,
    AnalystDecisionLabel,
    build_analyst_annotation,
)
from traffictwin.reporting.annotation_rendering import attach_analyst_annotations
from traffictwin.reporting.builder import (
    build_comparison_report,
    build_diagnostics_report,
    build_full_report,
    build_run_report,
)
from traffictwin.reporting.html import report_to_html
from traffictwin.reporting.models import (
    ReportClaimAvailability,
    ReportClaimKind,
    ReportClaimSnapshot,
    ResearchReport,
)
from traffictwin.synthetic.bundles import write_synthetic_bundle
from traffictwin.synthetic.scenarios import preset_config

FIXED_TIME = datetime(2026, 7, 18, 12, 0, tzinfo=UTC)
VOID_ELEMENTS = {"meta", "br", "hr", "img", "input", "link"}


class _StructureParser(HTMLParser):
    """Verify balanced tags and collect IDs and internal fragment links."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.ids: set[str] = set()
        self.fragment_links: list[str] = []
        self.mismatches: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        element_id = attr_map.get("id")
        if element_id:
            self.ids.add(element_id)
        href = attr_map.get("href")
        if tag == "a" and href and href.startswith("#"):
            self.fragment_links.append(href[1:])
        if tag not in VOID_ELEMENTS:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_ELEMENTS:
            return
        if not self.stack or self.stack[-1] != tag:
            self.mismatches.append(f"unexpected </{tag}> (stack={self.stack[-3:]})")
            return
        self.stack.pop()


def _parse_structure(html: str) -> _StructureParser:
    parser = _StructureParser()
    parser.feed(html)
    parser.close()
    return parser


def _clock() -> datetime:
    return FIXED_TIME


def test_five_export_reports_render_valid_offline_deterministic_html(tmp_path: Path) -> None:
    baseline = write_synthetic_bundle(preset_config("baseline"), tmp_path / "baseline")
    stressed = write_synthetic_bundle(
        preset_config("stressed_demand"), tmp_path / "stressed_demand"
    )
    under = write_synthetic_bundle(preset_config("under_offloading"), tmp_path / "under_offloading")
    bottleneck = write_synthetic_bundle(
        preset_config("infrastructure_bottleneck"), tmp_path / "infrastructure_bottleneck"
    )

    reports = {
        "baseline-report.html": build_run_report(baseline, clock=_clock),
        "stressed-report.html": build_full_report(
            stressed, comparison_baseline=baseline, clock=_clock
        ),
        "comparison.html": build_comparison_report(baseline, stressed, clock=_clock),
        "under-offloading-diagnostics.html": build_diagnostics_report(under, clock=_clock),
        "infrastructure-bottleneck-diagnostics.html": build_diagnostics_report(
            bottleneck, clock=_clock
        ),
    }

    for name, report in reports.items():
        html = report_to_html(report)
        assert report_to_html(report) == html, f"{name} must be deterministic"
        assert "<script" not in html.lower()
        assert "http://" not in html.lower()
        assert "https://" not in html.lower()
        assert "@import" not in html.lower()
        assert "url(" not in html.lower()

        structure = _parse_structure(html)
        assert not structure.mismatches, f"{name}: {structure.mismatches}"
        assert not structure.stack, f"{name}: unclosed tags {structure.stack}"
        assert "top" in structure.ids
        assert "report-content" in structure.ids
        for fragment in structure.fragment_links:
            assert fragment in structure.ids, f"{name}: dangling anchor #{fragment}"

        assert '<a class="skip-link" href="#report-content">Skip to report content</a>' in html
        assert '<nav aria-label="Report sections">' in html
        expected_caption = (
            "Run comparison"
            if name in {"stressed-report.html", "comparison.html"}
            else "Run highlights"
        )
        assert (
            f'<div class="table-wrap" role="region" aria-label="{expected_caption} table"'
            ' tabindex="0">' in html
        )
        assert f"<table><caption>{expected_caption}</caption>" in html
        assert '<li class="command-item"><code>traffictwin ' in html
        assert f'<time datetime="{FIXED_TIME.isoformat()}">' in html


def test_comparison_highlights_preserve_column_semantics_and_missingness(tmp_path: Path) -> None:
    baseline = write_synthetic_bundle(preset_config("baseline"), tmp_path / "baseline")
    stressed = write_synthetic_bundle(
        preset_config("stressed_demand"), tmp_path / "stressed_demand"
    )
    report = build_comparison_report(baseline, stressed, clock=_clock)

    unavailable_claim = ReportClaimSnapshot(
        claim_id="claim-unavailable-latency",
        claim_kind=ReportClaimKind.METRIC_COMPARISON,
        artifact_key="task.latency.p99_ms",
        section="Metric Deltas",
        availability=ReportClaimAvailability.UNAVAILABLE,
        status="unavailable",
        value=None,
        unit="ms",
    )
    patched_claims = [
        unavailable_claim if item.artifact_key == "task.latency.p99_ms" else item
        for item in report.claim_snapshots
    ]
    report = report.model_copy(
        update={
            "claim_snapshots": patched_claims,
            "warnings": ["Baseline and variation differ in demand multiplier."],
        }
    )

    html = report_to_html(report)

    assert '<th scope="col" class="num col-baseline">Baseline</th>' in html
    assert '<th scope="col" class="num col-variation">Variation</th>' in html
    assert '<th scope="col" class="num col-change">Change</th>' in html
    assert 'class="num col-baseline is-unavailable">Unavailable</td>' in html
    assert 'class="warnings" role="region" aria-label="Report warnings"' in html
    assert (
        '<p class="warning"><strong>Warning</strong> '
        "<span>Baseline and variation differ in demand multiplier.</span></p>" in html
    )
    assert "P99 and P95 are the 99th and 95th percentiles." in html
    assert "Change is variation minus baseline. Rates use percentage points (pp)." in html


def test_annotations_render_distinctly_with_valid_anchors_and_escaping(tmp_path: Path) -> None:
    bundle = write_synthetic_bundle(preset_config("baseline"), tmp_path / "baseline")
    report = build_run_report(bundle, clock=_clock)
    target = next(
        item
        for item in report.annotation_targets
        if item.kind is AnalystAnnotationTargetKind.RESEARCH_REPORT
    )
    annotation = build_analyst_annotation(
        AnalystAnnotationRequest(
            target=target,
            author_label='Analyst <"A&B">',
            note="Check <img src=x onerror=alert(1)> & verify queue capacity.",
            decision_label=AnalystDecisionLabel.FOLLOW_UP,
        ),
        sequence=1,
        created_at=FIXED_TIME,
    )
    attached = attach_analyst_annotations(report, [annotation])
    html = report_to_html(attached)

    structure = _parse_structure(html)
    assert not structure.mismatches
    assert not structure.stack
    assert "annotations" in structure.ids
    assert "annotations" in structure.fragment_links
    assert 'class="analyst-annotations"' in html
    assert "<h2>Analyst Annotations — Non-computed</h2>" in html
    assert 'class="annotation-meta"' in html
    assert "<img " not in html
    assert "&lt;img src=x onerror=alert(1)&gt; &amp; verify queue capacity." in html
    assert "Analyst &lt;&quot;A&amp;B&quot;&gt;" in html


def test_html_sanitizer_escapes_all_report_fields() -> None:
    report = ResearchReport(
        report_id='id-<script>x</script>-"q"',
        title="Title <script>alert(1)</script> & Co",
        generated_at=FIXED_TIME,
        source_reference="bundles/<bad>&ref",
        synthetic=True,
        warnings=['Warn <img src=x onerror="pwn()">'],
        sections=[
            (
                "Heading <b>bold</b>",
                [
                    "Plain <em>text</em> & `<code>`",
                    "Odd backtick `<script>bad()</script>",
                    "`traffictwin compare <a&b> c`",
                ],
            ),
        ],
        claim_snapshots=[
            ReportClaimSnapshot(
                claim_id="claim-1",
                claim_kind=ReportClaimKind.METRIC_RESULT,
                artifact_key="infra.queue_length.max",
                section="Metrics",
                availability=ReportClaimAvailability.AVAILABLE,
                status="available",
                value=4,
                unit="<script>u</script>",
            )
        ],
    )

    html = report_to_html(report)
    structure = _parse_structure(html)

    assert not structure.mismatches
    assert not structure.stack
    assert "<script>" not in html
    assert "<img " not in html
    assert "<b>bold</b>" not in html
    assert "<em>text</em>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; Co" in html
    assert "&lt;script&gt;x&lt;/script&gt;-&quot;q&quot;" in html
    assert "bundles/&lt;bad&gt;&amp;ref" in html
    assert "Warn &lt;img src=x onerror=&quot;pwn()&quot;&gt;" in html
    assert "Heading &lt;b&gt;bold&lt;/b&gt;" in html
    assert "<code>&lt;code&gt;</code>" in html
    assert "Odd backtick `&lt;script&gt;bad()&lt;/script&gt;" in html
    assert (
        '<li class="command-item"><code>traffictwin compare &lt;a&amp;b&gt; c</code></li>' in html
    )
    assert "4 &lt;script&gt;u&lt;/script&gt;" in html


def test_report_css_preserves_publication_tokens_accessibility_and_print_rules() -> None:
    css_path = Path("src/traffictwin/reporting/report.css")
    css = css_path.read_text(encoding="utf-8")

    # Core palette tokens and typography
    for token in (
        "#f6f8fa",
        "#172b40",
        "#506276",
        "#d6dfe6",
        "#006b64",
        "#526b91",
        "font-variant-numeric: tabular-nums",
        "overflow-wrap: anywhere",
        "overflow-wrap: normal",
        "word-break: normal",
        "border-bottom: 2px dashed var(--baseline)",
    ):
        assert token in css

    # Accessibility, dark mode, responsive reflow, and print/PDF rules
    for media_or_rule in (
        "@media (prefers-color-scheme: dark)",
        "@media (prefers-contrast: more)",
        "@media (max-width: 780px)",
        "@media (max-width: 480px)",
        "@media print",
        "@page",
        ":focus-visible",
        ".table-wrap:focus-visible",
        ".skip-link",
        "break-after: avoid",
        "break-inside: avoid",
        "table-header-group",
    ):
        assert media_or_rule in css

    # Strictly offline, no remote assets or external fonts
    assert "http://" not in css.lower()
    assert "https://" not in css.lower()
    assert "@import" not in css.lower()
    assert "url(" not in css.lower()
