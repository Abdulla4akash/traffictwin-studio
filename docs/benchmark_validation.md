# Open-core software verification

Run these checks from the repository root with the checkout installed and the
locked development dependencies. Use CPython 3.12 on Linux for the reference
job. Keep the interpreter and dependencies fixed when comparing bytes.
Floating-point summation can differ across Python versions, including between
3.11 and 3.12.

```sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
.venv/bin/python scripts/benchmark_checks.py --check --report artifacts/benchmark.json
.venv/bin/python -m pytest -q tests/unit/test_env_validation.py tests/unit/test_env_core.py \
  -k 'validation or sojourn or mm1k or matches_the_studio_queue_model or run_bundle_is_valid' \
  --junitxml=artifacts/core.xml
```

Require both commands to succeed. Archive the JSON and JUnit XML together in
CSF CI. A missing artifact or failed command leaves verification incomplete.
The JSON covers replay and example freshness only. Read the JUnit cases for
the theory, planner, bundle validation and conservation results.

## What the replay checks

The [checker](../scripts/benchmark_checks.py) uses the first three seconds
of the synthetic `grid-small` scenario. Both policies always request offloading
and use fixed capacity. Placement uses ingress or least-loaded. For each of
seeds 1 through 5, the checker compares the full ordered task inputs across
policies. It runs the matrix twice in separate temporary directories and
compares the following bytes without normalising paths or line endings.

- The sorted, indented benchmark JSON and the Markdown rendered by the core.
- All files in ten run bundles per pass. Each must include a nonempty
  `manifest.yaml`, `seed.yaml`, `tasks.csv` and `infra_state.csv`.

The temporary bundles are discarded. A successful `traffictwin.benchmark_checks.v1`
report includes the benchmark with its scenario fingerprint, model version,
seed-level summaries and resampling settings, the Python and package versions,
comparison flags and SHA-256 digests. A mismatch fails the command and records
the error in the requested report. The byte comparison covers two runs within
one process. The digests allow comparisons between jobs with the same environment.

The [fixture table](../examples/bench_reference.md) uses 1,000 bootstrap
resamples. The [first policy table](../examples/bench_reference_first_policy.md)
comes from running [my_first_policy.py](../examples/my_first_policy.py) once
with its own ten seeds and defaults. The checker compares both Markdown files
with the checkout. After an intentional change, regenerate and review the diff.

```sh
.venv/bin/python scripts/benchmark_checks.py --write
```

Rates use all offered tasks, including drops as deadline misses. Latency uses
completed tasks only. Each table averages per-seed metrics, including the
per-seed 95th percentiles. Seeds are the paired units. Tasks within a run
share queues and cannot serve as independent replicates.

## What the tests establish

[Core tests](../tests/unit/test_env_core.py) use Poisson arrivals at one RSU,
zero network delay, seed 7 and 1,500 simulated seconds. Each server has a mean
service time of 10 ms. The first three cases check time in system, including
service. They do not measure waiting time separately.

| Queue | Arrivals/s | Reference | Relative tolerance |
| --- | ---: | --- | ---: |
| M/M/1 | 50 | Mean sojourn time from the spare service rate | 5% |
| M/D/1 | 50 | Pollaczek–Khinchine mean sojourn time | 3% |
| M/M/2 | 150 | Erlang C mean sojourn time | 5% |
| M/M/1/3 | 80 | Blocking probability with two waiting spaces and one server | 5% |

The Studio planner regression replays 400 explicit offers across three
single-server RSUs with fixed targets. It requires exact agreement on task
identity, upload time, admission, service start, compute finish, result
availability and deadline outcome. A separate test validates a run bundle
and compares selected Studio metrics with the simulator summary.

[Randomized tests](../tests/unit/test_env_validation.py) vary small synthetic
grids, demand, service capacity, waiting spaces and policies. Each generated
offer must appear exactly once as local, admitted offload or rejected offload.
They check completion and deadline accounting after draining the queues.
Forwarding can precede rejection and is counted separately.

These are synthetic regression checks. They provide no city calibration,
radio validation, external simulator agreement, published-paper reproduction
or evidence of real policy effectiveness. No E3 research workload is involved.

## Optional developer timing

```sh
.venv/bin/python scripts/benchmark_checks.py --performance
```

This times one call to `run_policy_set` for 3,600 simulated seconds with ten
RSUs, ten vehicles, 0.1 tasks per vehicle per second and workload seed 1.
Vehicles move at 10 m/s on a six-by-six grid with 200 m spacing and mobility
seed 0. The policy uses always-offload, ingress and fixed capacity. The timer
excludes scenario construction and file output. Elapsed time goes to the
terminal only. This smoke check has no timing threshold.
