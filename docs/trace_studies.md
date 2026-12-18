# Compare placement across traffic traces

Does a policy that uses queue lengths still help when the information is old? Try the
same requests at each age, then repeat on different vehicle journeys. A **trace** is
one set of journeys. A **workload seed** gives another draw of task arrivals and
requirements on those journeys.

All outputs carry `SIMULATED_EXPLORATORY`. The model is uncalibrated. This example
checks how the software works. It cannot establish how a real network performs.

If your traces have UTC timestamps and geographic coordinates, use
[local urban studies](urban_studies.md) for district-level effects, detector
comparisons, day blocks and a portable package. This guide covers the grid
and recorded FCD workflow under `bench`.

## Try a small study

With [TrafficTwin installed](getting_started.md), run these commands from a checkout.
Use new file and directory names each time. The example needs no downloads or SUMO.

```bash
traffictwin bench plan freeze --config examples/trace_study.json --output plan.json
traffictwin bench run --protocol plan.json --output study-results
```

The [settings](../examples/trace_study.json) compare ingress and least-loaded placement.
Three traces × one workload × two rules × two ages × two link models × two service
conditions gives 48 short simulations. They supply **three** independent units for
inference. With so few traces, even full agreement can leave the sign test inconclusive.

Open `study-results/study.md`. Read the baseline, denominator and primary measure
first. In `runs.csv` filter to one trace and seed. Its `tasks_sha256` stays constant
as the queue age, link, placement and outage change. The CSV includes counts, run
status and fingerprints. `study.json` also contains the paired estimates, individual
trace means, variance summaries and assumptions. `protocol.json` is the plan to replay.

In **Studio → Benchmarks → Trace study**, set the number of mobility traces and
workload seeds per trace. Choose a baseline, competing rules, queue ages, link models
and optionally an outage. Check the run count and task budget, select **Freeze plan**,
then **Run frozen study**. Inspect a single trace alongside the overall effect. If you
change the settings, Studio keeps the old results labelled with their original plan.
Freeze the revised design before running again. **Single trace** retains the existing
benchmark and run-bundle workflow.

For a quick exploratory sweep, the following command freezes and runs in one step.

```bash
traffictwin bench sweep --mobility-seeds 3 --seeds 2 --vehicles 4 --duration 10 \
  --axis state_age_ms=0,50,200,1000 --placement ingress --placement least-loaded \
  --variant independent --variant shared --output quick-study
```

## Set the design before comparing

Use `--config` with a settings file or pass sweep flags. Keep external files separate
from settings. A frozen protocol binds the ordered traces, simulator inputs, software
and model versions, policy table bytes and training declaration when supplied. The
runner checks these before invoking policies. A different setting requires a new plan.
A digest identifies content. Record the original protocol independently before looking
at results if the timing of the choice matters.

```bash
traffictwin bench plan freeze --config revised.json --parent plan.json \
  --amendment "Add a preselected 500 ms observation age" --output amended.json
```

Keep both versions. The new protocol has its own fingerprint, its parent fingerprint
and your reason. The report treats it as a possible post-evidence deviation. Changing
a JSON field under an existing fingerprint fails verification.

| Setting | Meaning |
| --- | --- |
| `mobility_seeds` | Distinct grid seeds, up to 40. Each generates a new set of vehicle paths. |
| `seeds_per_trace`, `first_seed` | Use 1–40 workload draws per trace. With first seed 1 and two draws, trace one uses 1 and 2, trace two uses 3 and 4. |
| `duration_s`, `vehicles`, `rate` | 10–300 seconds, 1–300 grid vehicles, 0.05–2 tasks per vehicle per second. |
| `policies` | Baseline first. Choose at least two of `ingress`, `least-loaded`, `power-of-two`, `random` and `learned`. Use a built-in baseline. |
| `ages_ms` | Up to ten increasing queue ages starting at zero, through 2,000 ms. Actual observations near the start can be younger. |
| `variants` | The first link model is the reference. Select one or more of the four models below. |
| `primary` | `on_time_rate`, `macro_on_time_rate`, `T1`, `T2` or `T3`. |
| `margin` | Optional absolute rate margin for equivalence. 0.02 means two percentage points. |
| `repetitions`, `resampling_seed` | 1,000–20,000 resamples and a deterministic seed. |
| `outages` | Optional service interruptions by site in integer microseconds. |

A study can request at most 4,096 runs, 40,000 expected tasks per run and 1,500,000
expected tasks in total. Compute capacity stays fixed, and covered vehicles offload
using the same vehicle rule throughout.

## Read the effects

- **Difference** is the alternative minus the baseline on matched workloads.
  Positive values mean a greater fraction of offered tasks returned on time. Drops
  and unfinished tasks stay in the denominator. The Markdown tables use percentage
  points. JSON and CSV rates use fractions.
- **Change** subtracts the advantage at 0 ms from the advantage at each later age.
  A shrinking advantage can remain positive. Observed sign changes bracket tested
  ages. A supported reversal also requires opposite directions at endpoints with
  intervals excluding zero and Holm-adjusted p-values at most 0.05. The exact
  crossing age remains unknown.
- **Uncertainty** uses one mean paired difference per trace. Workloads have equal
  weight within each trace and traces have equal weight overall. The 95% percentile
  bootstrap and two-sided sign flips use these means. With fewer than three traces
  the report omits intervals and tests. Sign flips are exact through 16 traces.
  Between-trace variance and pooled within-trace variance are descriptive.
- **Multiplicity** covers all alternatives at every age and their changes from
  fresh information for the primary measure on the first link model without
  outages. Unavailable tests keep their place in the Holm family. Other comparisons
  are exploratory. The optional paired t equivalence check is pointwise. It requires
  approximately normal trace means and a 90% interval strictly inside both margins.
- **Classes** use separate on-time and offered counts for T1, T2 and T3. The class
  mean weights the three rates equally. If a class is absent, its rate and the
  class mean are unavailable. A missing pair leaves that contrast unavailable.
  A workload with no offers remains in the report with status `no_offers`.

## Change the link or interrupt a unit

`independent` uses distance-based rates. `shared` also serialises uploads at each
ingress with a 100 ms waiting limit. `fixed-rate` and `fixed-shared` repeat those
two choices at 20 Mbps. For each age and service condition, inspect the individual
rankings and the number of models that agree with the first on each alternative's
direction. A tie is its own direction. Pairwise rank agreement scores matching
orders as +1, opposite orders as −1 and a tie in only one order as 0, then averages
across policy pairs. A missing estimate stays unavailable.

The example closes `rsu-01` to new admissions from 2 seconds inclusive to 6 seconds
exclusive. The unit keeps processing accepted jobs. A request that reaches the
closed destination during this interval is dropped once as `rsu_unavailable`.
Coverage and uploads continue. A service interruption is distinct from a radio
failure. See [timing and service](link_and_compute_model.md).

Each outage schedule also runs with all units available. Compare the same policy
with and without the outage in `outage_effects`. Window counts group tasks by
creation time across the union of scheduled intervals. Recovery covers arrivals
after the last interval ends. Admission is checked later, so the count of tasks
created in the window can differ from the number rejected during it.

## Use recorded traffic

Supply independently generated or collected [SUMO FCD files](bring_mobility.md)
in a consistent coordinate frame. Here is a command for two sites and two recordings.

```bash
traffictwin bench sweep --fcd a.xml --fcd b.xml --rsu 100,200 --rsu 500,200 \
  --axis state_age_ms=0,100 --output recorded-study
```

For a separate freeze, use `"sites": [[100, 200], [500, 200]]` in the settings
and omit grid seeds. Repeat the same `--fcd` arguments in the same order for both
freeze and run. Site order assigns `rsu-01`, `rsu-02` and so on. Duplicate traces and
identical simulated prefixes are refused even if the file or vehicle names change.
Different recordings can still be correlated. Establish independence in the design.

## Evaluate a learned placement table

```bash
python examples/held_out_placement.py trained
traffictwin bench run --protocol trained/protocol.json \
  --policy-artifact trained/placement_table.json \
  --policy-manifest trained/training_manifest.json --output held-out-study
```

The [teaching example](../examples/held_out_placement.py) fits one destination per
ingress on separate grid traffic. It records the table hash, training trace
identities, workload seeds, scenario digests and per-trace training rates. The table
uses `"format": "traffictwin.placement.v1"` and an `actions` object mapping every
ingress to a known destination. Only JSON data is read. The runner never imports a
policy from the file.

In Studio, choose `learned` as a compared placement rule and add the placement
table and training manifest before freezing. Replacing either file makes the current
plan stale. The report shows the descriptive gap alongside the overlap checks.

For another table on the command line, include `learned` after your baseline and supply both policy flags
to freeze and run. The Python helpers `build_training_manifest` and `check_holdout`
in `traffictwin.env.holdout` support other policy artifacts by SHA-256. The built-in
study runner executes the placement table format only.

Shared workload seeds, repeated training or tuning journeys, substantial matching
recording segments and mismatched artifacts block the declared evaluation. Without
a manifest the report says `unverified`. Read the unchecked items and partial matches.
Short recordings, resampling, coordinate changes and undisclosed tuning can defeat
overlap checks. The declaration cannot prove how the policy was trained.

The descriptive gap is the evaluation mean minus the declared training mean on
the first link model, with fresh information and all units available. Its bootstrap
resamples the two sets of traces separately and needs at least two on each side.
Use comparable conditions on both sides before interpreting this difference.
