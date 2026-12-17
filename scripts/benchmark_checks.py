"""Verify synthetic open-core outputs in a source checkout."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import runpy
import sys
import tempfile
import time
from collections.abc import Sequence
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from traffictwin import __version__, env
from traffictwin.env.bundle import write_run_bundle

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
REFERENCE = EXAMPLES / "bench_reference.md"
FIRST_POLICY = EXAMPLES / "bench_reference_first_policy.md"
SEEDS = range(1, 6)
POLICIES = (env.PolicySet("ingress"), env.PolicySet("balanced", placement="least-loaded"))
BUNDLE_FILES = ("manifest.yaml", "seed.yaml", "tasks.csv", "infra_state.csv", "decisions.jsonl")


def _json(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _run(root: Path) -> dict[str, bytes]:
    grid = env.SCENARIOS["grid-small"]()
    scenario = env.Scenario(
        name="grid-check",
        description="Synthetic development fixture, first three seconds of grid-small.",
        duration_s=3,
        mobility=grid.mobility,
        rsus=grid.rsus,
        workload=grid.workload,
        link=grid.link,
    )
    workloads: dict[int, tuple[env.Task, ...]] = {}

    def save(policy: env.PolicySet, seed: int, result: env.RunResult) -> None:
        tasks = tuple(item.task for item in result.outcomes)
        if not tasks or result.seed != seed or workloads.setdefault(seed, tasks) != tasks:
            raise ValueError(f"unmatched workload for {policy.name} seed {seed}")
        write_run_bundle(result, root / policy.name / f"seed-{seed}", label=policy.name)

    report = env.run_benchmark(
        scenario, POLICIES, SEEDS, repetitions=1000, on_run=save, rank_metric="on_time_rate"
    )
    if report["seeds"] != list(SEEDS) or [row["name"] for row in report["policy_sets"]] != [
        policy.name for policy in POLICIES
    ]:
        raise ValueError("benchmark omitted or reordered seeds or policy sets")
    files = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    for policy in POLICIES:
        for seed in SEEDS:
            for filename in BUNDLE_FILES:
                key = f"{policy.name}/seed-{seed}/{filename}"
                if not files.get(key):
                    raise ValueError(f"missing or empty bundle file {key}")
    files["benchmark.json"] = _json(report)
    files["benchmark.md"] = env.benchmark_markdown(report).encode()
    return files


def _example() -> bytes:
    output = io.StringIO()
    with redirect_stdout(output):
        runpy.run_path(str(EXAMPLES / "my_first_policy.py"), run_name="__main__")
    return output.getvalue().rstrip().encode() + b"\n"


def _verify(write: bool) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as work:
        first = _run(Path(work) / "first")
        second = _run(Path(work) / "second")
    for name in sorted(first.keys() | second.keys()):
        if first.get(name) != second.get(name):
            raise ValueError(f"repeat differed at {name}")

    references = {REFERENCE: first["benchmark.md"], FIRST_POLICY: _example()}
    for path, content in references.items():
        if write:
            path.write_bytes(content)
        elif not path.is_file() or path.read_bytes() != content:
            raise ValueError(f"stale or absent {path.name}, regenerate with --write")
    return {
        "benchmark": json.loads(first["benchmark.json"]),
        "matched_workloads": True,
        "byte_identical": True,
        "passes": 2,
        "bundles_per_pass": len(SEEDS) * len(POLICIES),
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in first.items()},
        "examples": {
            path.name: hashlib.sha256(data).hexdigest() for path, data in references.items()
        },
    }


def _performance() -> None:
    mobility = env.grid_mobility(
        vehicles=10, blocks=6, spacing_m=200, speed_m_s=10, duration_s=3600
    )
    rsus = (*env.grid_rsus(6, 200), env.Rsu(rsu_id="rsu-10", x_m=400, y_m=400))
    scenario = env.scenario_from_mobility(
        "hour-check",
        mobility,
        rsus,
        duration_s=3600,
        arrival_rate_per_vehicle_s=0.1,
        description="Synthetic developer timing check.",
    )
    start = time.perf_counter()
    result = env.run_policy_set(scenario, POLICIES[0], 1)
    elapsed = time.perf_counter() - start
    print(
        f"3600 simulated seconds, {len(rsus)} RSUs, {len(result.outcomes)} tasks, "
        f"{elapsed:.6f} seconds elapsed"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="compare generated Markdown to checkout")
    mode.add_argument("--write", action="store_true", help="refresh both Markdown examples")
    parser.add_argument("--report", type=Path, help="write validation JSON")
    parser.add_argument("--performance", action="store_true", help="time one synthetic hour")
    args = parser.parse_args(argv)
    if not (args.check or args.write or args.performance):
        parser.error("select --check, --write or --performance")
    if args.report and not (args.check or args.write):
        parser.error("--report requires --check or --write")
    if args.report and args.report.resolve() in {REFERENCE.resolve(), FIRST_POLICY.resolve()}:
        parser.error("--report cannot replace a reference example")
    if args.check or args.write:
        report = {
            "schema": "traffictwin.benchmark_checks.v1",
            "scope": "synthetic software verification only",
            "python": platform.python_version(),
            "traffictwin": __version__,
            "mode": "write" if args.write else "check",
        }
        try:
            report.update(_verify(args.write))
            report["status"] = "passed"
        except (ValueError, OSError, RuntimeError) as exc:
            report.update(status="failed", error=str(exc))
            print(exc, file=sys.stderr)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_bytes(_json(report))
        if report["status"] == "failed":
            return 1
        print("Matched workloads, identical benchmark and run bundles, examples current.")
    if args.performance:
        _performance()
    return 0


if __name__ == "__main__":
    sys.exit(main())
