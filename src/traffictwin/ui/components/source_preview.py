"""Source-row preview components."""

from __future__ import annotations

import streamlit as st

from traffictwin.provenance.models import SourceRowPreview
from traffictwin.ui.components.badges import badge_markdown


def _source_columns(preview: SourceRowPreview) -> dict[str, object]:
    """Keep decoded fields as text and resolve units through the file declaration."""
    fields = dict.fromkeys(preview.raw_values)
    for row in preview.surrounding_rows:
        fields.update(dict.fromkeys(row.values))

    mapping = preview.conversions.get("column_map", {})
    units = preview.conversions.get("units", {})
    declarations: dict[str, list[str]] = {}
    if isinstance(mapping, dict) and isinstance(units, dict):
        for canonical in sorted(mapping.keys() | units.keys()):
            source = mapping.get(canonical, canonical)
            if isinstance(source, str):
                declarations.setdefault(source, []).append(canonical)

    config: dict[str, object] = {}
    for field in fields:
        targets = declarations.get(field, [])
        label = field
        help_text = None
        if len(targets) == 1 and isinstance(units, dict):
            unit = units.get(targets[0])
            if isinstance(unit, str) and unit.strip():
                unit_label = f"{field} ({unit})"
                if unit_label not in fields:
                    label = unit_label
                help_text = f"The manifest declares {unit} for {targets[0]}."
        elif len(targets) > 1:
            help_text = (
                "Multiple declared fields share this column. See Declared mapping and units."
            )
        config[field] = st.column_config.TextColumn(label, help=help_text)
    return config


def render_source_row_preview(preview: SourceRowPreview) -> None:
    """Render a safe, bounded source-row preview."""

    with st.container(border=True):
        st.markdown(f"**Source row** — `{preview.file}`, row {preview.row_number}")
        st.markdown(
            f"{badge_markdown(preview.status.value)} :gray-badge[{preview.inclusion_status}]"
        )
        st.caption(f"Canonical record type: {preview.canonical_record_type or 'Unavailable'}")
    if preview.warnings:
        st.warning("\n".join(preview.warnings))
    columns = _source_columns(preview)
    if preview.raw_values:
        st.markdown("**Requested raw row**")
        st.dataframe([preview.raw_values], width="stretch", hide_index=True, column_config=columns)
    if preview.surrounding_rows:
        st.markdown("**Surrounding rows**")
        row_key = "row_number"
        while row_key in columns:
            row_key = "_" + row_key
        st.dataframe(
            [{row_key: row.row_number, **row.values} for row in preview.surrounding_rows],
            width="stretch",
            hide_index=True,
            column_config={
                row_key: st.column_config.NumberColumn(
                    row_key if "Source row" in columns else "Source row",
                    format="%d",
                    help="Row position in the source file.",
                ),
                **columns,
            },
        )
    if columns:
        with st.expander("Advanced raw source mappings"):
            st.code(
                preview.model_dump_json(
                    include={"file", "row_number", "raw_values", "surrounding_rows"}, indent=2
                ),
                language="json",
            )
    if preview.canonical_values:
        with st.expander("Canonical mapping"):
            st.json(preview.canonical_values)
    if preview.conversions:
        with st.expander("Declared mapping and units"):
            st.json(preview.conversions)
    if preview.validation_findings:
        with st.expander("Validation findings for this row", expanded=True):
            st.dataframe(
                preview.validation_findings,
                width="stretch",
                hide_index=True,
                column_config={
                    "code": "Code",
                    "severity": "Severity",
                    "message": "Message",
                    "file": "Source file",
                    "row": st.column_config.NumberColumn("Source row", format="%d"),
                    "field": "Field",
                    "value": "Reported value",
                    "may_continue": st.column_config.CheckboxColumn("May continue"),
                    "affected_capabilities": st.column_config.ListColumn("Affected capabilities"),
                },
            )
