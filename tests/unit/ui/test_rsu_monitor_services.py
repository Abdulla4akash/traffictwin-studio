import pytest

from traffictwin.ui.rsu_monitor_services import EXAMPLE, HEADER, build_rsu_monitor_view


def test_profiles_and_asymmetry_are_derived_from_sorted_observations() -> None:
    view = build_rsu_monitor_view(HEADER + "\n" + "\n".join(reversed(EXAMPLE.splitlines()[1:])))
    assert view.identity.run_key == "trial"
    assert view.identity.point_count == 6
    assert view.identity.window_duration_s == 2
    assert view.rsu_references == ("south", "north")
    assert view.profile_for("unknown") is None
    profile = view.profiles[0]
    assert [p.timestamp_s for p in profile.points] == [0, 1, 2]
    assert profile.mean_pressure == pytest.approx(2 / 3)
    assert profile.peak_pressure == 1
    assert profile.peak_active_task_count == 4
    assert profile.mean_active_task_count == pytest.approx(8 / 3)
    assert profile.peak_pressure_timestamp_s == profile.peak_backlog_timestamp_s == 1
    assert profile.peak_backlog_ms == 230
    assert profile.mean_backlog_ms == 125
    assert profile.saturated_share == pytest.approx(1 / 3)
    assert view.asymmetry.busiest_observation_share == pytest.approx(8 / 11)
    assert view.asymmetry.mean_pressure_spread == pytest.approx(2 / 3 - 0.25)
    assert view.asymmetry.saturated_rsu_count == 1


def test_pressure_ranking_accounts_for_different_capacities() -> None:
    view = build_rsu_monitor_view(HEADER + "\nr,a,0,1,1,0\nr,b,0,3,6,0")
    assert view.rsu_references == ("a", "b")
    assert view.asymmetry.busiest_observation_share == 0.25


def test_idle_window_has_no_share() -> None:
    view = build_rsu_monitor_view(HEADER + "\nr,b,0,0,4,0\nr,a,0,0,4,0")
    assert view.rsu_references == ("a", "b")
    assert view.asymmetry.busiest_observation_share is None


@pytest.mark.parametrize(
    "row",
    [
        "trial,north,3,1,5,0",
        "trial,north,3,5,4,0",
        "trial,north,3,0,0,0",
        "trial,north,3,-1,4,0",
        "trial,north,3,1,4,nan",
        "trial,north,inf,1,4,0",
        "trial,north,3,1,4,-1",
        "other,north,3,1,4,0",
        "trial,,3,1,4,0",
        "trial,north,3,1.5,4,0",
    ],
)
def test_invalid_observation_rejects_window(row: str) -> None:
    with pytest.raises(ValueError):
        build_rsu_monitor_view(EXAMPLE + row + "\ntrial,south,3,1,4,0")


def test_duplicate_and_partial_samples_rejected() -> None:
    with pytest.raises(ValueError, match="repeats"):
        build_rsu_monitor_view(EXAMPLE + "trial,north,1.0,1,4,0")
    with pytest.raises(ValueError, match="same timestamps"):
        build_rsu_monitor_view(EXAMPLE + "trial,north,3,1,4,0")
