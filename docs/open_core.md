# Open simulation core

Use the open core to test a scheduling idea for vehicular edge computing. Write a policy in a few lines of Python, run it against the baselines on identical workloads, and read a paired comparison with an interval. Then open any run in Studio to see where the time went.

All output from the core is **simulated and exploratory**. Each report and run bundle carries the label `SIMULATED_EXPLORATORY` and the limits listed [below](#model-and-limits).

## Run a comparison

```bash
traffictwin bench run --output my-first-benchmark
```

This runs three baseline policy sets on the `grid-small` scenario with ten matched seeds. It takes a few seconds. The directory then holds:

| File | Content |
| --- | --- |
| `benchmark.md` | The summary table and the paired comparison |
| `benchmark.json` | Every number, each seed, the method and the scenario fingerprint |
| `runs/<policy set>/seed-<n>/` | One run bundle for each run. Open it in Studio or with `traffictwin bundle validate` |

A policy set name may use letters, digits, `.`, `_` and `-`. The directory appears only when the whole benchmark has finished. Use `--no-bundles` to write only the two report files. `traffictwin bench scenarios` and `traffictwin bench policies` list what is built in.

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

The complete file is [examples/my_first_policy.py](../examples/my_first_policy.py). On the ten seeds it prints:

| Policy set | On time | Dropped | Mean ms | P95 ms |
| --- | ---: | ---: | ---: | ---: |
| `ingress` | 0.649 | 0.058 | 283.8 | 912.7 |
| `mine` | 0.885 | 0.000 | 175.3 | 611.7 |

The on-time rate rises by 0.236, with a 95% interval of 0.226 to 0.245. These numbers describe the synthetic scenario only.

From the command line, name your class as `module:Class`:

```bash
traffictwin bench run -o out --policy ingress=always-offload/ingress \
  --policy mine=always-offload/my_policy:ShortestQueue
```

### The three decisions

A policy set has three slots. Fill one and keep the baselines for the others.

| Slot | Decides | Method | Baselines |
| --- | --- | --- | --- |
| Vehicle policy | Run the task on the vehicle or upload it, and to which unit | `decide(view)` returns `None` or a unit ID | `always-local`, `always-offload`, `local-if-feasible`, `random-offload` |
| Placement | Which roadside unit serves an uploaded task | `place(request)` returns a unit ID | `ingress`, `least-loaded`, `power-of-two`, `random` |
| Scaling | How many compute units each roadside unit runs | `units(time_us, state)` returns a mapping or `None` | `fixed`, `max`, `reactive` |

Every policy also has a `name` and a `reset(scenario, seed)` method. The baselines in [policies.py](../src/traffictwin/env/policies.py) are short and are meant to be copied.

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
| Uplink | A vehicle can upload to any roadside unit within range. The rate comes from a log-distance path loss and a capped Shannon rate at the position where the task is created. It is held for the whole upload. Each upload has its own channel. |
| Roadside unit | Identical compute units, first come first served, no preemption, with a bounded waiting room. A task that finds the room full is dropped. |
| Forwarding | The placement can move a task to another unit. It pays a fixed backhaul delay on the way there and on the way back. |
| Observed load | The placement can be given load information that is a fixed number of milliseconds old (`state_age_ms`). |
| Scaling | Unit counts change at control ticks, after a fixed delay (`scaling_delay_s`). A unit that is removed finishes its current task first. |

Not modelled: radio contention, interference, fading and handover; vehicle-to-vehicle offloading; energy; task migration during service; failures. The scaling cost is reported as active unit-seconds only.

### What the model is checked against

The tests in [tests/unit/test_env_core.py](../tests/unit/test_env_core.py) compare the simulator with results that are known exactly:

| Check | Expected value | Tolerance |
| --- | --- | --- |
| M/M/1 mean time in system | 1 / (μ − λ) | 5% |
| M/D/1 mean time in system | Pollaczek–Khinchine formula | 3% |
| M/M/2 mean time in system | Erlang C formula | 5% |
| M/M/1/K loss probability | Closed form | 5% |
| Studio queue model | Every upload, start, finish and return time of 400 tasks, given in arrival order, is identical | Exact |
| Studio metric engine | Task counts, drop rate, mean and P95 latency of a written bundle agree | Exact to rounding |

The model is not calibrated to any city, radio deployment or hardware. Do not present its output as a measurement.

## Relation to the rest of TrafficTwin

The core is the package `traffictwin.env`. It needs only the Python standard library, Pydantic and defusedxml, and it does not import the Studio application. Studio reads the run bundles that the core writes. Imported evidence from external evaluators keeps its own admission and provenance rules; the core does not replace them and its output is not admitted evidence.
