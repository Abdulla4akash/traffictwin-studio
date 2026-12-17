"""Single-pair interactive export: positive and refusal paths."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.release.interactive_pair import (
    InteractivePairExport,
    PairExportError,
    PairSelection,
    _fill,
    _finite,
    _script_json,
    build_interactive_pair,
    render_pair_document,
)
from traffictwin.synthetic.whatif_pair import (
    WhatIfPairRequest,
    WhatIfVariationOverrides,
    generate_whatif_pair,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bundles"


def _pair(ws: Path, name: str, multiplier: float = 1.6) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    receipt = generate_whatif_pair(
        WhatIfPairRequest(
            baseline_preset="baseline",
            pair_name=name,
            variation_overrides=WhatIfVariationOverrides(
                congestion_multiplier=multiplier, incident_enabled=True
            ),
        ),
        registry_path=ws / "registry.sqlite",
        workspace_path=ws,
    )
    assert receipt.baseline_bundle_path is not None
    return Path(receipt.baseline_bundle_path).parent


def _fp(path: Path) -> str | None:
    return validate_bundle(path).fingerprint


def _build(root: Path, selection: PairSelection | None = None) -> InteractivePairExport:
    b, v = root / "baseline", root / "variation"
    return build_interactive_pair(
        b, v, baseline_fingerprint=_fp(b), variation_fingerprint=_fp(v), selection=selection
    )


def _data(document: bytes) -> dict:  # type: ignore[type-arg]
    text = document.decode("utf-8")
    match = re.search(r'<script id="pair-data" type="application/json">(.*?)</script>', text, re.S)
    assert match
    return json.loads(match.group(1))  # type: ignore[no-any-return]


@pytest.fixture(scope="module")
def pair_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _pair(tmp_path_factory.mktemp("ws") / "w", "export-pair")


def test_verified_pair_exports_offline_deterministic_document(pair_root: Path) -> None:
    first = _build(pair_root)
    again = _build(pair_root)
    assert first.document == again.document and first.sha256 == again.sha256
    assert first.file_name == f"{pair_root.name}-interactive.html"
    text = first.document.decode("utf-8")
    # Offline and private: strict CSP, no remote loads, no local paths.
    assert "default-src 'none'" in text and "script-src 'sha256-" in text
    assert not re.search(r"""(src|href)=["']?(https?:|//|file:)""", text)
    assert "fetch(" not in text and "XMLHttpRequest" not in text and "innerHTML" not in text
    assert str(pair_root) not in text and str(Path.home()) not in text
    data = _data(first.document)
    assert data["integrity"]["payload_sha256"] == first.payload_sha256
    assert data["pair"]["pair_id"] == pair_root.name
    assert "SYNTHETIC" in data["pair"]["evidence_labels"]
    assert {c["field"] for c in data["changed"]} >= {"congestion_multiplier"}
    for role in ("baseline", "variation"):
        run = data["runs"][role]
        assert run["fingerprint"] == _fp(pair_root / role)
        assert run["frames"] and run["tasks"] and run["tasks"][0]["card"]["entries"]
        assert run["planner"] is None or run["planner"]["plans"]
    assert data["metrics"] and all("delta" in m for m in data["metrics"])
    assert data["bounds"]["frame_times"] == sorted(data["bounds"]["frame_times"])


def test_selection_is_kept_only_when_it_matches_recorded_data(pair_root: Path) -> None:
    data = _data(_build(pair_root).document)
    t = data["bounds"]["frame_times"][1]
    task = data["runs"]["variation"]["tasks"][0]["id"]
    kept = _data(_build(pair_root, selection=PairSelection("Queue", t, task)).document)["selection"]
    assert kept["signal"] == "Queue" and kept["time"] == t and kept["task"] == task
    assert "variation" in kept["task_roles"] and not kept["notes"]
    dropped = _build(pair_root, selection=PairSelection("Nope", t + 0.123, "no-such-task"))
    sel = _data(dropped.document)["selection"]
    assert sel["time"] is None and sel["task"] is None and sel["signal"] != "Nope"
    assert len(dropped.notes) == 3


def test_refuses_non_studio_mixed_changed_and_unvalidated_sources(
    pair_root: Path, tmp_path: Path
) -> None:
    b, v = pair_root / "baseline", pair_root / "variation"
    with pytest.raises(PairExportError) as exc:
        build_interactive_pair(b, v, baseline_fingerprint=None, variation_fingerprint=_fp(v))
    assert exc.value.code == "unverified"
    with pytest.raises(PairExportError) as exc:
        build_interactive_pair(b, v, baseline_fingerprint="0" * 64, variation_fingerprint=_fp(v))
    assert exc.value.code == "changed_pair"
    imported_b, imported_v = FIXTURES / "baseline_valid", FIXTURES / "variation_valid"
    with pytest.raises(PairExportError) as exc:
        build_interactive_pair(
            imported_b,
            imported_v,
            baseline_fingerprint=_fp(imported_b),
            variation_fingerprint=_fp(imported_v),
        )
    assert exc.value.code == "not_whatif_pair"
    other = _pair(tmp_path / "other", "other-pair", 1.9)
    with pytest.raises(PairExportError) as exc:
        build_interactive_pair(
            b,
            other / "variation",
            baseline_fingerprint=_fp(b),
            variation_fingerprint=_fp(other / "variation"),
        )
    assert exc.value.code == "mixed_pair"


def test_refuses_tampered_or_forged_pairs(tmp_path: Path) -> None:
    root = _pair(tmp_path / "ws", "tamper-pair")
    # A forged pair: imported bundles placed in Studio layout with a copied receipt.
    forged = tmp_path / "ws2" / root.name
    forged.mkdir(parents=True)
    shutil.copy(root / "whatif_receipt.json", forged / "whatif_receipt.json")
    shutil.copytree(FIXTURES / "baseline_valid", forged / "baseline")
    shutil.copytree(FIXTURES / "variation_valid", forged / "variation")
    with pytest.raises(PairExportError) as exc:
        _build(forged)
    assert exc.value.code == "unverified"
    # Editing a recorded row after publication breaks the saved fingerprint.
    tasks = root / "variation" / "tasks.csv"
    tasks.write_text(tasks.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(PairExportError):
        _build(root)


def test_script_and_markup_are_inert_and_missingness_preserved() -> None:
    hostile = "</script><script>alert(1)</script><!-- "
    encoded = _script_json({"x": hostile})
    assert "<" not in encoded and ">" not in encoded and " " not in encoded
    assert json.loads(encoded)["x"] == hostile
    payload = {"pair": {"pair_id": "<b>x</b>"}, "x": hostile}
    document = render_pair_document(payload)
    assert "<b>x</b>" not in document and "alert(1)</script>" not in document
    assert _finite(float("nan")) is None and _finite(float("inf")) is None
    assert _finite(None) is None and _finite(0.0) == 0.0
    with pytest.raises(PairExportError):
        _fill("no markers here", {"__PAIR_DATA__": "x"})
