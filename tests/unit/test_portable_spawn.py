"""The Streamlit probes must keep process isolation on portable Python builds."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.support.subprocess_isolation import posix_spawn_run

pytestmark = pytest.mark.skipif(
    not hasattr(os, "posix_spawn"), reason="exercises the POSIX spawn implementation"
)


def test_spawn_without_setsid_flag_keeps_session_arguments_and_exit_code(tmp_path: Path) -> None:
    original_spawn = os.posix_spawn

    def portable_spawn(
        path: str,
        argv: list[str],
        environment: Mapping[str, str],
        *,
        file_actions: list[tuple[int, int, int] | tuple[int, int]],
        setsid: bool = False,
    ) -> int:
        if setsid:
            raise NotImplementedError("posix_spawn: setsid unavailable on this platform")
        return original_spawn(path, argv, environment, file_actions=file_actions)

    probe = """
import os
import sys
assert os.getpid() == os.getsid(0) == os.getpgrp()
assert os.getsid(0) != int(os.environ["PARENT_SID"])
assert os.path.samefile(os.getcwd(), os.environ["WORKDIR"])
assert sys.stdin.read() == ""
print(sys.argv[1])
sys.stdout.write("A" * 30000)
sys.stderr.write("B" * 18000)
sys.exit(17)
"""
    original_dir = Path.cwd()
    child_dir = tmp_path / "a directory with spaces"
    child_dir.mkdir()
    value = "an argument with spaces, quotes '\" and $variables"
    cmd = [sys.executable, "-c", probe, value]
    env = dict(os.environ, PARENT_SID=str(os.getsid(0)), WORKDIR=str(child_dir))
    with (
        patch.object(os, "posix_spawn", side_effect=portable_spawn) as spawn,
        patch("subprocess.run", side_effect=AssertionError("must still use posix_spawn")),
    ):
        result = posix_spawn_run(cmd, cwd=child_dir, env=env, timeout=30)

    assert spawn.call_count == 2
    assert Path.cwd() == original_dir
    assert result.returncode == 17
    assert result.args == cmd
    assert result.stdout == value + "\n" + "A" * 30000
    assert result.stderr == "B" * 18000


def test_spawn_propagates_other_errors_and_closes_both_pipes(tmp_path: Path) -> None:
    original_dir = Path.cwd()
    pipe = os.pipe
    descriptors: list[int] = []

    def open_pipe() -> tuple[int, int]:
        pair = pipe()
        descriptors.extend(pair)
        return pair

    with (
        patch.object(os, "pipe", side_effect=open_pipe),
        patch.object(os, "posix_spawn", side_effect=NotImplementedError("file actions")) as spawn,
        pytest.raises(NotImplementedError, match="file actions"),
    ):
        posix_spawn_run([sys.executable, "-V"], cwd=tmp_path, timeout=10)
    assert spawn.call_count == 1
    assert Path.cwd() == original_dir
    assert len(descriptors) == 4
    for descriptor in descriptors:
        with pytest.raises(OSError) as closed:
            os.fstat(descriptor)
        assert closed.value.errno == errno.EBADF
