"""``traffictwin bench run``: bad input, failures and stop signals leave no partial output."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import FrameType

import pytest
from typer.testing import CliRunner, Result

from traffictwin import env
from traffictwin.cli import app
from traffictwin.env import cli as bench_cli
from traffictwin.env.bench import PolicySet, run_benchmark
from traffictwin.env.policies import Ingress
from traffictwin.env.simulator import PlacementRequest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/sumo/synthetic_micro.xml"
POSIX = os.name == "posix"


class FailingPlacement(Ingress):
    """A user policy with a bug."""

    name = "failing"

    def place(self, request: PlacementRequest) -> str:
        raise RuntimeError("bug in a user policy")


class TerminatingPlacement(Ingress):
    """Sends SIGTERM to its own process in the middle of a run."""

    name = "terminating"

    def place(self, request: PlacementRequest) -> str:
        os.kill(os.getpid(), signal.SIGTERM)
        return super().place(request)


class SwallowingPlacement(Ingress):
    """Sends SIGTERM to itself and swallows whatever the signal raises."""

    name = "swallowing"

    def place(self, request: PlacementRequest) -> str:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0)
        except BaseException:  # noqa: BLE001, S110 - deliberately bad user code
            pass
        return super().place(request)


def _bench(*arguments: str) -> Result:
    return CliRunner().invoke(app, ["bench", "run", "--seeds", "1", *arguments])


def _fcd(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "input" / "trace.xml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"<fcd-export>{body}</fcd-export>", encoding="utf-8")
    return path


def _tree(root: Path) -> list[str]:
    return sorted(str(item.relative_to(root)) for item in root.rglob("*"))


# --- FCD input ----------------------------------------------------------------------------------


def test_valid_fcd_loads_unchanged() -> None:
    trace = env.load_fcd(FIXTURE)
    assert trace.source == "sumo_fcd(synthetic_micro.xml)"
    assert trace.step_us == 1_000_000
    assert dict(trace.times_us) == {
        "synthetic-vehicle-0": (0, 1_000_000),
        "synthetic-vehicle-1": (1_000_000, 2_000_000, 3_000_000),
        "synthetic-vehicle-2": (3_000_000,),
    }
    assert trace.xs_m["synthetic-vehicle-1"] == (200.0, 205.0, 210.0)
    assert trace.ys_m["synthetic-vehicle-0"] == (100.0, 100.0)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('<timestep time="inf"/><timestep time="1"/>', "time='inf'; values must be finite"),
        ('<timestep time="0"/><timestep time="-inf"/>', "time='-inf'; values must be finite"),
        ('<timestep time="nan"/><timestep time="1"/>', "time='nan'; values must be finite"),
        ('<timestep time="0"/><timestep time="1e400"/>', "values must be finite"),
        ('<timestep time="soon"/><timestep time="1"/>', "time='soon', which is not a number"),
        ('<timestep/><timestep time="1"/>', "has no 'time' attribute"),
        (
            '<timestep time="0"><vehicle id="a" x="inf" y="0"/></timestep><timestep time="1"/>',
            "vehicle 'a' at time 0 has x='inf'",
        ),
        (
            '<timestep time="0"><vehicle id="a" x="0" y="NaN"/></timestep><timestep time="1"/>',
            "y='NaN'; values must be finite",
        ),
        (
            '<timestep time="0"><vehicle id="a" x="0"/></timestep><timestep time="1"/>',
            "has no 'y' attribute",
        ),
        ('<timestep time="0"><vehicle x="0" y="0"/></timestep>', "cannot read FCD file"),
        ('<timestep time="1"/><timestep time="0"/>', "must advance"),
        ('<timestep time="0"', "cannot read FCD file"),
    ],
)
def test_malformed_fcd_raises_a_clear_value_error(tmp_path: Path, body: str, message: str) -> None:
    path = _fcd(tmp_path, body)
    with pytest.raises(ValueError, match="cannot read FCD file trace.xml") as caught:
        env.load_fcd(path)
    assert message in str(caught.value)


@pytest.mark.parametrize(
    "body",
    [
        '<timestep time="inf"/><timestep time="1"/>',
        '<timestep time="0"><vehicle id="a" x="1e999" y="0"/></timestep><timestep time="1"/>',
        '<timestep time="0"><vehicle id="a" x="0" y="0"/><vehicle id="a" x="1" y="0"/></timestep>'
        '<timestep time="1"/>',
        "not xml at all",
    ],
)
def test_bench_reports_bad_fcd_without_a_traceback(tmp_path: Path, body: str) -> None:
    done = _bench("-o", str(tmp_path / "a/b/out"), "--fcd", str(_fcd(tmp_path, body)))
    assert done.exit_code == 1 and done.output.startswith("Error:"), done.output
    assert isinstance(done.exception, SystemExit)
    assert _tree(tmp_path) == ["input", "input/trace.xml"]


@pytest.mark.parametrize(
    "extra",
    [
        ["--rsu", "inf,0"],
        ["--rsu", "0,nan"],
        ["--rsu", "east,north"],
        ["--rsu", "5"],
        ["--rsu", "0,0", "--rate", "inf"],
        [],
    ],
)
def test_bench_rejects_bad_fcd_options(tmp_path: Path, extra: list[str]) -> None:
    done = _bench("-o", str(tmp_path / "out"), "--fcd", str(FIXTURE), *extra)
    assert done.exit_code == 1 and done.output.startswith("Error:"), done.output
    assert list(tmp_path.iterdir()) == []


def test_bench_runs_a_valid_fcd_file(tmp_path: Path) -> None:
    done = _bench("-o", str(tmp_path / "out"), "--fcd", str(FIXTURE), "--rsu", "150,150")
    assert done.exit_code == 0, done.output
    assert (tmp_path / "out/benchmark.json").is_file()


@pytest.mark.parametrize("bundles", ["--bundles", "--no-bundles"])
def test_fcd_report_adds_only_the_parsed_mobility_digest(tmp_path: Path, bundles: str) -> None:
    output = tmp_path / "out"
    done = _bench("-o", str(output), bundles, "--fcd", str(FIXTURE), "--rsu", "150,150")
    assert done.exit_code == 0, done.output
    report = json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
    assert report["scenario"].pop("mobility_sha256") == env.load_fcd(FIXTURE).fingerprint()
    # Everything else, including the scenario fingerprint, is what the engine reports.
    scenario = bench_cli._fcd_scenario(FIXTURE, ["150,150"], None, 0.5)
    sets = [PolicySet.parse(item) for item in bench_cli.DEFAULT_POLICY_SETS]
    assert report == run_benchmark(scenario, sets, [1])
    assert "mobility_sha256" not in (output / "benchmark.md").read_text(encoding="utf-8")


def test_built_in_report_has_no_mobility_digest(tmp_path: Path) -> None:
    done = _bench("-o", str(tmp_path / "out"), "--no-bundles", "--policy", "a=always-offload")
    assert done.exit_code == 0, done.output
    assert "mobility_sha256" not in (tmp_path / "out/benchmark.json").read_text(encoding="utf-8")


# --- Publishing and clean-up ---------------------------------------------------------------------


def test_success_publishes_the_same_report_and_leaves_no_staging(tmp_path: Path) -> None:
    output = tmp_path / "new/deeper/out"
    done = _bench("-o", str(output), "--no-bundles", "--policy", "a=always-offload")
    assert done.exit_code == 0, done.output
    expected = run_benchmark(
        env.SCENARIOS["grid-small"](), [PolicySet.parse("a=always-offload")], [1]
    )
    written = (output / "benchmark.json").read_text(encoding="utf-8")
    assert written == json.dumps(expected, indent=2, sort_keys=True) + "\n"
    assert sorted(item.name for item in output.parent.iterdir()) == ["out"]
    assert sorted(item.name for item in output.iterdir()) == ["benchmark.json", "benchmark.md"]
    if POSIX:
        assert output.stat().st_mode & 0o777 == output.parent.stat().st_mode & 0o777


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_report_with_a_non_finite_number_is_not_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: float
) -> None:
    real = run_benchmark

    def broken(*args: object, **kwargs: object) -> dict[str, object]:
        report = real(*args, **kwargs)  # type: ignore[arg-type]
        report.pop("result_card", None)
        report["broken"] = {"mean_latency_ms": bad}
        return report

    monkeypatch.setattr(bench_cli, "run_benchmark", broken)
    kept = tmp_path / "kept"
    kept.mkdir()
    done = _bench("-o", str(kept / "made/out"), "--policy", "a=always-offload")
    assert done.exit_code == 1
    assert done.output.startswith("Error: Out of range float values"), done.output
    assert _tree(tmp_path) == ["kept"]


@pytest.mark.skipif(not POSIX, reason="POSIX permission mask")
def test_private_claim_stays_private_on_publish(tmp_path: Path) -> None:
    old = os.umask(0o077)
    try:
        output = tmp_path / "private"
        done = _bench("-o", str(output), "--fcd", str(FIXTURE), "--rsu", "0,0")
        assert done.exit_code == 0, done.output
        assert output.stat().st_mode & 0o777 == 0o700
    finally:
        os.umask(old)


def test_inferred_horizon_keeps_partial_seconds_and_rejects_implausible_gaps(
    tmp_path: Path,
) -> None:
    vehicle = '<vehicle id="v" x="0" y="0"/>'

    def trace(last: str) -> Path:
        return _fcd(
            tmp_path,
            f'<timestep time="0">{vehicle}</timestep><timestep time="{last}">{vehicle}</timestep>',
        )

    assert bench_cli._fcd_scenario(trace("0.75"), ["0,0"], None, 1).duration_s == 2
    huge = trace("1e20")
    with pytest.raises(ValueError, match="--duration"):
        bench_cli._fcd_scenario(huge, ["0,0"], None, 1)
    assert bench_cli._fcd_scenario(huge, ["0,0"], 30, 1).duration_s == 30


@pytest.mark.parametrize(
    ("policy", "error"),
    [
        (f"boom=always-offload/{__name__}:FailingPlacement", RuntimeError),
        ("gone=always-offload/no_such_module_for_bench:Policy", SystemExit),
        (f"attr=always-offload/{__name__}:NoSuchPolicy", SystemExit),
    ],
)
def test_failed_user_policy_removes_output_and_created_parents(
    tmp_path: Path, policy: str, error: type[BaseException]
) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "notes.txt").write_text("mine", encoding="utf-8")
    done = _bench("-o", str(kept / "made/for/run/out"), "--policy", policy)
    assert done.exit_code == 1
    assert isinstance(done.exception, error)
    if error is SystemExit:
        assert done.output.startswith("Error:"), done.output
    assert _tree(tmp_path) == ["kept", "kept/notes.txt"]


def test_existing_output_and_bad_parents_are_left_alone(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / "keep.txt").write_text("x", encoding="utf-8")
    a_file = tmp_path / "file"
    a_file.write_text("y", encoding="utf-8")
    for target in (existing, a_file, a_file / "out"):
        done = _bench("-o", str(target))
        assert done.exit_code == 1 and done.output.startswith("Error:"), done.output
    if POSIX:
        (tmp_path / "link").symlink_to(tmp_path / "missing")
        done = _bench("-o", str(tmp_path / "link"))
        assert done.exit_code == 1 and "already exists" in done.output
        (tmp_path / "link").unlink()
    assert _tree(tmp_path) == ["existing", "existing/keep.txt", "file"]


def test_a_claimed_output_cannot_be_taken_twice(tmp_path: Path) -> None:
    output = tmp_path / "out"
    first = bench_cli._Output(output)
    staging = first.claim()
    second = bench_cli._Output(output)
    with pytest.raises(ValueError, match="already exists"):
        second.claim()
    assert second.discard() == []
    assert output.is_dir() and staging.is_dir()
    assert first.discard() == []
    assert list(tmp_path.iterdir()) == []


def test_discard_keeps_anything_that_another_program_put_in_place(tmp_path: Path) -> None:
    target = bench_cli._Output(tmp_path / "a/b/out")
    target.claim()
    (tmp_path / "a/other.txt").write_text("not ours", encoding="utf-8")
    assert target.discard() == []
    assert _tree(tmp_path) == ["a", "a/other.txt"]

    target = bench_cli._Output(tmp_path / "c/out")
    target.claim()
    (tmp_path / "c/out/theirs.txt").write_text("not ours", encoding="utf-8")
    assert target.discard() == [tmp_path / "c/out"]
    assert (tmp_path / "c/out/theirs.txt").read_text(encoding="utf-8") == "not ours"


@pytest.mark.skipif(not POSIX, reason="POSIX rename semantics")
def test_publish_never_replaces_content_put_in_the_claimed_directory(tmp_path: Path) -> None:
    target = bench_cli._Output(tmp_path / "out")
    staging = target.claim()
    (staging / "benchmark.json").write_text("{}", encoding="utf-8")
    (tmp_path / "out/theirs.txt").write_text("not ours", encoding="utf-8")
    with pytest.raises(OSError):
        target.publish()
    assert target.discard() == [tmp_path / "out"]
    assert _tree(tmp_path) == ["out", "out/theirs.txt"]


def test_leftovers_of_a_killed_run_get_recovery_advice_and_are_not_deleted(tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / ".out-abc123").mkdir()
    (tmp_path / ".out-abc123/benchmark.json").write_text("{}", encoding="utf-8")
    done = _bench("-o", str(tmp_path / "out"))
    assert done.exit_code == 1
    assert "SIGKILL" in done.output and "delete both yourself" in done.output
    assert _tree(tmp_path) == [".out-abc123", ".out-abc123/benchmark.json", "out"]
    (tmp_path / "other").mkdir()
    plain = _bench("-o", str(tmp_path / "other"))
    assert plain.exit_code == 1 and "SIGKILL" not in plain.output


# --- Stop signals --------------------------------------------------------------------------------


@pytest.fixture
def previous_sigterm() -> Iterator[list[int]]:
    calls: list[int] = []

    def record(signum: int, frame: FrameType | None) -> None:
        calls.append(signum)

    before = signal.signal(signal.SIGTERM, record)
    try:
        yield calls
    finally:
        signal.signal(signal.SIGTERM, before)


@pytest.mark.skipif(not POSIX, reason="sends SIGTERM to the test process")
@pytest.mark.parametrize("placement", ["TerminatingPlacement", "SwallowingPlacement"])
def test_sigterm_removes_partial_output_and_reaches_the_previous_handler(
    tmp_path: Path, previous_sigterm: list[int], placement: str
) -> None:
    handler = signal.getsignal(signal.SIGTERM)
    done = _bench(
        "-o", str(tmp_path / "a/b/out"), "--policy", f"t=always-offload/{__name__}:{placement}"
    )
    assert done.exit_code == 128 + signal.SIGTERM, done.output
    assert "Stopped by SIGTERM" in done.output
    assert previous_sigterm == [signal.SIGTERM]
    assert signal.getsignal(signal.SIGTERM) is handler
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not POSIX, reason="sends SIGTERM to the test process")
def test_an_ignored_sigterm_stays_ignored(tmp_path: Path) -> None:
    before = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        done = _bench(
            "-o",
            str(tmp_path / "out"),
            "--no-bundles",
            "--policy",
            f"t=always-offload/{__name__}:TerminatingPlacement",
        )
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, before)
    assert done.exit_code == 0, done.output
    assert (tmp_path / "out/benchmark.json").is_file()


def test_runs_outside_the_main_thread_leave_signal_handlers_alone(tmp_path: Path) -> None:
    handlers = {signum: signal.getsignal(signum) for signum in bench_cli._STOP_SIGNALS}
    results: list[Result] = []
    worker = threading.Thread(
        target=lambda: results.append(
            _bench("-o", str(tmp_path / "out"), "--no-bundles", "--policy", "a=always-offload")
        )
    )
    worker.start()
    worker.join()
    assert results[0].exit_code == 0, results[0].output
    assert {signum: signal.getsignal(signum) for signum in bench_cli._STOP_SIGNALS} == handlers


_SLOW_POLICY = textwrap.dedent(
    """
    import time
    from pathlib import Path

    from traffictwin.env.policies import Ingress


    class Slow(Ingress):
        name = "slow"

        def place(self, request):
            Path("ready").touch()
            time.sleep(60)
            return super().place(request)
    """
)


@pytest.mark.skipif(not POSIX, reason="POSIX signals")
@pytest.mark.parametrize(
    ("signum", "returncode"),
    [(signal.SIGTERM, -signal.SIGTERM), (signal.SIGHUP, -signal.SIGHUP), (signal.SIGINT, 130)],
)
def test_a_stopped_process_removes_its_output_and_ends_as_the_signal_asks(
    tmp_path: Path, signum: int, returncode: int
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "slowpolicy.py").write_text(_SLOW_POLICY, encoding="utf-8")
    process = subprocess.Popen(  # noqa: S603 - fixed arguments
        [
            sys.executable,
            "-c",
            "from traffictwin.env.cli import app; app()",
            "run",
            "-o",
            "results/a/out",
            "--seeds",
            "1",
            "--policy",
            "s=always-offload/slowpolicy:Slow",
        ],
        cwd=work,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 120
        while not (work / "ready").exists():
            assert process.poll() is None, process.communicate()
            assert time.monotonic() < deadline, "the run never reached the policy"
            time.sleep(0.05)
        assert (work / "results/a/out").is_dir()
        process.send_signal(signum)
        _, stderr = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == returncode, stderr
    assert f"Stopped by {signal.Signals(signum).name}" in stderr
    assert "Traceback" not in stderr
    assert sorted(item.name for item in work.iterdir()) == ["ready", "slowpolicy.py"]
