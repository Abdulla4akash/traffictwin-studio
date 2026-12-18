# TrafficTwin examples

Start with a question. Each exercise is self-contained. All examples use synthetic data.

| Question | Example | Requires |
| --- | --- | --- |
| What changes when demand rises? | [Try TrafficTwin](https://abdulla4akash.github.io/traffictwin-studio/) · [Offline ZIP](TrafficTwin-demo.zip?raw=true) | A browser |
| Where did a task spend its time? | [Task record](https://abdulla4akash.github.io/traffictwin-studio/#task/stressed_demand/queue/task-stressed_demand-0027) · [Modeled queue comparison](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90) | A browser |
| Which requests contributed to P95 or arrived near a queue peak? | [Investigate a measurement](../docs/user_guide.md#investigate-a-measurement) | Offline ZIP or local app |
| How do I reopen a specific replay, task or plan? | [Save a view with notes](../docs/user_guide.md#save-a-view-in-the-offline-example) | Offline ZIP |
| What if the same requests arrive closer together? | [Test seven arrival paces](../docs/queue_planner.md#test-arrival-pace) | Offline ZIP or local app |
| Which lanes have the most slow observations? | [Explore low-speed samples](../docs/queue_planner.md#find-low-speed-lanes) | The local app and a network/FCD pair |
| How far does a fixed budget go? | [Compare queue plans](../docs/queue_planner.md#plan-under-a-budget) | A browser or local app |
| Can I follow vehicles on SUMO lanes? | [Replay a small recording](../docs/queue_planner.md#replay-sumo-trajectories) | The local app and a network/FCD pair |
| Can I reproduce the numbers in Python? | [First comparison](first_comparison.py) | TrafficTwin |
| How does placement affect on-time returns? | [Compare policies in Benchmarks](../docs/full_product_guide.md#uc16-compare-scheduling-policies) | The local app |
| How does service vary across districts and days? | [Local data guide](../docs/urban_studies.md) · [Four-day corridor](urban_corridor.py) · [Import SUMO positions](urban_from_sumo.py) · [Recompute estimates](reanalyse_urban_study.py) | TrafficTwin with Studio, standard library for reanalysis |
| How does upgrading a site compare with extending coverage? | [Five-day site study](../docs/siting_studies.md) · [Recompute matched effects](reanalyse_siting.py) | TrafficTwin with Studio, standard library for reanalysis |
| Does a policy work on different journeys? | [Trace study](../docs/trace_studies.md) · [Settings](trace_study.json) · [Fit a placement table](held_out_placement.py) | TrafficTwin |
| Does my scheduling policy beat a baseline? | [My first policy](my_first_policy.py) · [Open simulation core](../docs/open_core.md) | TrafficTwin |
| What happened during an incident? | [Replay a congestion incident](#replay-a-congestion-incident) | The local app |
| Can I build my own run? | [Create and replay a 13-vehicle scenario](#create-your-own-run) | The local app |
| Where did a number come from? | [Trace a metric](#trace-a-metric) | The starter workspace |
| Will TrafficTwin read SUMO output? | [Inspect completed SUMO output](#inspect-completed-sumo-output) | TrafficTwin, no SUMO runtime |
| How do I bring my own data? | [Try a data contract](#try-a-data-contract) | The local app |
| Can I compare more policies? | [Full library](standalone/README.md) | A separate workspace |

## Explore in a browser

[Open the demo](https://abdulla4akash.github.io/traffictwin-studio/) or extract [TrafficTwin-demo.zip](TrafficTwin-demo.zip?raw=true) and open `TrafficTwin-demo/index.html`. Select **Infrastructure bottleneck** and switch the trace to **Queue**. At 210 seconds, the sample at `rsu-1` shows 19 waiting tasks, against three in the baseline. The peak for the whole run is 25. Switch to **Partial evidence** to see how missing samples are handled.

[![TrafficTwin offline explorer showing stressed demand, metric changes and an interactive roadside load chart](../docs/images/offline-demo.png)](https://abdulla4akash.github.io/traffictwin-studio/)

Select **Stressed demand → Replay → Jump to incident**. Choose **Next** to reach 150 s or [open that frame directly](https://abdulla4akash.github.io/traffictwin-studio/#replay/stressed_demand/load/150/veh-002). Tap a marker or choose a vehicle under **Follow vehicle**. The table compares fleet events in the same time window for each run. **Play** advances through the saved frames and stops at the last sample. Press **Escape** to pause. These synthetic coordinates are illustrative. Read speeds from the saved measurements.

To share the selected time and vehicle, choose **Share replay → Copy link**. For a chart, click a sample or move the slider, then choose **Share view**. Try [the bottleneck queue at 210 seconds](https://abdulla4akash.github.io/traffictwin-studio/#compare/infrastructure_bottleneck/queue/210/veh-001) and [the same measurement with missing evidence](https://abdulla4akash.github.io/traffictwin-studio/#compare/partial_evidence/queue). The second link has no timestamp or vehicle because the example contains no position samples.

In the extracted **Stressed demand** example, select **22.2%** or **Inspect 42 incomplete tasks**. Choose `veh-007` and `task-stressed_demand-0027`. The task arrived at 145.174 s. **Replay both at 150 s** opens the next recorded frame. Change either vehicle independently, then use **Share replay** to keep both choices and the time. A file link requires another copy of the same explorer.

The archive contains the explorer, five HTML reports and a checksum manifest. It is built from a fresh synthetic workspace using [build_example_archive.py](../scripts/build_example_archive.py).

## Run your first comparison in Python

From a checkout with [uv installed](../docs/demo_quickstart.md#with-uv), run the example directly.

```bash
uv run --locked --python 3.12 python examples/first_comparison.py
```

The script creates two temporary bundles, validates them and passes their metrics to TrafficTwin's comparison engine. It prints the following result and removes the temporary files.

```text
Synthetic example · baseline → stressed demand
run-baseline-7: 31 of 33 tasks completed
run-stressed_demand-7: 12 of 54 tasks completed
Change in completion: -71.72 percentage points
```

## Replay a congestion incident

[Start the app](../docs/demo_quickstart.md#install-and-launch). On **Home**, select **Stressed demand** and choose **Replay variation**. Enter `150` in **Timestamp jump (s)**. Look for the congestion incident and the 11 task arrivals and three completions in the preceding 60 seconds. These are counts of events in that window. The completions can belong to earlier arrivals.

![Traffic replay paused at 150 seconds with the synthetic incident, recorded vehicle positions and six window counts](../docs/images/replay.png)

Open **Replay filters** and choose `veh-002` to see one path. Choose **Clear** and press **Play** to continue with all vehicles. [The replay guide](../docs/user_guide.md#replay) explains how to inspect later trip events and interpret gaps.

## Compare two schedules

Open [a modeled 500 ms deadline](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90). Read the timing bars for the same vehicle and request. Both plans spend 60 ms uploading and 10 ms returning the result. The reference takes 849.145 ms in total. Doubling roadside speed lowers the total to 282.132 ms. Expand **Stage times in milliseconds** to check the difference.

Choose **View task record**. The original run finished this task on time. The planner compresses arrival gaps by 100 to examine a separate stress case. [Follow the full walkthrough](../docs/queue_planner.md) to change the budget, start an upgrade later and verify the downloaded schedules.

## Create your own run

Open [Scenario Builder](../docs/user_guide.md#scenario-builder) in the sidebar. Leave **Baseline** selected. Change **Scenario ID** to `commuter-trial`. On **Traffic & incident**, set **Vehicle count** to `13` and press Enter. Check the output directory and click **Generate And Validate Bundle**. From the receipt, choose **Replay generated run**. The dataset selector should show 13 vehicles and no incident records.

Close and reopen the app, then choose **Home → Saved runs → Run · commuter-trial → Replay saved run**. Your original baseline still has 20 vehicles. To keep a second experiment, give it another ID. For a side-by-side comparison with a record of the settings you changed, use [What-If Studio](../docs/user_guide.md#what-if-studio).

## Trace a metric

Keep the bundles by running the CLI from the project root. Use the baseline’s completion rate to explore the calculation and the source rows.

```bash
uv run --locked traffictwin start --prepare-only
uv run --locked traffictwin provenance metric .traffictwin-demo/bundles/baseline task.completion.rate
uv run --locked traffictwin report compare .traffictwin-demo/bundles/baseline .traffictwin-demo/bundles/stressed_demand --output .traffictwin-demo/reports/compare.html
```

Open `.traffictwin-demo/reports/compare.html`. Under **Changed Seed Parameters**, find the change in demand multiplier from 1.0 to 1.65. Both runs use random seed 7. The [metric catalogue](../docs/metrics_catalogue.md) defines the measures and units.

## Inspect completed SUMO output

Choose **Import SUMO** in the app. It starts with the [public square example](../src/traffictwin/resources/examples/sumo/README.md). Open **Network** and select **Peak halting**. At 174.2 s, the XML shows 76 halting vehicles. Under **Trip records**, select **Never departed** to see why 142 source records yield 127 canonical trips. Check **Validation** before using **Import SUMO Results** to register the example locally. You can inspect the results without importing them.

From a source checkout you can run the same checks on the example files.

```bash
uv run --locked traffictwin integration sumo validate src/traffictwin/resources/examples/sumo
uv run --locked traffictwin integration sumo metrics src/traffictwin/resources/examples/sumo
```

For your own results, use the [source manifest and XML contract](../docs/integration/sumo_output_adapter.md). The separate [controlled synthetic run](../docs/integration/sumo_controlled_execution.md) needs a supported SUMO 1.27.x executable and explicit confirmation.

## Try a data contract

Use **Find a tool** to open **Data Contract Workbench**. Inspect the supplied [tasks CSV](../src/traffictwin/resources/examples/csv/external_tasks.csv) and review the column names, units and required fields. A suggested mapping must be confirmed before use. **Import runs** accepts a complete bundle directory or ZIP with its manifest. See the [bundle contract](../docs/data_contract.md).

For more advanced work, explore the [scenario mutation request](scenario_mutation_request.yaml), [sweep request](parameter_sweep_request.yaml) and [measurement imperfections](synthetic_measurement_imperfections.yaml). The earlier [small test fixtures](demo/README.md) use different run IDs and values.
