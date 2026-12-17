"""Account for tests before sharding and after xdist schedules whole files.

Enable explicitly with -p scripts.ci_inventory --ci-inventory PATH. The
controller is the only writer. Each worker sends the complete inventory,
its local selection and the tests it actually executed through xdist.
"""

from __future__ import annotations

import json
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any

import pytest

Inventory = dict[str, list[str]]


def combine(reports: Sequence[Inventory], label: str) -> dict[str, object]:
    """Reject divergent collections, omissions and duplicate executions."""

    if not reports:
        raise ValueError("No worker completed")
    collected = reports[0]["collected"]
    selected = reports[0]["items"]
    if not collected or len(set(collected)) != len(collected):
        raise ValueError("Empty or duplicate test collection")
    if not selected or not set(selected).issubset(collected) or len(set(selected)) != len(selected):
        raise ValueError("Invalid selected test IDs")
    for report in reports:
        if report["collected"] != collected or report["items"] != selected:
            raise ValueError("Worker inventories disagree")
    executed = [node for report in reports for node in report["executed"]]
    if sorted(executed) != sorted(selected):
        raise ValueError("Selected tests must execute exactly once")
    return {
        "shard": label,
        "collected": collected,
        "items": selected,
        "executed": sorted(executed),
        "worker_counts": [len(report["executed"]) for report in reports],
    }


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--ci-inventory", type=Path, help="Save verified collection and execution IDs")
    parser.addoption("--ci-label", default="suite", help="Label for the inventory")


def pytest_configure(config: pytest.Config) -> None:
    output = config.getoption("--ci-inventory")
    if output:
        config.pluginmanager.register(_Recorder(output, config.getoption("--ci-label")))


class _Recorder:
    def __init__(self, output: Path, label: str) -> None:
        self.output = output
        self.label = label
        self.local: Inventory = {"collected": [], "items": [], "executed": []}
        self.workers: list[Inventory] = []
        self.expected = 0

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(
        self, items: list[pytest.Item]
    ) -> Generator[None, None, None]:
        self.local["collected"] = [item.nodeid for item in items]
        yield
        self.local["items"] = [item.nodeid for item in items]

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self.local["executed"].append(nodeid)

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_setupnodes(self, specs: Sequence[object]) -> None:
        self.expected = len(specs)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: object) -> None:  # noqa: ANN401
        if not error and "tt_inventory" in node.workeroutput:
            self.workers.append(node.workeroutput["tt_inventory"])

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        worker = getattr(session.config, "workeroutput", None)
        if worker is not None:
            worker["tt_inventory"] = self.local
            return
        if exitstatus:
            return  # Preserve the original error when a test or a worker failed.
        if self.expected != len(self.workers):
            raise pytest.UsageError("Missing CI worker inventory")
        try:
            record = combine(self.workers if self.expected else [self.local], self.label)
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc
        self.output.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
