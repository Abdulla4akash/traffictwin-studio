"""Session-only project controls and exact SUMO output lookups."""

from __future__ import annotations

import hashlib

import streamlit as st

from traffictwin.integration.sumo_project import SumoProject, create_project
from traffictwin.integration.sumo_recording import MAX_MIB, Recording

PROJECT = "_fcd_project"


def attach_outputs(network: bytes, positions: bytes, recording: Recording) -> None:
    with st.expander("Link same-run outputs (optional)"):
        st.caption("Flat SUMO XML · 8 MiB and 50,000 records per file. Confirm to include.")
        left, right = st.columns(2)
        summary = left.file_uploader(
            "summary.xml", type=["xml"], key="fcd_summary", max_upload_size=MAX_MIB
        )
        trips = right.file_uploader(
            "tripinfo.xml", type=["xml"], key="fcd_tripinfo", max_upload_size=MAX_MIB
        )
        steps = summary.getvalue() if summary is not None else None
        rows = trips.getvalue() if trips is not None else None
        if steps is not None or rows is not None:
            hashes = "_".join(
                hashlib.sha256(d).hexdigest() if d is not None else "-" for d in (steps, rows)
            )
            if not st.checkbox(
                "I confirm these outputs came from the same run as this recording.",
                key=f"fcd_same_{recording.fingerprint}_{hashes}",
            ):
                steps = rows = None
        current = st.session_state.get(PROJECT)
        if (
            isinstance(current, SumoProject)
            and current.recording is recording
            and current.summary == steps
            and current.tripinfo == rows
        ):
            return
        try:
            project = create_project(
                network,
                positions,
                recording=recording,
                cartesian_metres=True,
                summary=steps,
                tripinfo=rows,
                same_run=steps is not None or rows is not None,
            )
        except ValueError as exc:
            st.error(str(exc))
            st.caption("Both optional outputs are excluded from playback and download.")
            project = create_project(network, positions, recording=recording, cartesian_metres=True)
        st.session_state[PROJECT] = project


def _results(project: SumoProject, time_s: float, vehicle: str | None) -> None:
    st.caption("Same run confirmed by user · SUMO simulation outputs · exact matches only")
    left, right = st.columns(2)
    with left:
        st.markdown("**Vehicle trip**")
        if project.tripinfo is None:
            st.caption("No tripinfo linked.")
        elif vehicle is None:
            st.caption("No active vehicle.")
        elif vehicle not in project.trips:
            st.caption("No exact vehicle ID match.")
        elif (trip := project.compatible_trip(vehicle, time_s)) is None:
            st.caption("Exact vehicle ID, but the reported trip times exclude this frame.")
        else:
            st.text(f"Exact vehicle ID · {vehicle} · {trip.status.value}")
            arrival = trip.reported_arrival_time_s
            st.text(
                f"Departed {trip.departure_time_s} s · "
                + ("Arrival unavailable" if arrival is None else f"Reported arrival {arrival} s")
            )
            st.text(f"Reported duration {trip.reported_duration_s} s")
            if trip.status.value != "completed":
                st.caption("Elapsed time only. Trip completion is unconfirmed.")
    with right:
        st.markdown("**Network summary**")
        if project.summary is None:
            st.caption("No summary linked.")
        elif (step := project.steps.get(time_s)) is None:
            st.caption(f"No exact summary time match at {time_s} s.")
        else:
            st.text(f"Exact time · {time_s} s · {step.running:,} running")
            if step.waiting is not None:
                st.text(f"{step.waiting:,} waiting")
            if step.mean_speed_mps is not None:
                st.text(f"Mean speed {step.mean_speed_mps} m/s")


def render_project(recording: Recording, number: int, selected: str | None) -> None:
    """Render the paused one-based cursor without changing the player's API."""
    project = st.session_state.get(PROJECT)
    if not isinstance(project, SumoProject) or project.recording is not recording:
        return
    if project.linked:
        _results(project, recording.frames[number - 1].time_s, selected)
    with st.expander("Save playback project"):
        files = ["network", "vehicle positions"]
        if project.summary is not None:
            files.append("summary")
        if project.tripinfo is not None:
            files.append("tripinfo")
        st.caption(
            "One unencrypted JSON download includes raw XML ("
            + ", ".join(files)
            + "), identifiers, coordinates, confirmations, current frame, time and vehicle. "
            "Keep it private. No registry entry or server file is saved."
        )
        if st.checkbox("Prepare local download", key="fcd_prepare"):
            st.download_button(
                f"Download project · frame {number}",
                project.download(number, selected),
                file_name="sumo-project.json",
                mime="application/json",
                key="fcd_download",
                on_click="ignore",
            )
