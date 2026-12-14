"""Read-only lane and position pairing, independent of the SUMO results contract."""

from __future__ import annotations

import hashlib
import json

import pytest

from tests.support.recording_pair import NETWORK, POSITIONS
from traffictwin.integration.sumo_recording import MAX_BYTES, read_recording
from traffictwin.synthetic.queue_lab import BurstSettings, QueueSettings, compare_burst
from traffictwin.synthetic.queue_receipt import verify_comparison
from traffictwin.ui.components.sumo_recording import map_figure


def test_exact_frames_positions_shapes_and_empty_frames() -> None:
    rec = read_recording(NETWORK, POSITIONS)
    assert rec.network_sha256 == hashlib.sha256(NETWORK).hexdigest()
    assert rec.positions_sha256 == hashlib.sha256(POSITIONS).hexdigest()
    assert rec.fingerprint != read_recording(NETWORK + b" ", POSITIONS).fingerprint
    assert rec.fingerprint != read_recording(NETWORK, POSITIONS + b" ").fingerprint
    assert [f.time_s for f in rec.frames] == [0.5, 2, 3.75, 5]
    assert rec.busiest == 1 and rec.frames[-1].vehicles == ()
    assert rec.lanes[0].xy(195) == (50, 45)
    assert rec.lanes[0].xy(400) == (-50, -50)
    frame = rec.frames[1]
    assert [v.name for v in frame.vehicles] == ["blue", "gold", "red", "white"]
    assert frame.vehicles[2].speed_mps == 14
    chart = map_figure(rec, frame, "gold")
    lanes, vehicles = chart.data
    assert not lanes.connectgaps and lanes.x[5] is None
    assert chart.layout.yaxis.scaleanchor == "x"
    assert list(vehicles.x) == [26, 50, 10, -50]
    assert list(vehicles.marker.size) == [13, 19, 13, 13]
    assert list(vehicles.customdata[1]) == ["gold", "L0", 8]
    assert len(map_figure(rec, rec.frames[-1], None).data) == 1
    # SUMO can declare lane lengths different from the geometry of a polyline.
    scaled = read_recording(
        NETWORK.replace(b'length="100"', b'length="200"'),
        POSITIONS.replace(b'pos="60"', b'pos="120"').replace(b'pos="80"', b'pos="160"'),
    )
    assert scaled.lanes[1].xy(120) == (10, 0)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b'lane="L1"', b'lane="other"'),
        (b'x="10"', b'x="11.5e9999"'),
        (b'x="10"', b'x="15"'),
        (b'y="0"', b'y="nan"'),
        (b'pos="80"', b'pos="101"'),
        (b'speed="8"', b'speed="-8"'),
        (b'time="2"', b'time="0.5"'),
        (b'time="2"', b'time="0"'),
        (b'id="gold"', b'id="blue"'),
        (b'id="gold"', b'id="&lt;b&gt;"'),
        (b'id="gold"', b'other="abc"'),
        (b"<vehicle", b"<person"),
        (b"</timestep>", b"<person/></timestep>"),
        (b"</fcd-export>", b""),
    ],
)
def test_bad_observations_never_leave_a_partial_recording(old: bytes, new: bytes) -> None:
    assert old in POSITIONS
    with pytest.raises(ValueError):
        read_recording(NETWORK, POSITIONS.replace(old, new))


def test_bounded_xml_and_unsupported_networks() -> None:
    for bad in (
        b"",
        b" " * (MAX_BYTES + 1),
        b"<!DOCTYPE net>" + NETWORK,
        b"<net>" + b"<x>" * 17 + b"</x>" * 17 + b"</net>",
        b"<other/>",
        b"<net/>",
        NETWORK.replace(b'length="400"', b'length="0"'),
        NETWORK.replace(b"L1", b"L0"),
        NETWORK.replace(b"-50,0 0,0 50,0", b"-50,0 -50,0"),
        NETWORK.replace(b"-50,0 0,0 50,0", b"-50,0,0 0,0 50,0"),
    ):
        with pytest.raises(ValueError):
            read_recording(bad, POSITIONS)
    with pytest.raises(ValueError, match="no vehicle"):
        read_recording(NETWORK, b'<fcd-export><timestep time="0"/></fcd-export>')
    with pytest.raises(ValueError, match="2,000 vehicles"):
        read_recording(
            NETWORK,
            b'<fcd-export><timestep time="0">' + b"<vehicle/>" * 2001 + b"</timestep></fcd-export>",
        )


def test_frame_burst_is_explicit_matched_and_reproducible() -> None:
    rec = read_recording(NETWORK, POSITIONS)
    cfg = QueueSettings(pace=1)
    work = BurstSettings()
    report = compare_burst(rec, rec.busiest, work, cfg)
    assert len(report.plans) == 6
    assert report.start == 0 and report.excluded == 0 and report.lowest_cost == 2
    assert len(report.workload) == 4
    assert report.plans[0].successes[0] == 1
    assert report.plans[1].successes == (4,) * 5
    assert report.plans[2].successes[0] == 3
    assert [e.status for e in report.replay(0)] == ["On time", "Late", "Late", "Rejected"]
    assert report.replay(0)[1].stages() == (40_000, 83_334, 83_334, 10_000)
    assert report.replay(2)[1].stages() == (40_000, 41_667, 41_667, 10_000)
    receipt = json.loads(report.export(2, 4, focus=1))
    assert receipt["source_kind"] == "hypothetical_frame_burst"
    assert receipt["source_run"] is None and receipt["source_fingerprint"] == rec.fingerprint
    assert receipt["frame"] == {
        "network_sha256": rec.network_sha256,
        "positions_sha256": rec.positions_sha256,
        "frame_number": 2,
        "time_s": 2,
    }
    assert receipt["focus_task"] == "burst-gold"
    assert receipt["selected_work_cycles"][1] == report.work_cycles(1, 4)
    assert all(e["offered_us"] == 0 for e in receipt["selected_schedule"])
    assert receipt["scored_offers"] == 4
    assert "shape" not in report.export(2)
    assert report.export(2) == compare_burst(rec, rec.busiest, work, cfg).export(2)
    doc = report.export(2, 4, focus=1).encode()
    assert verify_comparison(rec, doc).report == report
    with pytest.raises(ValueError, match="fingerprint"):
        verify_comparison(read_recording(NETWORK + b" ", POSITIONS), doc)
    with pytest.raises(ValueError, match="differs"):
        verify_comparison(rec, doc.replace(b'"vehicle": "red"', b'"vehicle": "green"'))
    with pytest.raises(ValueError, match="selection"):
        verify_comparison(rec, doc.replace(b'"frame_number": 2', b'"frame_number": 4'))
    for invalid in (-1, 3, 4):
        with pytest.raises(ValueError):
            compare_burst(rec, invalid, work, cfg)
    with pytest.raises(ValueError):
        compare_burst(rec, 1, work, QueueSettings())
    with pytest.raises(ValueError):
        report.work_cycles(-1, 3)
