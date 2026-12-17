"""Opt-in explorer for lanes with a high share of observed low-speed FCD samples."""

from __future__ import annotations

import hashlib
from collections.abc import Callable

import streamlit as st

from traffictwin.integration.sumo_hotspots import (
    EVIDENCE_LABEL,
    LIMITATIONS,
    MAX_THRESHOLD_MPS,
    Evidence,
    HotspotReport,
    HotspotSettings,
    find_hotspots,
    findings_csv,
    matches,
)
from traffictwin.integration.sumo_recording import MAX_OBSERVATIONS, Recording
from traffictwin.rendering.task_timeline import seconds

# Arguments: recording fingerprint, one-based frame number, vehicle name.
# Return False when the request no longer matches the loaded recording.
JumpHandler = Callable[[str, int, str], bool]

SHOWN = 10
_SOURCE = "_hs_source"
_CACHE = "_hs_cache"
_ERROR = "_hs_error"


def reset_hotspots() -> None:
    """Forget inputs, results and messages, for example when the source changes."""

    for key in list(st.session_state):
        if str(key).startswith(("hs_", "_hs_")):
            st.session_state.pop(key, None)


def _switch_source(recording: Recording) -> None:
    if st.session_state.get(_SOURCE) != recording.fingerprint:
        reset_hotspots()
        st.session_state[_SOURCE] = recording.fingerprint
    state = st.session_state
    first, last = recording.frames[0].time_s, recording.frames[-1].time_s
    state.setdefault("hs_start", float(first))
    state.setdefault("hs_end", float(last))
    state.setdefault("hs_threshold", 2.0)
    state.setdefault("hs_min", 3)


def _report(recording: Recording, settings: HotspotSettings) -> HotspotReport:
    cached = st.session_state.get(_CACHE)
    if (
        isinstance(cached, HotspotReport)
        and cached.fingerprint == recording.fingerprint
        and cached.settings == settings
    ):
        return cached
    report = find_hotspots(recording, settings)
    st.session_state[_CACHE] = report
    return report


def _jump(
    recording: Recording, report: HotspotReport, lane: str, ref: Evidence, on_jump: JumpHandler
) -> None:
    st.session_state.pop(_ERROR, None)
    if not matches(recording, report, lane, ref) or not on_jump(
        report.fingerprint, ref.frame_index + 1, ref.vehicle
    ):
        st.session_state[_ERROR] = "That sample no longer matches the loaded recording."


def _summary(report: HotspotReport) -> str:
    parts = [
        f"{report.frames:,} frames ({report.empty_frames:,} empty)",
        f"{report.samples:,} samples on {report.lanes_observed:,} lanes",
        f"{report.lanes_below_support:,} lanes below the minimum",
        f"{report.lanes_without_slow:,} lanes without slow samples",
    ]
    if report.missing_speed:
        parts.append(f"{report.missing_speed:,} samples without a valid speed excluded")
    if report.unknown_lane:
        parts.append(f"{report.unknown_lane:,} samples on unknown lanes excluded")
    return " · ".join(parts)


def _rows(report: HotspotReport) -> list[dict[str, object]]:
    return [
        {
            "Rank": rank,
            "Lane": f.lane,
            "Slow / samples": f"{f.slow_samples:,} / {f.samples:,}",
            "Slow share (%)": round(100 * f.slow_share, 1),
            "Mean speed (m/s)": round(f.mean_speed_mps, 2),
            "Frames with slow": f.slow_frames,
            "First slow (s)": f.first_slow_s,
            "Last slow (s)": f.last_slow_s,
        }
        for rank, f in enumerate(report.findings[:SHOWN], 1)
    ]


def render_hotspots(recording: Recording, on_jump: JumpHandler) -> None:
    """Render nothing heavy until the user opts in; never alter the recording."""

    if not recording.frames:
        return
    _switch_source(recording)
    if not st.toggle(
        "Find low-speed lanes",
        key="hs_open",
        help="Rank lanes by the share of recorded vehicle samples below a speed.",
    ):
        return
    first, last = float(recording.frames[0].time_s), float(recording.frames[-1].time_s)
    with st.container(border=True):
        st.markdown("**Observed low-speed lanes**")
        st.caption(LIMITATIONS)
        c1, c2, c3, c4 = st.columns(4)
        start = c1.number_input("From (s)", first, last, key="hs_start", format="%g")
        end = c2.number_input("To (s)", first, last, key="hs_end", format="%g")
        threshold = c3.number_input(
            "Slow below (m/s)",
            0.1,
            MAX_THRESHOLD_MPS,
            key="hs_threshold",
            step=0.5,
            format="%.1f",
            help="Recorded SUMO speed in metres per second. 1 m/s = 3.6 km/h.",
        )
        minimum = c4.number_input(
            "Minimum samples",
            1,
            MAX_OBSERVATIONS,
            key="hs_min",
            help="Lanes with fewer valid samples in the window are not ranked.",
        )
        try:
            settings = HotspotSettings(float(start), float(end), float(threshold), int(minimum))
        except ValueError as exc:
            st.warning(str(exc))
            return
        report = _report(recording, settings)
        st.caption(
            f"Slow means a recorded speed below {settings.threshold_mps:g} m/s "
            f"({settings.threshold_mps * 3.6:.1f} km/h). " + _summary(report)
        )
        if report.uneven_sampling:
            st.caption(
                f"Timesteps in this window are {report.min_gap_s:g} to {report.max_gap_s:g} s "
                "apart. Each sample counts once regardless of spacing."
            )
        if not report.findings:
            st.info("No lane in this window meets the minimum and has slow samples.")
            return
        st.dataframe(_rows(report), hide_index=True, width="stretch")
        if len(report.findings) > SHOWN:
            st.caption(
                f"Showing {SHOWN} of {len(report.findings):,} ranked lanes. "
                "The CSV contains all of them."
            )
        digest = hashlib.sha256(repr((report.fingerprint, settings)).encode()).hexdigest()[:16]
        shown = report.findings[:SHOWN]
        left, right = st.columns(2)
        pick = left.selectbox(
            "Finding",
            range(len(shown)),
            format_func=lambda i: f"{i + 1}. Lane {shown[i].lane}",
            key=f"hs_finding_{digest}",
        )
        finding = shown[int(pick)]
        refs = finding.evidence
        sample = right.selectbox(
            "Slow sample",
            range(len(refs)),
            format_func=lambda i: (
                f"{seconds(refs[i].time_s)} · {refs[i].vehicle} · {refs[i].speed_mps:g} m/s"
            ),
            key=f"hs_sample_{digest}_{int(pick)}",
            help=f"The earliest {len(refs)} of {finding.slow_samples:,} slow samples.",
        )
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.button(
                "Show on map",
                key="hs_jump",
                on_click=_jump,
                args=(recording, report, finding.lane, refs[int(sample)], on_jump),
                help="Pause playback and open the recorded frame with this vehicle selected.",
            )
            st.download_button(
                "Download ranked lanes (CSV)",
                data=findings_csv(report),
                file_name="sumo-low-speed-lanes.csv",
                mime="text/csv",
                key="hs_csv",
                icon=":material/download:",
                on_click="ignore",
                help=f"Labelled {EVIDENCE_LABEL} with the window, threshold and SHA-256 hashes.",
            )
        error = st.session_state.get(_ERROR)
        if error:
            st.warning(str(error))
