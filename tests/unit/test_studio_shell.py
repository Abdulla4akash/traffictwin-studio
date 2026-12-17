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
    assert ".scrub {display:block;padding:0 12px 0 35px}" in CSS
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
