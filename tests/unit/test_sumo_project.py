"""Portable recording validation with hand-written inputs only."""

import hashlib
import json

import pytest

from tests.support.recording_pair import NETWORK, POSITIONS
from traffictwin.integration.sumo_project import create_project, open_project

STEP = b'<step time="2" running="8" meanSpeed="-1"/>'
TRIP = b'<tripinfo id="white" depart="1" arrival="3" duration="2"/>'
SUMMARY = b"<summary>" + STEP + b"</summary>"
TRIPS = b"<tripinfos>" + TRIP + b"</tripinfos>"


def test_round_trip() -> None:
    project = create_project(
        NETWORK, POSITIONS, cartesian_metres=True, summary=SUMMARY, tripinfo=TRIPS, same_run=True
    )
    data = project.download(2, "white")
    restored, frame, vehicle = open_project(data)
    assert (restored, frame, vehicle) == (project, 2, "white")
    assert restored.steps[2].running == 8 and restored.steps[2].mean_speed_mps is None
    assert restored.trips["white"].reported_duration_s == 2
    assert restored.download(frame, vehicle) == data
    assert open_project(project.download(4, None)) == (project, 4, None)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("frame", True),
        ("frame", 0),
        ("frame", 5),
        ("vehicle", None),
        ("vehicle", "other"),
        ("time_s", 2.01),
        ("version", 2),
        ("path", "network.xml"),
        ("same_run", True),
        ("cartesian_metres", False),
        ("positions", "??"),
        ("network", "AA=="),
    ],
)
def test_rehashed_invalid_metadata(key: str, value: object) -> None:
    data = create_project(NETWORK, POSITIONS, cartesian_metres=True).download(2, "white")
    obj = json.loads(data)
    obj["project"][key] = value
    obj["sha256"] = hashlib.sha256(
        json.dumps(obj["project"], separators=(",", ":")).encode()
    ).hexdigest()
    with pytest.raises(ValueError):
        open_project(json.dumps(obj, separators=(",", ":")).encode())


def test_corrupt_and_excessive_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    data = create_project(NETWORK, POSITIONS, cartesian_metres=True).download(2, "white")
    for bad in (
        data[:-1],
        data.replace(b"white", b"blue"),
        data.replace(b'"frame":', b'"frame":2,"frame":'),
        b"[" * 5000,
    ):
        with pytest.raises(ValueError):
            open_project(bad)
    monkeypatch.setattr("traffictwin.integration.sumo_project.MAX_PROJECT_MIB", 0)
    with pytest.raises(ValueError):
        open_project(data)


@pytest.mark.parametrize(
    ("summary", "trips"),
    [
        (SUMMARY.replace(STEP, STEP * 2), None),
        (None, TRIPS.replace(TRIP, TRIP * 2)),
        (b"<!DOCTYPE summary>" + SUMMARY, None),
        (SUMMARY.replace(STEP, b"<other/>"), None),
        (None, TRIPS.replace(b'duration="2"', b'duration="3"')),
        (SUMMARY.replace(b'running="8"', b'running="-2"'), None),
    ],
)
def test_invalid_outputs(summary: bytes | None, trips: bytes | None) -> None:
    with pytest.raises(ValueError):
        create_project(
            NETWORK,
            POSITIONS,
            cartesian_metres=True,
            summary=summary,
            tripinfo=trips,
            same_run=True,
        )


def test_confirmations() -> None:
    with pytest.raises(ValueError):
        create_project(NETWORK, POSITIONS, cartesian_metres=False)
    with pytest.raises(ValueError):
        create_project(NETWORK, POSITIONS, cartesian_metres=True, summary=SUMMARY)


def test_exact_vehicle_and_known_time_bounds() -> None:
    project = create_project(
        NETWORK, POSITIONS, cartesian_metres=True, tripinfo=TRIPS, same_run=True
    )
    assert project.compatible_trip("white", 2) == project.trips["white"]
    assert project.compatible_trip("White", 2) is None
    assert project.compatible_trip("white", 0.5) is None
    assert project.compatible_trip("white", 3.75) is None
