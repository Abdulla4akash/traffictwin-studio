"""Static checks for the offline explorer page shell (demo.html and demo.css)."""

from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from traffictwin.demo.workspace import initialise_workspace
from traffictwin.release.deployment import _site_document, stage_synthetic_demo_site

RELEASE = Path(__file__).resolve().parents[2] / "src/traffictwin/release"
HTML = (RELEASE / "demo.html").read_text(encoding="utf-8")
CSS = (RELEASE / "demo.css").read_text(encoding="utf-8")
SCRIPT = (RELEASE / "demo.js").read_text(encoding="utf-8")


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.hrefs: list[str] = []
        self.tabindex: dict[str, str | None] = {}
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.append(str(values["id"]))
            self.tabindex[str(values["id"])] = values.get("tabindex")
        if tag == "a" and values.get("href"):
            self.hrefs.append(str(values["href"]))

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def _page(html: str = HTML) -> _Page:
    page = _Page()
    page.feed(html)
    return page


def test_every_element_the_script_reads_exists_once() -> None:
    page = _page()
    counts = Counter(page.ids)
    assert not [name for name, n in counts.items() if n > 1]
    wanted = set(re.findall(r"byId\(\"([\w-]+)\"\)", SCRIPT))
    assert wanted, "expected the explorer script to look up elements by id"
    assert sorted(wanted - set(counts)) == []
    # Shared links focus and scroll to the panel named by the first fragment part.
    for section in ("compare", "replay", "task", "plan"):
        assert page.tabindex[section] == "-1", section
    assert {"workspace", "metrics", "chart", "share", "payload"} <= set(counts)


def test_in_page_links_resolve_and_only_the_repository_is_external() -> None:
    page = _page()
    ids = set(page.ids)
    internal = [href[1:] for href in page.hrefs if href.startswith("#")]
    assert internal and sorted(set(internal) - ids) == []
    # Every tool and record section offers a direct way back to the comparison.
    assert internal.count("workspace") >= 5
    external = [href for href in page.hrefs if "://" in href]
    assert external == ["https://github.com/Abdulla4akash/traffictwin-studio"]
    assert "src=" not in HTML and "@import" not in CSS and "url(" not in CSS


def test_labels_named_in_documentation_remain_visible() -> None:
    text = " ".join(" ".join(_page().text).split())
    for label in (
        "Synthetic-only demonstration",
        "Skip to comparison",
        "Run traces",
        "Share view",
        "Vehicle replay",
        "Share replay",
        "Jump to incident",
        "Follow vehicle",
        "Task timeline",
        "Share task",
        "Queue planner",
        "Share plan",
        "Changed inputs",
        "Report library",
        "Run locally",
        "Copy link",
        "File checksums",
    ):
        assert label in text, label


def test_styles_keep_script_geometry_and_theme_contract() -> None:
    root, dark = (block.split("}", 1)[0] for block in CSS.split(":root {")[1:3])
    for name in (
        "--bg",
        "--ink",
        "--soft",
        "--line",
        "--accent",
        "--panel",
        "--tint",
        "--base",
        "--var",
    ):
        assert f"{name}:" in root and f"{name}:" in dark, name
    assert "prefers-color-scheme:dark" in CSS
    assert re.search(r"#chart svg \{[^}]*height:208px", CSS)
    scrub = re.search(r"\.scrub \{display:block;padding:0 (\d+)px 0 (\d+)px\}", CSS)
    assert scrub, "the time slider must keep a fixed inset under the plot"
    # When the script declares its plot padding, the slider thumb (8px half
    # width) must sit over the first and last plotted samples.
    pad = re.search(r"const pad = \{left: (\d+), right: (\d+)", SCRIPT)
    if pad:
        assert int(scrub[2]) + 8 == int(pad[1]) and int(scrub[1]) + 8 == int(pad[2])
    assert ".stat .count" in CSS and ".stat strong" in CSS and ".stat p" in CSS
    # A sticky masthead must reserve the same space for anchors and focus.
    if "position:sticky" in CSS:
        assert "scroll-padding-top:var(--head-space)" in CSS
    # Native selects and long identifiers must not set the page width.
    assert re.search(r"\nselect \{[^}]*max-width:100%[^}]*min-width:0", CSS)
    assert "overflow-wrap:anywhere" in CSS
    assert ":focus-visible" in CSS


def test_staged_page_keeps_payload_safe_and_local_links_present(tmp_path: Path) -> None:
    html = _site_document([{"name": "</script><script>alert(1)</script>"}])
    assert "__TRAFFICTWIN_" not in html and "<script>alert" not in html
    workspace = tmp_path / "workspace"
    initialise_workspace(workspace)
    site = tmp_path / "site"
    stage_synthetic_demo_site(workspace, site)
    staged = (site / "index.html").read_text(encoding="utf-8")
    assert "#chart svg" in staged and ".tt-history" in staged
    local = {href for href in _page(staged).hrefs if "://" not in href and not href.startswith("#")}
    assert local and sorted(name for name in local if not (site / name).is_file()) == []


def _rule(selector: str) -> str:
    match = re.search(r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", CSS)
    assert match, selector
    return match[1]


def test_top_of_page_reaches_the_comparison_quickly() -> None:
    # The evidence strip is gone; its facts live once in Data and provenance.
    assert 'class="strip"' not in HTML and ".strip" not in CSS
    top, rest = HTML.split('id="compare"', 1)
    assert top.count("five precomputed synthetic variations") == 1
    assert "Synthetic-only demonstration" in top
    evidence = rest.split('id="evidence"', 1)[1].split("</section>", 1)[0]
    assert 'class="facts"' in evidence and 'href="site-manifest.json"' in evidence
    assert "no live feeds" in evidence and "not causes" in evidence
    assert 'href="site-manifest.json"' not in top
    # Links wrap into a utility row instead of scrolling or clipping sideways.
    nav = _rule("nav")
    assert "flex-wrap:wrap" in nav and "overflow" not in nav
    assert "scrollbar" not in CSS
    # Phones keep the trace title and Share view on one row, signals below.
    assert '"title share" "signals signals"' in CSS


def test_comparison_puts_inputs_beside_the_chart_and_measurements_below() -> None:
    assert '"trace about" "measures measures"' in CSS
    names = ("compare", "about-title", "see-all", "metrics")
    order = [HTML.index(f'id="{name}"') for name in names]
    assert order == sorted(order)
    # The caveat and the full-change link follow the inputs directly.
    about = HTML.split('id="about-title"', 1)[1].split("</section>", 1)[0]
    assert "do not establish cause" in about
    assert about.index("do not establish cause") < about.index('id="see-all"')
    assert "margin-top:auto" not in _rule(".about a")
    assert "Variation value, then" not in HTML
    assert "strong.unavailable" in CSS and "vs baseline" in CSS


def test_replay_plot_follows_the_theme_and_sticky_header_clears_targets() -> None:
    for selector in (".positions", "#incident-name,#vehicle-detail", "#plane text"):
        assert "#" not in _rule(selector).replace("var(--", ""), selector
    assert "g:hover rect" not in CSS and ".guide" not in CSS
    assert re.search(r"#plane svg \{[^}]*height:198px", CSS)
    assert 'class="plane-key"' in HTML
    sticky = CSS.split("position:sticky", 1)[0].rsplit("@media", 1)[1]
    space_match = re.search(r"--head-space:([\d.]+)rem", sticky)
    bar_match = re.search(r"min-height:([\d.]+)rem", _rule(".bar"))
    assert space_match is not None and bar_match is not None
    space = float(space_match[1])
    bar = float(bar_match[1])
    assert space >= bar + 1
