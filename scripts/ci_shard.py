"""Partition CI by module to keep fixtures and Streamlit state together.

The four UI jobs share the page acceptance suite by stable file identity.
The two remaining jobs cover unit tests and the rest of the collected tree.
"""

from zlib import crc32

import pytest

_UI_SHARDS = ("acceptance-1", "acceptance-2", "acceptance-3", "ui")


def shard_for(path: str) -> str:
    if path.startswith(("tests/ui/", "tests/unit/ui/")):
        return _UI_SHARDS[crc32(path.encode()) % len(_UI_SHARDS)]
    if path.startswith("tests/unit/"):
        return "unit"
    return "integration"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--ci-shard",
        required=True,
        choices=(*_UI_SHARDS, "unit", "integration"),
        help="Run one part of the TrafficTwin CI suite.",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    requested = config.getoption("--ci-shard")
    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        shard = shard_for(path)
        (selected if requested == shard else deselected).append(item)

    config.hook.pytest_deselected(items=deselected)
    items[:] = selected
