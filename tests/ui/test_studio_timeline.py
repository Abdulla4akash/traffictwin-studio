"""Studio timeline presentation checks: shared stylesheet stays compatible and calm."""

from __future__ import annotations

from pathlib import Path

from traffictwin.rendering.task_timeline import TraceCard, TraceEntry, card_html

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "src/traffictwin/rendering/task_timeline.css").read_text(encoding="utf-8")
LAB = (ROOT / "src/traffictwin/ui/components/queue_lab.py").read_text(encoding="utf-8")


def test_shared_stylesheet_keeps_demo_contract() -> None:
    for selector in (
        ".tt-history",
        ".tt-history > ol > li",
        ".tt-arrival",
        ".tt-completion",
        ".tt-deadline",
        ".tt-queue",
        "@container (width < 39rem)",
        "@container (width < 21rem)",
    ):
        assert selector in CSS


def test_stylesheet_uses_studio_palette_and_accessible_defaults() -> None:
    for token in (
        "#f6f8fa",
        "#172b40",
        "#506276",
        "#d6dfe6",
        "#006b64",
        "#526b91",
        "tabular-nums",
        "prefers-color-scheme:dark",
        ":focus-visible",
        "system-ui",
    ):
        assert token in CSS
    for banned in ("linear-gradient", "radial-gradient", "text-shadow", "animation"):
        assert banned not in CSS


def test_card_html_keeps_structure_and_escapes() -> None:
    card = TraceCard(
        title='<img src="x">',
        outcome="Late",
        entries=(
            TraceEntry("1 s", "arrival", "Task arrived", "T1 · detail"),
            TraceEntry("1.25 s", "deadline", "Deadline", "Arrival + 250 ms · calculated"),
        ),
        note="<b>raw</b>",
    )
    html = card_html(card)
    assert '<div class="tt-history" data-outcome="Late">' in html
    assert "<ol>" in html and 'class="tt-arrival"' in html and 'class="tt-deadline"' in html
    assert "<img" not in html and "<b>raw</b>" not in html


def test_queue_stage_bars_share_one_labelled_scale() -> None:
    assert "common scale" in LAB
    assert "dashed" in LAB
    for rainbow in ("#507dad", "#e3a13b", "#0d9e89", "#9a7ac3"):
        assert rainbow not in LAB
