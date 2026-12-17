# Trace a task and compare queue plans

[Inspect a recorded task](https://abdulla4akash.github.io/traffictwin-studio/#task/stressed_demand/queue/task-stressed_demand-0027) · [Compare a roadside upgrade](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90) · [Start the local app](demo_quickstart.md#install-and-launch)

TrafficTwin separates two questions. **Task timeline** shows what the source recorded. **Queue planner** runs a separate, simplified model to test how the same requests perform with different processors or offloading rules.

Both links open the synthetic browser demo. For an offline copy, extract the [example archive](../examples/TrafficTwin-demo.zip?raw=true) and open `TrafficTwin-demo/index.html`. The browser and ZIP use the same precomputed schedules. Use the installed app to change service assumptions, start partway through a recording or check a saved comparison.

## Read a task record

Open [task 27](https://abdulla4akash.github.io/traffictwin-studio/#task/stressed_demand/queue/task-stressed_demand-0027) in **Stressed demand**. The task arrived at 145.174 s. Adding the 250 ms deadline gives a due time of 145.424 s. The source marks it incomplete and supplies a drop reason. No completion latency is available.

The timeline shows vehicle `veh-007` and the declared execution target `rsu-1`. Both queue samples show four waiting. One is 25.174 s before this task arrived and the other is 4.826 s after it arrived. Neither sample measures the task’s own wait. The browser moves to the first available frame at or after the arrival, here 150 s. **Share task** copies a link to this record.

In the local app, choose **Home → Stressed demand → Replay variation** and enter `150` in **Timestamp jump (s)**. **Task timeline** starts with the latest matching arrival at or before the clock. Choose a task to pause at its exact arrival. Select a position on the plot to follow a vehicle, or use **Replay filters**. Choose **Show all vehicles** to clear the vehicle filter. The roadside filter controls charts and counts. A task’s queue always comes from its own declared target.

- **On time** includes completed tasks with latency equal to the deadline. **Late** requires a completed task with measured latency strictly above the deadline.
- Incomplete and untimed records remain separate. A calculated deadline is never a measured return time.
- Duplicate samples at one timestamp are marked ambiguous. Missing rows stay missing. An absent or incomplete execution-target contract disables queue matching for the run.
- **Download task record** includes the source fingerprint, identifiers and observations. Review identifiers before sharing files from your own runs.

## Compare the same requests

[Open the upgrade comparison](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90). In the local app, use **Replay variation** for **Stressed demand**, enter `284.661` in **Timestamp jump (s)** and turn on **Compare queue plans**. Leave **Apply changes from this task** off for the first comparison.

The original task, `task-stressed_demand-0052`, finished **on time** with recorded latency 405.638 ms. The model below compresses arrival gaps by a factor of 100 to create a queue. It uses the original 500 ms deadline. Its reference schedule and alternative both come from the model.

| Modeled duration for task 52 | Reference | Double speed at every RSU |
| --- | ---: | ---: |
| Upload | 60 ms | 60 ms |
| Queue wait | 487.478 ms | 66.298 ms |
| Computation | 291.667 ms | 145.834 ms |
| Return | 10 ms | 10 ms |
| **Total** | **849.145 ms** | **282.132 ms** |

The upgrade saves 567.013 ms in this example. Less waiting accounts for 421.180 ms of that change. The same upload and return costs appear on both sides.

![Queue planner with a 10-credit budget and a 90% target. Two timing bars show the wait and computation for the same request at the original and doubled speeds.](images/queue-planner.png)

### Plan under a budget

This example has 54 original tasks. The planner models the 28 vehicle-to-infrastructure (V2I) requests with explicit destinations. It excludes the other 26. Keep the nominal workload selected.

| Plan | Illustrative credits | On time, nominal | Lowest of five cases |
| --- | ---: | ---: | ---: |
| Reference | 0 | 11 of 28 | 11 of 28 |
| Local when feasible | 2 | 28 of 28 | 19 of 28 |
| Double speed at rsu-1 | 5 | 21 of 28 | 21 of 28 |
| Double speed at every RSU | 10 | 28 of 28 | 28 of 28 |

1. Set a **90%** target and **10** credits. The cheapest qualifying choice among the 14 tested plans doubles speed at both roadside units (RSUs).
2. Select **Local when feasible** and **Variation 4**. The nominal case alone would hide nine unsuccessful requests.
3. Reduce the budget to **5**. No tested plan meets the 90% target across all cases. Set the target to **65%**. Local processing qualifies at two credits. With a different alternative selected, choose **Inspect lowest-cost plan** to examine that option.
4. Open **All plans and costs** in the browser or **All tested plans and costs** locally. In the app, **Check every matched task** shows who gained or lost an on-time result. A faster task can still be late.
5. In the browser, choose **Share plan**. The link preserves the task, alternative, workload case, budget and target.

### Test arrival pace

How much closer together can these same requests arrive while the plan still meets the target? Choose **Stressed demand**, **Double speed at every RSU** and a 90% target. In the app, open **Arrival pace sweep** and choose **Run 7 paces × 5 cases**. In the [offline example](../examples/TrafficTwin-demo.zip?raw=true), expand **How closely can requests arrive?** under the plan results.

| Arrival pace | Reference minimum on time | Doubled speed minimum on time |
| ---: | ---: | ---: |
| 100× | 11 of 28 | 28 of 28 |
| 200× | 3 of 28 | 28 of 28 |
| 500× | 0 of 28 | 14 of 28 |

The model divides arrival gaps by each tested pace. It keeps the same requests, deadlines and five sets of work values. A 90% target requires 26 of these 28 requests to finish on time in every case. Rejections count against the target. Here 200× is the fastest passing pace tested, and 500× is the first failure. The model leaves intermediate values untested. Faster paces can sometimes pass again after a miss. Check the selected plan’s cost separately against the budget.

In the app, **Apply pace** recalculates the task breakdown at a tested setting. **Download pace sweep (CSV)** gives the on-time, late and rejected counts for each plan, pace and case. The sweep supports up to 2,000 infrastructure requests with at least two distinct arrival times. A simultaneous burst has no arrival gaps to vary.

### Allocate blocks by roadside unit

In the installed app, enable **Custom per-RSU allocation** under **Compare queue plans**. Keep the budget at 10 credits and each block at 5 credits. In **Stressed demand**, try two blocks at `rsu-1` and zero at `rsu-2`. Then assign one to each. Both choices spend 10 credits. Each block adds one unit of the original service speed at that RSU.

The table uses the selected workload case for per-unit successes, rejections and mean wait from upload to service. Rejected requests have no service start and do not enter that mean. **Lowest of five** is the minimum on-time count across cases. **Gained and lost task IDs** identifies requests whose outcome changed relative to the reference.

Choose **Suggest allocations** to try zero, one or two extra speed blocks at each unit. With the default 90% target and 10 credits, one block at each unit gets all 28 requests back on time in all five modeled cases. **Apply** fills in the controls. You can still edit the split or clear the suggestions.

The search ranks qualifying plans by cost. If no tested plan qualifies, it ranks by the fewest successes across the five cases, then nominal successes and cost. It checks every affordable allocation up to 20,000. Larger searches show how many plans were checked and may miss a better split. The offline explorer lists all affordable splits for its small examples under **Find the best split between roadside units**.

The fixed menu also includes other policies. Its lowest-cost label is separate from the speed-only search. Use **Download custom allocation** to save the inputs and schedules. Reopen the same source with the same settings, then choose **Check a saved allocation → Recalculate** to reproduce the file.

### Try a change partway through the run

In local **Replay**, select an infrastructure task and turn on **Apply changes from this task**. The model processes the earlier offers under the reference rules. Existing queues carry forward. Requests offered before the chosen time retain the original policy and service speed even if their uploads finish later. Simultaneous arrivals at the chosen time all get the change. The score includes only requests offered from that time onward.

At task 52 the reference queue is already busy. With the original settings and nominal work, doubling speed for new offers gives a modeled total of 703.312 ms. This still exceeds 500 ms. Only one V2I task remains in the scored interval. Switch the toggle off to compare the whole run again.

### Reproduce a saved comparison

Choose **Download comparison and schedules**. The JSON records the input fingerprint, modeled workload, assumptions, every plan’s counts, the scored interval, the selected case, both schedules and the IDs of requests that gained or lost an on-time result. Times in the schedules are integer microseconds from the first modeled offer.

Reopen the same source, expand **Check a saved comparison**, choose the original JSON and press **Recalculate and check**. TrafficTwin regenerates the file from the source and saved settings without changing the current controls. An exact match checks reproducibility. It cannot authenticate the sender or establish real-world validity. Editing the JSON, even reformatting it, changes its bytes. Use original downloads up to 8 MiB. The files include vehicle identifiers.

## Replay SUMO trajectories

In the installed app, open **Import SUMO → Replay SUMO trajectories**. Supply the matching [SUMO network](https://sumo.dlr.de/docs/Networks/SUMO_Road_Networks.html) and a vehicle-only [floating car data export](https://sumo.dlr.de/docs/Simulation/Output/FCDOutput.html). Confirm that they use the same Cartesian coordinates in metres.

To make a small recording, copy the three `square.*` inputs from the [TrafficTwin synthetic square](../src/traffictwin/integration/sumo_execution/scenario_synthetic_square/) into a fresh folder. With Eclipse SUMO 1.27.1 installed, run this command in that folder.

```bash
sumo -c square.sumocfg --seed 42 --begin 0 --end 120 --fcd-output positions.xml
```

1. Choose `square.net.xml` and `positions.xml`. **Busiest frame** selects the first frame with the most observed vehicles. The six-car example reaches this point at 25 s.
2. Select a marker or use **Vehicle on the map**. The map shows the supplied lane geometry and recorded points at their actual times. **Play** advances one frame per tick. Missing frames are never interpolated.
3. Pause and turn on **Model one request per vehicle**. Choose bytes, cycles and a deadline. The selected frame supplies vehicle IDs and time. The model adds one simultaneous hypothetical request per visible vehicle, with access to a single hypothetical RSU. Vehicle ID breaks ties. The recording supplies no computing tasks, connectivity measurements or observed deadlines.
4. For a saved comparison from this view, reopen the original pair of files before verification. Both file hashes and the frame number are recorded. A newly generated export can have a different timestamp in the XML header.

The viewer reads the pair in the app session and keeps the registry unchanged. It never runs a simulator. The [completed result importer](integration/sumo_output_adapter.md) still uses `tripinfo.xml` and `summary.xml`. The [controlled execution workflow](integration/sumo_controlled_execution.md) has its own checks.

### Find low-speed lanes

Choose **Find low-speed lanes** and set the window in source seconds, including both endpoints. A speed strictly below **Slow below (m/s)** counts as slow. For example, 2 m/s equals 7.2 km/h. Each vehicle in each recorded frame contributes one sample. The share uses valid speed samples on that lane, so 12 slow observations out of 30 give 40%. Raising **Minimum samples** excludes lanes with too little data.

The table ranks lanes first by slow share, then slow count, sample count and lane ID. It shows the leading ten lanes with slow samples. **Show on map** goes to one of the first 20 matching observations for a selected lane. **Download ranked lanes (CSV)** includes every qualifying lane, the selection criteria and both source hashes.

Uneven frame spacing affects the sample counts. Use these shares to locate observations. They cannot establish time spent in traffic, queue length, delay or cause.

### Supported recordings

Use small, two-dimensional networks with lane IDs, positive lengths and shapes. Each vehicle needs `id`, `lane`, `pos`, `x`, `y` and `speed`. Times must increase strictly. IDs must be unique within each frame. Use ordinary ASCII identifiers up to 160 characters. Geographic coordinates, nested vehicle data, pedestrians and XML document types are unsupported.

The viewer checks each position against the lane’s polyline, accounting for the declared lane length. Deviations over 4 m and positions beyond the lane’s end by more than 1 cm stop playback. This compatibility check can reject large lateral offsets. A successful check cannot prove two files belong together.

Each file is limited to 8 MiB, 100,000 elements and 16 levels of nesting. Use at most 50,000 lane vertices, 20,000 frames, 2,000 vehicles per frame and 50,000 vehicle observations.

## Model and limits

- **Workload.** Use a validated synthetic run with known execution targets, upload sizes and work cycles for every V2I task. The interactive planner supports up to 2,000 such tasks and 12 active RSUs. Other decisions stay outside the workload. A partial-evidence run cannot support the comparison.
- **Clock.** At 1× the model retains source spacing. Higher rates divide the gaps between offers. Deadlines, cycles, upload sizes and service rates retain their units. The model rounds offsets and deadlines to the nearest microsecond and rounds each service and upload time up to a whole microsecond.
- **Service.** Uploads proceed independently. One processor per RSU serves requests in order of upload completion. Ties use offer order, with task ID breaking equal arrival times. A job in service occupies a processor. Only waiting jobs use waiting spaces. Rejected requests remain in the denominator and have no computed or returned result.
- **Offloading.** The local option reserves work on each vehicle using nominal cycles. It selects local processing when the nominal finish fits the deadline. The execution schedule then applies the workload case. Local requests use no upload or return time.
- **Costs.** Each upgrade adds the initial processing speed to one RSU. Plans test one or two upgrades at one active unit or across all active units. Local processing has a single flat cost. Credits are illustrative. The search covers only the listed choices.
- **Cases.** Case zero uses nominal work. For each other case, hash `case:task_id` with SHA-256. Interpret the first four bytes as a big-endian unsigned integer. The multiplier in percent is 80 plus the remainder modulo 41. Round work up to a whole cycle. All plans see identical work for a given task and case. These deterministic checks of sensitivity do not establish confidence intervals or independent replications.
- **Scope.** Traffic stays fixed. The model omits radio contention, background work, forwarding, handovers and feedback from computing to traffic. It cannot establish why a real task was late or justify a real-world purchase.
