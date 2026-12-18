from __future__ import annotations

import math
from statistics import variance
from typing import Any

import pytest

from traffictwin.env.bench import bootstrap_interval, sign_flip_p_value
from traffictwin.env.study_stats import holm, summarize_pairs

THREE_TRACES = [[1.0, 1.0, 1.0], [2.0], [3.0, 3.0, 3.0, 3.0, 3.0]]


def test_trace_means_are_equal_weight_not_pooled() -> None:
    result = summarize_pairs([[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], [10.0], [2.0]])

    assert result["status"] == "available"
    assert result["trace_means"] == [0.0, 10.0, 2.0]
    assert result["mean"] == pytest.approx(4.0)  # pooled workloads would give 1.0909...
    assert result["n_traces"] == 3
    assert result["workloads_per_trace"] == [9, 1, 1]


def test_inference_uses_trace_means_only() -> None:
    result = summarize_pairs(THREE_TRACES, repetitions=500, seed=7)

    # Exact sign flip over three positive trace means: only all-plus and all-minus.
    assert result["p_value"] == pytest.approx(0.25)
    assert result["p_value"] == sign_flip_p_value([1.0, 2.0, 3.0], repetitions=500, seed=7)
    pooled = [cell for row in THREE_TRACES for cell in row]
    assert result["p_value"] != sign_flip_p_value(pooled, repetitions=500, seed=7)
    expected = bootstrap_interval([1.0, 2.0, 3.0], confidence=0.95, repetitions=500, seed=7)
    assert result["interval"] == list(expected)
    assert 1.0 <= result["interval"][0] <= result["interval"][1] <= 3.0


def test_summary_is_deterministic_and_seeded() -> None:
    rows = [[float(index % 5) - 1.5, 0.25 * index] for index in range(20)]
    first = summarize_pairs(rows, repetitions=300, seed=11)

    assert first == summarize_pairs(rows, repetitions=300, seed=11)
    other = summarize_pairs(rows, repetitions=300, seed=12)
    assert first["interval"] != other["interval"]
    assert first["confidence"] == 0.95 and first["seed"] == 11


def test_confidence_controls_interval_width() -> None:
    rows = [[float(value)] for value in (-2, 0, 1, 3, 5, 8)]
    narrow = summarize_pairs(rows, repetitions=2000, confidence=0.5)["interval"]
    wide = summarize_pairs(rows, repetitions=2000, confidence=0.99)["interval"]

    assert wide[0] < narrow[0] < narrow[1] < wide[1]


@pytest.mark.parametrize("rows", [[[1.0]], [[1.0, 2.0], [5.0]]])
def test_fewer_than_three_traces_report_mean_only(rows: list[list[float]]) -> None:
    result = summarize_pairs(rows, margin=1.0)

    assert result["status"] == "too_few_traces"
    assert result["mean"] is not None
    assert result["interval"] is None and result["p_value"] is None
    assert result["equivalence"]["status"] == "too_few_traces"
    assert result["equivalence"]["demonstrated"] is None


def test_single_trace_has_no_between_variance() -> None:
    result = summarize_pairs([[1.0, 3.0]])

    assert result["mean"] == 2.0
    assert result["between_trace_variance"] is None
    assert result["within_trace_variance"] == pytest.approx(2.0)


def test_between_and_within_variance() -> None:
    result = summarize_pairs([[1.0, 3.0], [5.0, 7.0], [0.0]])

    assert result["trace_means"] == [2.0, 6.0, 0.0]
    assert result["between_trace_variance"] == pytest.approx(variance([2.0, 6.0, 0.0]))
    # Squared deviations 1+1+1+1+0 over (2-1)+(2-1)+(1-1) degrees of freedom.
    assert result["within_trace_variance"] == pytest.approx(2.0)


def test_single_workload_traces_have_no_within_variance() -> None:
    result = summarize_pairs([[1.0], [2.0], [4.0]])

    assert result["within_trace_variance"] is None
    assert result["between_trace_variance"] == pytest.approx(variance([1.0, 2.0, 4.0]))


def test_missing_cell_is_never_silently_dropped() -> None:
    result = summarize_pairs([[1.0, None], [2.0], [3.0], [4.0]], margin=1.0)

    assert result["status"] == "missing_data"
    assert result["missing_cells"] == [[0, 1]]
    assert result["trace_means"] == [None, 2.0, 3.0, 4.0]
    for key in ("mean", "interval", "p_value", "between_trace_variance", "within_trace_variance"):
        assert result[key] is None
    assert result["equivalence"]["status"] == "missing_data"
    assert result["n_traces"] == 4


def test_no_traces_is_unavailable() -> None:
    result = summarize_pairs([])

    assert result["status"] == "unavailable"
    assert result["n_traces"] == 0
    assert result["trace_means"] == []
    assert result["mean"] is None and result["equivalence"] is None


@pytest.mark.parametrize(
    "rows",
    [
        [[math.nan]],
        [[math.inf], [1.0], [2.0]],
        [[1.0], [-math.inf], [2.0]],
        [[True], [1.0], [2.0]],
        [[1.0], ["2"], [3.0]],
        [[1.0], [], [3.0]],
        [[1.0], "23", [3.0]],
        [1.0, 2.0, 3.0],
        "abc",
    ],
)
def test_rejects_malformed_differences(rows: Any) -> None:  # noqa: ANN401
    with pytest.raises(ValueError):
        summarize_pairs(rows)


def test_rejects_overflowing_statistics() -> None:
    with pytest.raises(ValueError, match="not finite"):
        summarize_pairs([[1e308, 1e308], [1.0], [2.0]])
    with pytest.raises(ValueError, match="not finite"):
        summarize_pairs([[1e308], [-1e308], [1e308]])


@pytest.mark.parametrize(
    "options",
    [
        {"repetitions": 0},
        {"repetitions": True},
        {"repetitions": 10.0},
        {"seed": 1.5},
        {"seed": False},
        {"confidence": 0.0},
        {"confidence": 1.0},
        {"confidence": math.nan},
        {"confidence": True},
        {"margin": 0.0},
        {"margin": -1.0},
        {"margin": math.inf},
        {"margin": True},
    ],
)
def test_rejects_bad_options(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        summarize_pairs(THREE_TRACES, **options)


def test_equivalence_uses_paired_t_tost_on_trace_means() -> None:
    # Trace means 1, 2, 3: SD 1, t(0.95, df=2) = 2.919986, radius 2.919986 / sqrt(3).
    radius = 2.919986 / math.sqrt(3)
    shown = summarize_pairs(THREE_TRACES, margin=4.0)["equivalence"]

    assert shown["status"] == "available"
    assert shown["interval"] == pytest.approx([2.0 - radius, 2.0 + radius], abs=1e-5)
    assert shown["demonstrated"] is True
    assert shown["alpha"] == 0.05 and shown["margin"] == 4.0
    refused = summarize_pairs(THREE_TRACES, margin=3.6)["equivalence"]
    assert refused["demonstrated"] is False
    assert summarize_pairs(THREE_TRACES)["equivalence"] is None


def test_equivalence_needs_bounds_strictly_inside_margin() -> None:
    result = summarize_pairs([[-1.0], [0.0], [1.0]], margin=1.0)["equivalence"]

    assert result["interval"][1] > 1.0
    assert result["demonstrated"] is False
    radius = result["interval"][1]
    assert result["interval"][0] == -radius
    boundary = summarize_pairs([[-1.0], [0.0], [1.0]], margin=radius)["equivalence"]
    assert boundary["demonstrated"] is False
    inside = summarize_pairs([[-1.0], [0.0], [1.0]], margin=math.nextafter(radius, math.inf))
    assert inside["equivalence"]["demonstrated"] is True


def test_zero_variance_trace_means() -> None:
    result = summarize_pairs([[0.5, 1.5], [1.0], [1.0]], margin=2.0)

    assert result["status"] == "available"
    assert result["between_trace_variance"] == 0.0
    assert result["interval"] == [1.0, 1.0]
    assert result["p_value"] == pytest.approx(0.25)
    assert result["equivalence"]["status"] == "zero_variance"
    assert result["equivalence"]["demonstrated"] is None


def test_all_zero_differences_have_p_value_one() -> None:
    result = summarize_pairs([[0.0], [0.0, 0.0], [0.0]])

    assert result["mean"] == 0.0
    assert result["p_value"] == 1.0


def test_integers_are_accepted_and_reported_as_floats() -> None:
    result = summarize_pairs([[1, 3], (2,), [3]])

    assert result["trace_means"] == [2.0, 2.0, 3.0]
    assert all(type(value) is float for value in result["trace_means"])


def test_holm_textbook_example_in_original_order() -> None:
    adjusted = holm([0.01, 0.04, 0.03, 0.005])

    # Sorted: 0.005*4=0.02, 0.01*3=0.03, 0.03*2=0.06, max(0.06, 0.04*1)=0.06.
    assert adjusted == pytest.approx([0.03, 0.06, 0.06, 0.02])


def test_holm_counts_missing_as_reserved_hypotheses() -> None:
    adjusted = holm([0.01, None, 0.04])

    assert adjusted[1] is None
    assert adjusted[0] == pytest.approx(0.03)  # m = 3, not 2
    assert adjusted[2] == pytest.approx(0.08)
    assert holm([0.01, 0.04]) == pytest.approx([0.02, 0.04])


def test_holm_caps_ties_and_edges() -> None:
    assert holm([0.6, 0.2, 0.9]) == pytest.approx([1.0, 0.6, 1.0])
    assert holm([0.02, 0.02]) == pytest.approx([0.04, 0.04])
    assert holm([]) == []
    assert holm([None, None]) == [None, None]
    assert holm([0.0, 1.0]) == [0.0, 1.0]
    assert holm([0.3]) == [0.3]


def test_holm_is_monotone_and_never_below_raw() -> None:
    raw = [0.001, 0.2, 0.013, None, 0.04, 0.011, 0.5, 0.012]
    adjusted = holm(raw)
    pairs = sorted(
        (p, a) for p, a in zip(raw, adjusted, strict=True) if p is not None and a is not None
    )

    assert all(a >= p for p, a in pairs)
    assert all(left[1] <= right[1] for left, right in zip(pairs, pairs[1:], strict=False))


@pytest.mark.parametrize("values", [[1.5], [-0.1], [math.nan], [True], ["0.1"], "0.1"])
def test_holm_rejects_invalid_p_values(values: Any) -> None:  # noqa: ANN401
    with pytest.raises(ValueError):
        holm(values)


def test_sign_flip_does_not_depend_on_the_unit_of_a_small_difference() -> None:
    assert summarize_pairs([[1e-15]] * 3)["p_value"] == 0.25
    assert (
        summarize_pairs([[0.1], [0.2], [-0.1]])["p_value"]
        == (summarize_pairs([[1e-18], [2e-18], [-1e-18]])["p_value"])
    )


def test_roundoff_in_equal_means_does_not_enable_an_equivalence_claim() -> None:
    summary = summarize_pairs([[0.1, 0.2], [0.15], [0.15]], margin=0.2)
    assert summary["equivalence"]["status"] == "zero_variance"
    assert summary["equivalence"]["demonstrated"] is None
