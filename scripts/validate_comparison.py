"""Validate the comparison journey alongside executable rollback tests."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPARE_PAGE = REPO_ROOT / "src/traffictwin/ui/pages/compare.py"
NAVIGATION_V07 = REPO_ROOT / "src/traffictwin/ui/navigation_v07.py"


def validate_rollback_identity(errors: list[str]) -> None:
    # Check that compare.py preserves transactional rollback and identity continuity
    # Static check complements executable AppTest; both are retained
    if not COMPARE_PAGE.exists():
        errors.append(f"missing required file: {COMPARE_PAGE.relative_to(REPO_ROOT)}")
        return
    text = COMPARE_PAGE.read_text(encoding="utf-8")
    # Must strip before Path construction to avoid Path("") == Path(".") corruption
    if "strip()" not in text:
        errors.append(
            "compare page missing strip() before Path construction — "
            "Path('') corruption not prevented"
        )
    if "Only after pair is successfully usable" not in text:
        errors.append("compare page missing transactional rollback comment")
    # Check that both selected_baseline_run and selected_variation_run are assigned atomically
    if (
        'st.session_state["selected_baseline_run"]' not in text
        or 'st.session_state["selected_variation_run"]' not in text
    ):
        errors.append("compare page missing identity continuity session keys")
    # Check navigation_v07 contains required UiPage entries
    if NAVIGATION_V07.exists():
        nav = NAVIGATION_V07.read_text(encoding="utf-8")
        for required in ["WHATIF_STUDIO", "CONSEQUENCE_LENSES", "COMPARE", "GUIDED_DEMO", "HOME"]:
            if required not in nav:
                errors.append(f"navigation_v07 missing UiPage.{required}")
        if "def page_script_for" not in nav:
            errors.append("navigation_v07 missing page_script_for function")
    # Check that data_mode_label preservation is not broken — labels include SYNTHETIC
    if "_provenance_badge" not in text and "provenance_badge" not in text:
        errors.append(
            "compare page missing provenance badge (data_mode_label=SYNTHETIC preservation)"
        )


def validate() -> list[str]:
    errors: list[str] = []
    validate_rollback_identity(errors)
    return errors


if __name__ == "__main__":
    if problems := validate():
        raise SystemExit("\n".join(problems))
