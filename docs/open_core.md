# Open simulation core

Use the open core to test a scheduling idea for vehicular edge computing. Write a policy in a few lines of Python, run it against the baselines on identical workloads, and read a paired comparison with an interval. Then open any run in Studio to see where the time went.

All output from the core is **simulated and exploratory**. Each report and run bundle carries the label `SIMULATED_EXPLORATORY` and the limits listed [below](#model-and-limits).

The core installs from a checkout or from GitHub. TrafficTwin is not published on PyPI. A plain install gives `traffictwin bench` and `traffictwin city`. Add the `studio` extra for Studio and the other commands, `rl` for the learning environments and `sumo` for stepping SUMO from Python. [Your first benchmark](getting_started.md#install-the-core) gives the commands.

## Run a comparison

```bash
traffictwin bench run --output my-first-benchmark
```

This runs three baseline policy sets on the `grid-small` scenario with ten matched seeds. It takes a few seconds. The directory then holds:

| File | Content |
| --- | --- |
| `benchmark.md` | The summary table and the paired comparison |
| `benchmark.json` | Every number, each seed, the method and the scenario fingerprint |
| `result-card.json` | The ranking, equivalence and power results. Written only with `--rank-metric` |
| `runs/<policy set>/seed-<n>/` | One run bundle for each run. Open it in Studio or with `traffictwin bundle validate` |

A policy set name may use letters, digits, `.`, `_` and `-`. Use `--no-bundles` to write only the report files. `traffictwin bench scenarios` and `traffictwin bench policies` list what is built in.

Each run bundle holds `manifest.yaml`, `seed.yaml`, `tasks.csv`, `infra_state.csv` and `decisions.jsonl`. The decision file has one header line and one line per task. Each line records the vehicle decision, ingress, target, upload times, the load state that placement saw with its age, and every later lifecycle time. The header carries the SHA-256 of the seed, task and infrastructure files, and the manifest carries the digest of the decision file.

### How the output directory is written

The run claims the output name at once by creating it as an empty directory. It builds every file in a hidden staging directory named `.<output>-` plus a random suffix, in the same parent. When all files are complete, the staging directory replaces the empty claim in one rename. An existing path is never reused, so choose a new name for every run.

After an error, an exception raised in your policy, or SIGINT, SIGTERM or SIGHUP, the run removes its staging directory, the empty claim and any parent directories it created while they are still empty. Everything that existed before the run stays untouched.

SIGKILL and power loss end the process before it can clean up. They leave the empty claim and the hidden staging directory. A later run with the same name stops and reports both. Check that no run still uses them, then delete them yourself or pick another name. TrafficTwin never deletes them for you.

## Write a policy

A policy is a small class. This one sends each task to the roadside unit with the fewest tasks.

```python
from traffictwin import env


class ShortestQueue:
    name = "shortest-queue"

    def reset(self, scenario, seed):
        pass

    def place(self, request):
        best = min(request.state, key=lambda rsu: (rsu.busy + rsu.queued, rsu.rsu_id))
        return best.rsu_id


report = env.run_benchmark(
    env.SCENARIOS["grid-small"](),
    [
        env.PolicySet("ingress", placement="ingress"),
        env.PolicySet("mine", placement=ShortestQueue),
    ],
    seeds=range(1, 11),
)
print(env.benchmark_markdown(report))
```

The complete file is [examples/my_first_policy.py](../examples/my_first_policy.py). Its report for the ten seeds is kept in [bench_reference_first_policy.md](../examples/bench_reference_first_policy.md). The [verification script](benchmark_validation.md#what-the-replay-checks) regenerates that file and fails when the copy in the checkout differs. Those numbers describe one synthetic scenario.

A plain function also works when the policy keeps no state between tasks. Give the slot `decide(view)`, `place(request)` or `units(time_us, state)` as a function.

From the command line, name your class or function as `module:Class` or `module:function`. The current directory is searched last, so put `my_policy.py` there. Only load code you trust.

```bash
traffictwin bench run -o out --policy ingress=always-offload/ingress \
  --policy mine=always-offload/my_policy:ShortestQueue
```

### The three decisions

A policy set has three slots. Fill one and keep the baselines for the others.

| Slot | Decides | Method | Baselines |
| --- | --- | --- | --- |
| Vehicle policy | Run the task on the vehicle, upload it to a unit, or hand it to a nearby vehicle | `decide(view)` returns `None`, a unit ID or the offered `view.peer` | `always-local`, `always-offload`, `local-if-feasible`, `random-offload`, `peer-if-available` |
| Placement | Which roadside unit serves an uploaded task | `place(request)` returns a unit ID | `ingress`, `least-loaded`, `power-of-two`, `random` |
| Scaling | How many compute units each roadside unit runs | `units(time_us, state)` returns a mapping or `None` | `fixed`, `max`, `reactive`, `proactive` |

Every policy also has a `name` and a `reset(scenario, seed)` method. The baselines in [policies.py](../src/traffictwin/env/policies.py) are short and are meant to be copied. [Simulated RSU scaling baselines](scaling_baselines.md) explains `reactive` and `proactive`. A peer is offered only when the scenario sets a peer link, as shown in the next section. Without one, `peer-if-available` runs every task locally.

## Change the model from the command line

Pass a JSON file with `--model-config` to change the model without writing Python. Unknown keys and wrong types are rejected before anything runs. This file asks for a 50 ms load-state delay, a two-second scaling delay, a peer link and active energy accounting.

```json
{
  "state_age_ms": 50,
  "scaling_delay_s": 2,
  "peer": {"range_m": 150, "mbps": 30},
  "energy": {"transmit_mw": 200, "vehicle_mw": 5000, "rsu_mw": 20000}
}
```

```bash
traffictwin bench run --output study --seeds 5 --model-config model.json \
  --policy ingress=always-offload/ingress/fixed \
  --policy balanced=always-offload/least-loaded/proactive \
  --policy peer=peer-if-available/ingress/fixed
```

The accepted keys are `state_age_ms`, `scaling_delay_s`, `control_interval_s`, `local_speed_mcycles_s`, `link`, `peer`, `energy` and `split_streams`. A `link` object replaces the whole link, so state every field you want to keep away from its default. Measured rates go in JSON as `{"model": "measured", "source": "...", "samples": [{"time_us": 0, "mbps": 12}]}`, and `shared_wait_limit_us` turns on one shared upload channel per ingress. A custom Python link model needs the Python API. [Link and compute model](link_and_compute_model.md) gives every equation and field. Runs that use any of these options carry a longer limitations statement in the report and bundles.

## Rank, test equivalence and plan seeds

Add `--rank-metric` to rank every policy set on matched seeds. It accepts `on_time_rate`, `drop_rate`, `mean_latency_ms`, `p95_latency_ms` or `unit_seconds`. With a ranking you can also ask for an equivalence test and a sample-size plan against the baseline.

```bash
traffictwin bench run --output study-card --seeds 5 \
  --policy ingress=always-offload/ingress/fixed \
  --policy balanced=always-offload/least-loaded/proactive \
  --rank-metric on_time_rate --equivalence-margin 0.05 \
  --power-effect 0.02 --target-power 0.8
```

The run writes `result-card.json` and adds a ranking section to `benchmark.md`. Each complete matched seed has equal weight. A seed with a missing value leaves the ranking unavailable. Equivalence uses a paired t TOST with a symmetric margin in the metric's own units and needs at least three seeds. The power plan uses a two-sided normal approximation with the paired standard deviation of these seeds as the pilot value, and reports the number of seed pairs needed for the target power. Margins and effects must be positive, and at most 1 for rates. The card records the method, its inputs, the scenario digest and a digest of the report without the card. Choose the margin and effect from your own reasoning before you run. The same methods for registered Studio runs are described in [policy ranking](n_way_ranking.md), [equivalence testing](equivalence_testing.md) and [power analysis](power_analysis.md).

## Compare across traffic traces

The [trace study workflow](trace_studies.md) varies the vehicle paths as well as the
workload. Use it to compare fresh and delayed queue information, placement rules,
service interruptions and uplinks. The study reports paired effects by task class,
trace-level intervals and Holm-adjusted tests for the primary comparison family.
A [worked example](../examples/held_out_placement.py) fits a placement table and
checks for overlap between training and evaluation.

## Reopen runs in Studio

With the `studio` extra installed, open a completed benchmark directory directly.

```bash
traffictwin start study
traffictwin start study --prepare-only
```

The second command lists the runs and checks them without starting a server. Before Studio starts, the command checks the layout and SHA-256 digests of every run bundle and its `decisions.jsonl`. Studio then opens a read-only replay and never imports policy code. A benchmark written with `--no-bundles` has no runs to open. A core-only install prints the command that adds Studio from the same source. [Your first benchmark](getting_started.md#reopen-runs-in-studio) walks through one task in Studio.

## Train with reinforcement learning

Install the optional dependency, then use the [Gymnasium](https://gymnasium.farama.org/) environment for the placement decision. From a checkout:

```bash
uv sync --extra rl
```

Or install from GitHub with pip:

```bash
pip install "traffictwin[rl] @ git+https://github.com/Abdulla4akash/traffictwin-studio.git"
```

```python
from traffictwin.env.gymnasium_env import PlacementEnv

environment = PlacementEnv("grid-small")
observation, info = environment.reset(seed=1)
observation, reward, ended, truncated, info = environment.step(environment.action_space.sample())
```

One step is one uploaded task. The action is the index of the serving unit. The reward is +1 for each uploaded task that returns on time and -1 for each one that is late or dropped, given when the outcome is known. One episode is one run of the scenario. To report a trained agent, wrap it as a placement class and run `run_benchmark` on seeds that it did not train on.

The same extra provides a PettingZoo environment where every vehicle chooses between local work and upload at each control tick. [Learning with the open simulator](learning.md) covers it and the contextual bandit in [learn_placement.py](../examples/learn_placement.py). The extra also installs NumPy for the optional [coverage filter](vectorized.md) used through the Python step API.

## Use recorded vehicle positions

The core reads SUMO floating car data (FCD). Vehicle positions are an input, so SUMO need not be installed.

```python
from traffictwin import env

trace = env.load_fcd("fcd.xml")
scenario = env.scenario_from_mobility(
    "my-city",
    trace,
    (env.Rsu(rsu_id="rsu-01", x_m=450, y_m=300), env.Rsu(rsu_id="rsu-02", x_m=900, y_m=300)),
    duration_s=600,
)
```

Or from the command line: `traffictwin bench run -o out --fcd fcd.xml --rsu 450,300 --rsu 900,300`.

Three guides go further. [Bring local SUMO mobility](bring_mobility.md) runs a local `sumo` once with `traffictwin bench prepare-sumo`, saves the trace with its provenance and suggests roadside unit sites. [Public SUMO city inputs](city_sources.md) lists four pinned public scenarios that `traffictwin city fetch` downloads and verifies. [Step a local SUMO simulation](coupled_sumo.md) lets Python change a vehicle's speed each second through the `sumo` extra and saves the positions for a later benchmark. In every case the benchmark replays fixed positions, so scheduling never changes driving.

## How runs are compared

For one seed, every policy set sees exactly the same vehicles and the same tasks. A difference between two policy sets on one seed is therefore a paired difference. The report gives:

- the mean paired difference, policy set minus baseline;
- a paired percentile bootstrap interval for that mean (10,000 resamples, fixed resampling seed);
- a two-sided paired sign-flip test. It is exact up to 16 seeds.

These are the methods that the Studio matched-seed study uses, and a test checks that both give identical numbers. With fewer than three seeds the report gives the mean only. The intervals are not adjusted for the number of policy sets. A seed sets the workload and the random draws of any random policy. It does not change the street layout or the vehicle paths, so an interval describes workload variation on one scenario.

## Model and limits

Time is kept in whole microseconds. One run is a pure function of the scenario, the seed and the policies.

| Part | Model |
| --- | --- |
| Vehicles | Positions come from a trace: a seeded walk on a street grid, or recorded FCD. They never react to computing decisions. |
| Tasks | Each vehicle creates tasks as a Poisson process while it is present. A task has a class, a size in bytes, a workload in CPU cycles and a deadline. |
| Local computing | One first-come, first-served processor on each vehicle. |
| Uplink | A vehicle can upload to any roadside unit within range. By default the rate comes from a log-distance path loss and a capped Shannon rate at the position where the task is created, and each upload has its own channel. Optional fixed or measured rates and one shared channel per ingress are available. The rate is held for the whole upload. |
| Peer execution | Optional. A task can run on the nearest idle vehicle in range over a fixed-rate link. |
| Roadside unit | Identical compute units, first come first served, no preemption, with a bounded waiting room. A task that finds the room full is dropped. |
| Forwarding | The placement can move a task to another unit. It pays a fixed backhaul delay on the way there and on the way back. |
| Observed load | The placement can be given load information that is a fixed number of milliseconds old (`state_age_ms`). |
| Scaling | Unit counts change at control ticks, after a fixed delay (`scaling_delay_s`). A unit that is removed finishes its current task first. |
| Energy | Optional. Assumed active power times upload and service time for each task. |

The model leaves out interference, fading, handover, packet scheduling, task migration during service and failures of running jobs. Scheduled admission outages are available through `outages` in the model configuration. Waiting, idle and backhaul energy are excluded. The scaling cost is reported as active unit-seconds. [Link and compute model](link_and_compute_model.md) states each option exactly.

### What the model is checked against

The tests in [tests/unit/test_env_core.py](../tests/unit/test_env_core.py) compare the simulator with results that are known exactly:

| Check | Expected value | Tolerance |
| --- | --- | --- |
| M/M/1 mean time in system | 1 / (μ − λ) | 5% |
| M/D/1 mean time in system | Pollaczek–Khinchine formula | 3% |
| M/M/2 mean time in system | Erlang C formula | 5% |
| Mean queue wait for M/M/1, M/D/1 and M/M/2 | Expected time in system minus mean service time | 5% |
| M/M/1/K loss probability | Closed form | 5% |
| Studio queue model | Every upload, start, finish and return time of 400 tasks, given in arrival order, is identical | Exact |
| Bundled demo workloads | Exact task times for baseline and stressed-demand V2I offers at two arrival paces | Exact |
| Studio metric engine | Task counts, drop rate, mean and P95 latency of a written bundle agree | Exact to rounding |

The Studio queue model is the public `traffictwin.synthetic.queue_lab.run_queue` function. [Open-core software verification](benchmark_validation.md) lists the commands and the replay check. The model is not calibrated to any city, radio deployment or hardware. Do not present its output as a measurement.

## Relation to the rest of TrafficTwin

The core is the package `traffictwin.env`. The base install brings only Pydantic, defusedxml, PyYAML and Typer, and the core never imports the Studio application. Studio reads the run bundles that the core writes. Imported evidence from external evaluators keeps its own admission and provenance rules. The core leaves those rules unchanged, and its output is not admitted evidence.
