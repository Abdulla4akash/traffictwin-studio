# TrafficTwin Studio

**Compare traffic and edge-computing scenarios, then follow a result back to its source.**

TrafficTwin Studio is a local research workbench for traffic and vehicular edge computing (VEC). [Trace a high latency or queue peak](docs/user_guide.md#investigate-a-measurement) to individual requests, replay two runs together and [find roadside upgrades](docs/queue_planner.md#allocate-blocks-by-roadside-unit) that fit a budget.

[**Try TrafficTwin**](https://abdulla4akash.github.io/traffictwin-studio/) · [Compare queue plans](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90) · [Offline demo](examples/TrafficTwin-demo.zip?raw=true) · [First comparison](docs/demo_quickstart.md) · [First benchmark](docs/getting_started.md) · [Examples](examples/README.md) · [User guide](docs/user_guide.md) · [CLI](docs/reference/generated/command_index.md) · [Python API](docs/api_reference.md) · [All documentation](docs/index.md)

![The TrafficTwin workbench comparing baseline and stressed demand. The chart shows roadside load over five minutes and a table shows completion, latency, trip time and queue length.](docs/images/workbench.png)

[Replay the incident at 150 seconds](https://abdulla4akash.github.io/traffictwin-studio/#replay/stressed_demand/load/150/veh-002). The stressed run shows 11 arrivals and 3 completions in the last minute. The baseline shows 7 of each. Select a vehicle to follow it, then choose **Share replay** to send someone the same frame.

[Inspect a task that never finished](https://abdulla4akash.github.io/traffictwin-studio/#task/stressed_demand/queue/task-stressed_demand-0027). The timeline shows the nearest vehicle and queue samples, the deadline and the recorded reason. Then [test a roadside upgrade](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90) on the same set of requests. The [queue planner](docs/queue_planner.md) shows how upload, waiting, computing and return times change in a separate synthetic model.

The [live demo](https://abdulla4akash.github.io/traffictwin-studio/) uses six synthetic scenarios and five reports. To use it offline, extract the [demo ZIP](examples/TrafficTwin-demo.zip?raw=true) and open `TrafficTwin-demo/index.html`.

## Test a scheduling policy

Write a policy in a few lines of Python and compare it with the baselines on identical workloads. The [open simulation core](docs/open_core.md) runs with no simulator installed and reports a paired interval over matched seeds.

```bash
uvx --python 3.12 --from "git+https://github.com/Abdulla4akash/traffictwin-studio.git" traffictwin bench run --output my-first-benchmark
```

This command installs only the simulation core. Its output is simulated and exploratory. [Your first benchmark](docs/getting_started.md) changes one placement rule in about 15 minutes, and the [link and compute model](docs/link_and_compute_model.md) gives the equations behind each run. Start from [a first policy](examples/my_first_policy.py), or train one with the [Gymnasium environment](docs/open_core.md#train-with-reinforcement-learning).

Use a [trace study](docs/trace_studies.md) to repeat a placement comparison across
different vehicle journeys. Freeze the plan, vary how old the queue information is
and see whether the effect survives a change of link model or a service outage.

Have fleet GPS or simulated journeys? [Study a local corridor](docs/urban_studies.md)
with your own roadside sites, detector counts and district boundaries. Map changes
in on-time service, compare independent days and share a verifiable ZIP without
individual trajectories. The local Studio and CLI include a synthetic example.

Deciding between a new site and a capacity upgrade? [Compare site plans](docs/siting_studies.md)
on the same journeys. Split one recording into study windows, inspect coverage
before simulation and compare up to four alternatives including the reference.
The five-day example includes a standalone check of the results.

## Start locally

With [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git installed, run this command from the folder where you want to keep your work.

```bash
uvx --python 3.12 --from "traffictwin[studio] @ git+https://github.com/Abdulla4akash/traffictwin-studio.git" traffictwin start
```

The `studio` extra adds the app to the simulation core. Already have the source? From the folder containing `pyproject.toml`, use the locked dependencies. A source checkout includes Studio by default.

```bash
uv run --locked --python 3.12 traffictwin start
```

Open [127.0.0.1:8501](http://127.0.0.1:8501) if the browser does not open automatically. The first launch installs dependencies and prepares eight synthetic examples in `.traffictwin-demo/`. Later launches reuse that workspace. No SUMO installation, provider credentials or external datasets are required.

Prefer pip, Windows PowerShell or a server-free run? See [installation and troubleshooting](docs/demo_quickstart.md). The [full demonstration](docs/standalone_demo.md) adds the larger multi-policy examples.

## Your first comparison

In **Home**, leave **Stressed demand** selected. The two runs differ in workload and roadside capacity. Look at the completion counts as well as the percentages.

| Measurement | Baseline | Stressed demand |
| --- | ---: | ---: |
| Tasks completed | 31 of 33 (93.9%) | 12 of 54 (22.2%) |
| 95th percentile task latency | 308.1 ms | 458.8 ms |
| Peak queue | 3 tasks | 4 tasks |

Choose **Inspect 42 incomplete tasks** to find the requests behind the 22.2% completion rate. Pick one and select **Replay both** to follow it on a shared clock. The [investigation guide](docs/user_guide.md#investigate-a-task) follows one request from arrival to replay.

Choose **Open comparison → Changed inputs** to see what varied. Return to **Summary** to download the HTML report or JSON. Try **Partial evidence** next. A missing measurement stays unavailable.

These deterministic examples demonstrate the software. Several inputs change together, so the comparison cannot isolate a cause or predict city traffic.

## Work with your own data

| Goal | Where to start |
| --- | --- |
| Save a time and two vehicle choices for later | [Replay bookmarks and offline saved views](docs/user_guide.md#return-to-a-replay-moment) |
| Find where recorded vehicles slowed down | [Rank SUMO lanes and jump to a sample](docs/queue_planner.md#find-low-speed-lanes) |
| Check whether a plan handles closer arrivals | [Compare seven arrival paces](docs/queue_planner.md#test-arrival-pace) |
| Follow individual vehicles through an incident | [Replay example](examples/README.md#replay-a-congestion-incident) |
| Test offloading and roadside capacity | [Compare matched tasks under a budget](docs/queue_planner.md#plan-under-a-budget) |
| Run and reproduce a paired benchmark | [Benchmarks in Studio](docs/user_guide.md#compare-scheduling-policies) |
| Compare placement across independent traffic traces | [Freeze and run a trace study](docs/trace_studies.md) |
| Compare infrastructure changes on matched local journeys | [Compare site plans](docs/siting_studies.md) |
| Compare my own scheduling policy with baselines | [Open simulation core](docs/open_core.md) |
| Select vehicles on a SUMO lane map | [Replay network and floating car data](docs/queue_planner.md#replay-sumo-trajectories) |
| Create a new synthetic run | [Scenario Builder](examples/README.md#create-your-own-run) |
| Change demand, incidents or infrastructure | [What-If Studio](docs/user_guide.md#what-if-studio) |
| Save a SUMO recording or model demand across frames | [Playback projects and interval workloads](docs/user_guide.md#save-a-sumo-playback-project) |
| Send a custom comparison for offline exploration | [Interactive What-If export](docs/user_guide.md#export-an-interactive-comparison) |
| Continue after a restart | [Reopen saved runs and comparisons](docs/user_guide.md#reopen-saved-work) |
| Inspect completed SUMO runs | [SUMO output import](docs/integration/sumo_output_adapter.md) · [Controlled example run](docs/integration/sumo_controlled_execution.md) |
| Bring CSV, Parquet or a run bundle | [Data contract](docs/data_contract.md) · [Import examples](examples/README.md) |
| Understand a metric or missing value | [Metric catalogue](docs/metrics_catalogue.md) · [Provenance](docs/user_guide.md#provenance-explorer) |
| Share a portable demonstration | [Offline explorer](docs/deployment.md) |
| Work with an existing Manchester workspace | [Local setup and source limits](docs/v07_usage.md) |

## Project

Studio builds on [TrafficTwin](https://github.com/Abdulla4akash/traffictwin). It keeps the `traffictwin` Python package, command and workspace format. The platform grew out of an MSc dissertation at the University of Manchester. The accompanying [experimental study](https://github.com/Abdulla4akash/traffictwin-vec-research) separates queue capacity, admission and placement at roadside units, and found that dispatch granularity reversed the direction of its placement result. The software is a **v0.7.0 research prototype**. The local analysis tools and synthetic examples work independently of the optional simulator and data integrations. See [architecture](docs/architecture_current_release.md), [limitations](docs/limitations_and_future_work.md), [contributing](CONTRIBUTING.md) and [changelog](CHANGELOG.md).

TrafficTwin Studio is free to use under the [Apache License 2.0](LICENSE). If you use it in research, please cite it with [CITATION.cff](CITATION.cff). Some bundled data and documents keep their own terms. See the [third-party notices](THIRD_PARTY_NOTICES.md).
