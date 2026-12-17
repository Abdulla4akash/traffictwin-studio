"""Portable, canonical SUMO playback snapshots. All inputs stay in memory."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import cast

from traffictwin.integration.sumo import SumoSummaryStep, SumoTripObservation
from traffictwin.integration.sumo.adapter import SumoResultsAdapter
from traffictwin.integration.sumo_recording import (
    MAX_BYTES,
    MAX_OBSERVATIONS,
    Recording,
    _id,
    _xml,
    read_recording,
)
from traffictwin.validation.report import ValidationReport

MAX_PROJECT_MIB = 43
_INVALID = "Invalid or damaged SUMO project. Choose an original version 1 download."


class _MemoryXML(BytesIO):
    """Support the adapter's independent declaration scan and ElementTree read."""

    def open(self, mode: str) -> BytesIO:
        if mode != "rb":
            raise ValueError("Read-only XML.")
        return BytesIO(self.getvalue())


def _source(data: bytes, root: str, record: str) -> Path:
    tree = _xml(data, root)
    if not 0 < len(tree) <= MAX_OBSERVATIONS or (tree.text or "").strip():
        raise ValueError(f"Expected 1–50,000 {record} records.")
    for row in tree:
        if row.tag != record or len(row) or (row.text or "").strip() or (row.tail or "").strip():
            raise ValueError(f"Expected only flat {record} records.")
        if record == "tripinfo":
            _id(row, "id")
    # The path-annotated adapter uses only open('rb') and ElementTree.parse,
    # which accepts a binary stream. Never supply an uploaded filename.
    return cast(Path, _MemoryXML(data))


def _encode(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


def _decode(value: object) -> bytes:
    if not isinstance(value, str) or not 0 < len(value) <= 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError(_INVALID)
    return base64.b64decode(value, validate=True)


@dataclass(frozen=True)
class SumoProject:
    network: bytes
    positions: bytes
    recording: Recording
    summary: bytes | None
    tripinfo: bytes | None
    steps: dict[float, SumoSummaryStep]
    trips: dict[str, SumoTripObservation]

    @property
    def linked(self) -> bool:
        return self.summary is not None or self.tripinfo is not None

    def compatible_trip(self, vehicle: str, time_s: float) -> SumoTripObservation | None:
        """Filter exact IDs by known time bounds without inventing a missing arrival."""
        trip = self.trips.get(vehicle)
        if (
            trip is None
            or trip.departure_time_s is None
            or trip.departure_time_s > time_s
            or (trip.reported_arrival_time_s is not None and time_s > trip.reported_arrival_time_s)
        ):
            return None
        return trip

    def download(self, frame: int, vehicle: str | None) -> bytes:
        """Save the one-based cursor and exact active vehicle, including empty frames."""
        if type(frame) is not int or not 1 <= frame <= len(self.recording.frames):
            raise ValueError(_INVALID)
        current = self.recording.frames[frame - 1]
        if current.vehicles and vehicle not in {item.name for item in current.vehicles}:
            raise ValueError(_INVALID)
        if not current.vehicles and vehicle is not None:
            raise ValueError(_INVALID)
        payload = {
            "version": 1,
            "cartesian_metres": True,
            "same_run": self.linked,
            "frame": frame,
            "time_s": current.time_s,
            "vehicle": vehicle,
            "network": _encode(self.network),
            "positions": _encode(self.positions),
            "summary": _encode(self.summary),
            "tripinfo": _encode(self.tripinfo),
        }
        body = json.dumps(payload, separators=(",", ":")).encode("ascii")
        digest = hashlib.sha256(body).hexdigest().encode("ascii")
        return b'{"sha256":"' + digest + b'","project":' + body + b"}"


def create_project(
    network: bytes,
    positions: bytes,
    *,
    cartesian_metres: bool,
    summary: bytes | None = None,
    tripinfo: bytes | None = None,
    same_run: bool = False,
    recording: Recording | None = None,
) -> SumoProject:
    """Reuse the viewer's parsed pair only when both byte hashes agree."""
    if cartesian_metres is not True:
        raise ValueError("Confirm Cartesian coordinates in metres.")
    if same_run is not (summary is not None or tripinfo is not None):
        raise ValueError("Confirm that the attached outputs came from this run.")
    if recording is None:
        recording = read_recording(network, positions)
    elif (
        recording.network_sha256 != hashlib.sha256(network).hexdigest()
        or recording.positions_sha256 != hashlib.sha256(positions).hexdigest()
    ):
        raise ValueError(_INVALID)
    adapter = SumoResultsAdapter()
    report = ValidationReport()
    steps: list[SumoSummaryStep] = []
    trips: list[SumoTripObservation] = []
    try:
        if summary is not None:
            steps = adapter._parse_summary(
                _source(summary, "summary", "step"), "summary.xml", report
            )
        if tripinfo is not None:
            _, trips = adapter._parse_tripinfo(
                _source(tripinfo, "tripinfos", "tripinfo"), "tripinfo.xml", report
            )
        report.finalise()
        if not report.may_import:
            raise ValueError(_INVALID)
    except (ValueError, OverflowError) as exc:
        raise ValueError(
            "Check XML values, unique vehicle IDs and strictly increasing summary times."
        ) from exc
    return SumoProject(
        network,
        positions,
        recording,
        summary,
        tripinfo,
        {s.time_s: s for s in steps},
        {t.vehicle_id: t for t in trips},
    )


def open_project(data: bytes) -> tuple[SumoProject, int, str | None]:
    """Reparse original bytes and require byte-for-byte canonical reconstruction."""
    # Base64 and the recording ID alphabet contain no container delimiters.
    # Bound JSON object allocation and nesting before invoking the decoder.
    if (
        not 0 < len(data) <= MAX_PROJECT_MIB * 1024**2
        or data.count(b"{") != 2
        or b"[" in data
        or data.count(b",") != 10
        or b"\\" in data
    ):
        raise ValueError(_INVALID)
    try:
        fields = json.loads(data.decode("ascii"))["project"]
        project = create_project(
            _decode(fields["network"]),
            _decode(fields["positions"]),
            cartesian_metres=fields["cartesian_metres"],
            same_run=fields["same_run"],
            summary=None if fields["summary"] is None else _decode(fields["summary"]),
            tripinfo=None if fields["tripinfo"] is None else _decode(fields["tripinfo"]),
        )
        frame, vehicle = fields["frame"], fields["vehicle"]
        # Also rejects duplicate keys, extra metadata, altered times and hashes.
        if project.download(frame, vehicle) != data:
            raise ValueError(_INVALID)
        return project, frame, vehicle
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError(_INVALID) from exc
