"""Parallel CI must prove no worker skipped or duplicated any selected node."""

from copy import deepcopy

import pytest
from scripts.ci_inventory import Inventory, combine


def sample(executed: list[str]) -> Inventory:
    return {"collected": ["a", "b", "c"], "items": ["a", "c"], "executed": executed}


def test_report_preserves_full_inventory_with_local_execution_only() -> None:
    records = [sample(["c"]), sample(["a"]), sample([])]
    result = combine(records, "unit")
    assert result["collected"] == ["a", "b", "c"]
    assert result["items"] == ["a", "c"]
    assert result["executed"] == ["a", "c"]
    assert result["shard"] == "unit"
    assert result["worker_counts"] == [1, 1, 0]
    assert combine([sample(["c", "a"])], "serial")["executed"] == ["a", "c"]


@pytest.mark.parametrize(
    "field,values",
    [
        ("collected", ["a", "c"]),
        ("items", ["c", "a"]),
        ("executed", ["a"]),
        ("executed", ["b", "c"]),
        ("executed", []),
    ],
)
def test_worker_disagreement_fails_closed(field: str, values: list[str]) -> None:
    records = [sample(["a"]), sample(["c"])]
    records[1][field] = values
    with pytest.raises(ValueError):
        combine(records, "unit")


@pytest.mark.parametrize("field", ["collected", "items"])
def test_duplicates_even_on_identical_workers_fail(field: str) -> None:
    report = sample(["a"])
    report[field].append("a")
    with pytest.raises(ValueError):
        combine([report, deepcopy(report)], "invalid")
