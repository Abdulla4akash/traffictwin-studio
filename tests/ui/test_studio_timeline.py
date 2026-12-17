"""Check the shared task timeline markup and modeled execution scales."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

from traffictwin.rendering.task_timeline import TraceCard, TraceEntry, card_html
from traffictwin.synthetic.queue_lab import Execution
from traffictwin.ui.components.queue_lab import _stages

ROOT = Path(__file__).resolve().parents[2]
CSS = (ROOT / "src/traffictwin/rendering/task_timeline.css").read_text(encoding="utf-8")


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


def test_timeline_has_legible_defaults_and_keyboard_focus() -> None:
    for token in (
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


def _example_execution(*, rejected: bool = False, full_scale: bool = False) -> Execution:
    """The same 200 ms deadline with different admission and service outcomes."""
    return Execution(
        task="example",
        path="rsu",
        offered_us=0,
        due_us=200_000,
        uploaded_us=20_000,
        waiting_ahead=None,
        admitted=not rejected,
        started_us=None if rejected else 50_000,
        computed_us=None if rejected else (180_000 if full_scale else 150_000),
        available_us=None if rejected else (200_000 if full_scale else 170_000),
        on_time=not rejected,
    )


def _render_stages(
    base: Execution, alternative: Execution
) -> tuple[str, list[str], list[dict[str, str]]]:
    """Capture exactly what the Streamlit presentation layer receives."""
    with patch("traffictwin.ui.components.queue_lab.st") as ui:
        _stages(base, alternative)
        ui.html.assert_called_once()
        ui.dataframe.assert_called_once()
        body: str = ui.html.call_args.args[0]
        rows: list[dict[str, str]] = ui.dataframe.call_args.args[0]
        captions = [str(call.args[0]) for call in ui.caption.call_args_list]
        return body, captions, rows


def test_queue_stage_bars_share_one_labelled_scale() -> None:
    from traffictwin.ui.components.queue_lab import _ms

    base = _example_execution()
    alternative = _example_execution()
    body, captions, rows = _render_stages(base, alternative)
    for label in ("Upload", "Wait", "Compute", "Return"):
        assert label in body
    assert body.count("<i ") == 8
    assert "{ticks}" not in body
    assert "0 ms" in body
    assert f"{_ms(200_000)} ms" in body
    axis_rows = re.findall(r"<small[^>]*>(.*?)</small>", body, re.DOTALL)
    assert len(axis_rows) == 2
    for row in axis_rows:
        assert len(re.findall(r"<span", row)) == 2
    assert any("common scale" in text for text in captions)
    assert any("dashed" in text for text in captions)
    assert rows[0]["Upload"] == _ms(20_000)
    assert rows[0]["Wait"] == _ms(30_000)
    assert rows[0]["Compute"] == _ms(100_000)
    assert rows[0]["Return"] == _ms(20_000)
    assert rows[0]["Total"] == _ms(170_000)


def test_queue_stage_colors_share_single_source() -> None:
    body, _captions, _frames = _render_stages(_example_execution(), _example_execution())
    style = body.split("</style>", 1)[0]
    for index in range(4):
        assert re.search(
            rf"\.st{index}[^{{}}]*\.sw{index}:before\s*\{{[^}}]*background:",
            style,
        ), f"stage {index} bar and swatch must share one rule"
    assert "prefers-color-scheme:dark" in style
    assert "dashed var(--tt-due)" in style
    for tag in re.findall(r"<span class=\"sw\d\"[^>]*>", body):
        assert "#" not in tag
    for tag in re.findall(r"<i [^>]*>", body):
        assert "#" not in tag


def test_queue_stages_rejected_and_full_scale_deadline() -> None:
    from traffictwin.ui.components.queue_lab import _ms

    rejected = _example_execution(rejected=True)
    normal = _example_execution()
    body, captions, rows = _render_stages(rejected, normal)
    assert any("rejected" in text.lower() for text in captions)
    assert rows[0]["Total"] == "—"
    assert rows[0]["Wait"] == "—"
    full = _example_execution(full_scale=True)
    full_body, _full_captions, _full_frames = _render_stages(full, full)
    assert "clamp(" in full_body and "100.00000000%" in full_body
    assert f"{_ms(200_000)} ms" in full_body
