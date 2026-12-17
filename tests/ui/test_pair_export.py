"""Comparison export action: lazy, verified and refused for imported pairs."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bundles"


def _action(baseline: str, variation: str) -> None:
    from traffictwin.ui.components.pair_export import render_pair_export
    from traffictwin.ui.services import validate_bundle_for_ui

    render_pair_export(
        validate_bundle_for_ui(baseline), validate_bundle_for_ui(variation), key="cmp"
    )


def _app(baseline: Path, variation: Path) -> AppTest:
    return AppTest.from_function(
        _action, args=(str(baseline), str(variation)), default_timeout=60
    ).run()


def test_studio_pair_generates_only_on_request(tmp_path: Path) -> None:
    from traffictwin.synthetic.whatif_pair import (
        WhatIfPairRequest,
        WhatIfVariationOverrides,
        generate_whatif_pair,
    )

    receipt = generate_whatif_pair(
        WhatIfPairRequest(
            baseline_preset="baseline",
            pair_name="ui-export",
            variation_overrides=WhatIfVariationOverrides(congestion_multiplier=1.4),
        ),
        registry_path=tmp_path / "registry.sqlite",
        workspace_path=tmp_path,
    )
    assert receipt.baseline_bundle_path and receipt.variation_bundle_path
    app = _app(Path(receipt.baseline_bundle_path), Path(receipt.variation_bundle_path))
    assert not app.exception
    button = app.button(key="cmp_pair_export_prepare")
    assert not button.disabled and "cmp_pair_export" not in app.session_state
    button.click().run()
    assert not app.exception and not app.warning
    assert "cmp_pair_export" in app.session_state
    assert any("Verified synthetic pair" in c.value for c in app.caption)


def test_imported_pair_cannot_be_exported() -> None:
    app = _app(FIXTURES / "baseline_valid", FIXTURES / "variation_valid")
    assert not app.exception
    assert app.button(key="cmp_pair_export_prepare").disabled
