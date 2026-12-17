"""Focused regression tests for multi-frame hypothetical SUMO interval simulation."""

from __future__ import annotations

import json
import math

import pytest
from pydantic import ValidationError

from tests.support.recording_pair import NETWORK, POSITIONS
from traffictwin.integration.sumo_recording import Frame, Lane, Position, Recording, read_recording
from traffictwin.synthetic import sumo_interval
from traffictwin.synthetic.queue_lab import Execution, Offer, Plan, QueueSettings, run_queue
from traffictwin.synthetic.sumo_interval import (
    EVIDENCE_LABEL,
    MAX_TOTAL_REQUESTS,
    MODEL,
    HypotheticalRsu,
    IntervalSettings,
    assign_rsu,
    default_rsus,
    frame_bounds_for_times,
    select_frame_indices,
    simulate_interval,
)


def _make_recording(frames: tuple[Frame, ...]) -> Recording:
    lane = Lane("L0", 100.0, ((0.0, 0.0), (100.0, 0.0)), (0.0, 100.0))
    return Recording("a" * 64, "b" * 64, (lane,), frames)


def test_fifo_backlog_carries_continuously_across_frames_with_single_run_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Frame 1 at 0.000 s, Frame 2 at 0.015 s, Frame 3 at 0.018 s.
    # 1,000 bytes @ 1 Mbit/s => 8 ms upload; 20,000 cycles @ 1 Mcycles/s => 20 ms work; 1 ms return.
    # Frame 1 uploads at 8 ms, computes 8..28 ms, returns 29 ms (due 32 ms -> On time).
    # Frame 2 arrives at 15 ms, uploads at 23 ms while Frame 1 is in service (waiting_spaces=1),
    # computes 28..48 ms, returns 49 ms (due 47 ms -> Late).
    # Frame 3 arrives at 18 ms, uploads at 26 ms while Frame 1 is in service and Frame 2 waits
    # (queue full -> Rejected).
    rec = _make_recording(
        (
            Frame(0.0, (Position("v1", "L0", 0.0, 0.0, 0.0, 10.0),)),
            Frame(0.015, (Position("v2", "L0", 2.0, 0.0, 2.0, 10.0),)),
            Frame(0.018, (Position("v3", "L0", 4.0, 0.0, 4.0, 10.0),)),
        )
    )
    settings = IntervalSettings(
        start_frame=0,
        end_frame=2,
        sample_interval_s=0.0,
        size_bytes=1_000,
        cycles=20_000,
        deadline_ms=32,
        server_mcycles_s=1,
        waiting_spaces=1,
        uplink_mbps=1,
        return_ms=1,
        rsus=(HypotheticalRsu(rsu_id="rsu-1", x_m=0.0, y_m=0.0, radius_m=50.0),),
    )

    calls: list[tuple[tuple[Offer, ...], int, QueueSettings, Plan, int]] = []

    def spy_run(
        offers: tuple[Offer, ...],
        start: int,
        cfg: QueueSettings,
        plan: Plan,
        case: int,
    ) -> tuple[Execution, ...]:
        calls.append((offers, start, cfg, plan, case))
        return run_queue(offers, start, cfg, plan, case)

    monkeypatch.setattr(sumo_interval, "run_queue", spy_run)
    result = simulate_interval(rec, settings)

    # run_queue must be called ONCE per plan using its unchanged 5-positional-arg API and pace=1.
    assert len(calls) == 1
    offers_arg, start_arg, cfg_arg, plan_arg, case_arg = calls[0]
    assert isinstance(offers_arg, tuple) and len(offers_arg) == 3
    assert all(isinstance(o, Offer) for o in offers_arg)
    assert start_arg == 0
    assert isinstance(cfg_arg, QueueSettings) and cfg_arg.pace == 1
    assert plan_arg == Plan()
    assert case_arg == 0

    # Unique task IDs across frames.
    assert [o.task for o in result.offers] == [
        "interval-f1-v1",
        "interval-f2-v2",
        "interval-f3-v3",
    ]
    assert [o.status for o in result.outcomes] == ["On time", "Late", "Rejected"]
    assert result.executions[0].computed_us == 28_000
    assert result.executions[1].started_us == 28_000
    assert result.executions[1].computed_us == 48_000
    assert result.executions[2].admitted is False
    assert result.totals.on_time == 1
    assert result.totals.late == 1
    assert result.totals.rejected == 1
    assert result.totals.out_of_coverage == 0


def test_irregular_sampling_respects_timestamps_without_interpolation() -> None:
    rec = read_recording(NETWORK, POSITIONS)
    # Recorded timestamps in POSITIONS are: 0.5, 2.0, 3.75, 5.0 (gaps: 1.5, 1.75, 1.25).
    assert [f.time_s for f in rec.frames] == [0.5, 2.0, 3.75, 5.0]

    assert select_frame_indices(rec.frames, 0, 3, 0.0) == (0, 1, 2, 3)
    # Step 1.6 s: pick 0 (0.5); skip 1 (2.0, gap 1.5 < 1.6); pick 2 (3.75, gap 3.25 >= 1.6);
    # skip 3 (5.0, gap 1.25 < 1.6).
    assert select_frame_indices(rec.frames, 0, 3, 1.6) == (0, 2)
    # Step 1.5 s: pick 0 (0.5), pick 1 (2.0, exact 1.5), pick 2 (3.75, 1.75), skip 3 (5.0, 1.25).
    assert select_frame_indices(rec.frames, 0, 3, 1.5) == (0, 1, 2)
    # Exact Decimal boundary (0.1 + 0.2 == 0.3).
    decimal_frames = (Frame(0.0, ()), Frame(0.1, ()), Frame(0.3, ()), Frame(0.6, ()))
    assert select_frame_indices(decimal_frames, 0, 3, 0.3) == (0, 2, 3)

    # Time window resolution maps to actual recorded frames without inventing timestamps.
    assert frame_bounds_for_times(rec.frames, 1.0, 4.0) == (1, 2)
    with pytest.raises(ValueError, match="No recorded frames"):
        frame_bounds_for_times(rec.frames, 0.6, 1.9)


def test_deterministic_nearest_rsu_tie_breaking_and_out_of_coverage_counting() -> None:
    # rsu-b is listed before rsu-a to prove tie-breaking uses ascending rsu_id, not input order.
    rsu_b = HypotheticalRsu(rsu_id="rsu-b", x_m=10.0, y_m=0.0, radius_m=10.0)
    rsu_a = HypotheticalRsu(rsu_id="rsu-a", x_m=-10.0, y_m=0.0, radius_m=10.0)
    rsu_c = HypotheticalRsu(rsu_id="rsu-c", x_m=100.0, y_m=0.0, radius_m=5.0)
    rsus = (rsu_b, rsu_a, rsu_c)

    # Equidistant (10 m) from rsu-a and rsu-b -> ascending ID picks rsu-a.
    chosen, dist = assign_rsu(0.0, 0.0, rsus)
    assert chosen == "rsu-a" and dist == pytest.approx(10.0)

    # Closer to rsu-b (4 m vs 16 m).
    chosen, dist = assign_rsu(6.0, 0.0, rsus)
    assert chosen == "rsu-b" and dist == pytest.approx(4.0)

    # Exact radius boundary of rsu-c (5 m) -> covered.
    chosen, dist = assign_rsu(105.0, 0.0, rsus)
    assert chosen == "rsu-c" and dist == pytest.approx(5.0)

    # Out of range of all RSUs.
    assert assign_rsu(50.0, 50.0, rsus) == (None, None)

    rec = _make_recording(
        (
            Frame(
                1.0,
                (
                    Position("tie", "L0", 0.0, 0.0, 0.0, 5.0),
                    Position("far", "L0", 50.0, 50.0, 50.0, 5.0),
                    Position("near_b", "L0", 6.0, 0.0, 6.0, 5.0),
                ),
            ),
        )
    )
    settings = IntervalSettings(start_frame=0, end_frame=0, rsus=rsus)
    sim = simulate_interval(rec, settings)
    by_vehicle = {o.vehicle: o for o in sim.outcomes}
    assert by_vehicle["tie"].rsu_id == "rsu-a"
    assert by_vehicle["near_b"].rsu_id == "rsu-b"
    assert by_vehicle["far"].rsu_id is None
    assert by_vehicle["far"].status == "Out of coverage"
    assert by_vehicle["far"].execution is None
    assert sim.totals.observed_vehicles == 3
    assert sim.totals.covered_offers == 2
    assert sim.totals.out_of_coverage == 1
    rsu_map = {r.rsu_id: r for r in sim.rsus}
    assert rsu_map["rsu-a"].offered == 1
    assert rsu_map["rsu-b"].offered == 1
    assert rsu_map["rsu-c"].offered == 0


def test_missing_data_empty_frames_and_bounded_input_validation() -> None:
    rec = read_recording(NETWORK, POSITIONS)
    # Frame index 3 (t=5.0) is empty in POSITIONS.
    settings = IntervalSettings(
        start_frame=3,
        end_frame=3,
        rsus=default_rsus(rec, 1),
    )
    sim = simulate_interval(rec, settings)
    assert sim.totals.selected_frames == 1
    assert sim.totals.empty_frames == 1
    assert sim.totals.observed_vehicles == 0
    assert sim.totals.covered_offers == 0
    assert sim.totals.out_of_coverage == 0
    assert sim.frames[0].observed_vehicles == 0

    # Empty recording rejected.
    empty_rec = _make_recording(())
    with pytest.raises(ValueError, match="no frames"):
        simulate_interval(empty_rec, settings)

    # Non-finite coordinates rejected.
    bad_coord_rec = _make_recording((Frame(0.0, (Position("v1", "L0", math.nan, 0.0, 0.0, 1.0),)),))
    with pytest.raises(ValueError, match="finite"):
        simulate_interval(bad_coord_rec, IntervalSettings(rsus=default_rsus(rec, 1)))

    # Duplicate vehicle ID in one frame rejected.
    dup_rec = _make_recording(
        (
            Frame(
                0.0,
                (
                    Position("v1", "L0", 0.0, 0.0, 0.0, 1.0),
                    Position("v1", "L0", 1.0, 0.0, 1.0, 1.0),
                ),
            ),
        )
    )
    with pytest.raises(ValueError, match="duplicate"):
        simulate_interval(dup_rec, IntervalSettings(rsus=default_rsus(rec, 1)))

    # Request cap (> 2,000 total requests) rejected.
    many_vehicles = tuple(
        Position(f"v{i}", "L0", 0.0, 0.0, 0.0, 5.0) for i in range(MAX_TOTAL_REQUESTS + 1)
    )
    huge_rec = _make_recording((Frame(0.0, many_vehicles),))
    with pytest.raises(ValueError, match="2,000"):
        simulate_interval(huge_rec, IntervalSettings(rsus=default_rsus(rec, 1)))

    # Bounded RSU count (must be 1..3) and unique IDs.
    with pytest.raises(ValidationError):
        IntervalSettings(rsus=())
    with pytest.raises(ValidationError):
        IntervalSettings(
            rsus=tuple(
                HypotheticalRsu(rsu_id=f"rsu-{i}", x_m=0.0, y_m=0.0, radius_m=10.0)
                for i in range(4)
            )
        )
    with pytest.raises(ValidationError):
        IntervalSettings(
            rsus=(
                HypotheticalRsu(rsu_id="rsu-1", x_m=0.0, y_m=0.0, radius_m=10.0),
                HypotheticalRsu(rsu_id="rsu-1", x_m=5.0, y_m=0.0, radius_m=10.0),
            )
        )


def test_export_is_deterministic_and_labelled_hypothetical_with_source_hashes() -> None:
    rec = read_recording(NETWORK, POSITIONS)
    settings = IntervalSettings(
        start_frame=0,
        end_frame=3,
        sample_interval_s=0.0,
        rsus=(
            HypotheticalRsu(rsu_id="rsu-1", x_m=10.0, y_m=0.0, radius_m=30.0),
            HypotheticalRsu(rsu_id="rsu-2", x_m=-50.0, y_m=-16.0, radius_m=20.0),
        ),
    )
    first = simulate_interval(rec, settings)
    second = simulate_interval(rec, settings)
    payload = first.export()
    assert payload == second.export()

    parsed = json.loads(payload)
    assert parsed["model"] == MODEL
    assert parsed["evidence_label"] == EVIDENCE_LABEL
    assert parsed["source_kind"] == "hypothetical_sumo_interval"
    assert parsed["separate_from_observation"] is True
    assert parsed["queue_settings"]["pace"] == 1
    assert parsed["source"]["network_sha256"] == rec.network_sha256
    assert parsed["source"]["positions_sha256"] == rec.positions_sha256
    assert parsed["source"]["recording_fingerprint"] == rec.fingerprint
    assert parsed["source"]["selected_frame_numbers"] == [1, 2, 3, 4]
    assert parsed["totals"]["empty_frames"] == 1
    assert len(parsed["frames"]) == 4
    assert len(parsed["rsus"]) == 2
    assert len(parsed["requests"]) == 6
    assert len({r["task_id"] for r in parsed["requests"]}) == 6
