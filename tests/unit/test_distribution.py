"""Exercise both the source boundary and deliberately contaminated wheel members."""

from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml
from scripts.verify_distribution import (
    DISTRIBUTION_LICENCE,
    NOTICES,
    RECORDS,
    ROOT,
    check_member,
    check_tree,
    check_wheel,
)


def test_product_tree_and_scientific_hold() -> None:
    check_tree(ROOT)


@pytest.mark.parametrize(
    "name,data",
    [
        ("traffictwin/integration/vec_runner/models.py", b""),
        ("traffictwin/resources/new.json", b'{"source":"VEC_ENV"}'),
        ("traffictwin/new.py", b"from traffictwin.integration.tos import read"),
        ("traffictwin/new.bin", b"PK\x03\x04"),
        ("traffictwin.dist-info/METADATA", b"Provides-Extra: vec-runner\n"),
        (RECORDS, b"tampered"),
    ],
)
def test_reject_retired_or_unreviewed_members(name: str, data: bytes) -> None:
    with pytest.raises(ValueError):
        check_member(name, data)


@pytest.mark.parametrize("defect", ["none", "missing", "apache-only", "notice"])
def test_scan_every_member_of_built_wheel(tmp_path: Path, defect: str) -> None:
    path = tmp_path / "probe.whl"
    with ZipFile(path, "w") as wheel:
        for name in (
            RECORDS,
            "traffictwin/env/__init__.py",
            "traffictwin/ui/pages/benchmarks.py",
            "traffictwin/integration/external/__init__.py",
        ):
            wheel.write(ROOT / "src" / name, name)
        if defect != "missing":
            expression = "Apache-2.0" if defect == "apache-only" else DISTRIBUTION_LICENCE
            wheel.writestr(
                "probe.dist-info/METADATA",
                f"License-Expression: {expression}\n"
                + "".join(f"License-File: {name}\n" for name in NOTICES),
            )
            for name in NOTICES:
                if defect != "notice" or name != "NOTICE":
                    wheel.write(ROOT / name, f"probe.dist-info/licenses/{name}")
    if defect != "none":
        with pytest.raises(ValueError, match="licence|metadata|notice"):
            check_wheel(path)
        return
    check_wheel(path)
    with ZipFile(path, "a") as wheel:
        wheel.writestr("unexpected/renamed.txt", b"import vec_jax")
    with pytest.raises(ValueError, match="renamed.txt"):
        check_wheel(path)


def test_ci_build_and_wheel_validation_are_separate_commands() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["checks"]["steps"]
    commands = next(step["run"] for step in steps if step.get("name") == "Build package")
    assert commands.splitlines() == [
        "uv run --locked python -m build",
        "uv run --locked python scripts/verify_distribution.py dist/*.whl",
    ]
