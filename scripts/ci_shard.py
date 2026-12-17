"""Split CI by file, except for the acceptance module that takes half the run.

Load this plugin only in Actions. Normal local pytest collection stays unchanged.
The three acceptance jobs share that module's cases in collection order. All other
modules stay intact, including their module fixtures and Streamlit state.
"""

from itertools import cycle

import pytest

_ACCEPTANCE = "tests/integration/test_e3_research_product_acceptance.py"
_ACCEPTANCE_SHARDS = ("acceptance-1", "acceptance-2", "acceptance-3")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--ci-shard",
        required=True,
        choices=(*_ACCEPTANCE_SHARDS, "ui", "unit", "integration"),
        help="Run one part of the TrafficTwin CI suite.",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    requested = config.getoption("--ci-shard")
    acceptance = cycle(_ACCEPTANCE_SHARDS)
    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        if path == _ACCEPTANCE:
            shard = next(acceptance)
        elif path.startswith("tests/ui/"):
            shard = "ui"
        elif path.startswith("tests/unit/") and not path.startswith("tests/unit/ui/"):
            shard = "unit"
        else:
            # Nested UI units balance integration. Include golden, root and future folders.
            shard = "integration"
        (selected if requested == shard else deselected).append(item)

    config.hook.pytest_deselected(items=deselected)
    items[:] = selected
