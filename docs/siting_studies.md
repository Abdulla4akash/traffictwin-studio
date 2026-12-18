# Compare roadside site plans on the same journeys

Would extra capacity at the existing sites help more than adding a site?
Compare two to four plans on the same journeys and simulated task arrivals.
Hold the placement rule fixed to isolate the infrastructure change. Look at
service in each area alongside the time vehicles spent in range of a site.

**Every outcome is simulated and exploratory.** The study describes a declared
fleet under a per-vehicle Poisson workload and circular coverage areas. It cannot
establish radio quality, changes in travel behaviour or a city-wide effect.
Use a trusted local installation. The Studio server receives uploaded files.

## Try the five-day example

Open **Benchmarks → Trace study → Site plans** in the local Studio. Use the
built-in synthetic example. Three shuttles travel along a short corridor.

1. Choose **Prepare windows**. Check 900 input positions, ten windows and five
   day blocks. Confirm **I have reviewed these windows**.
2. Leave **Compare every pair of plans** off for the first pass. Choose
   **Freeze site plans**. Save the protocol, support table and resolution
   summary. Check which zones are out of range and where support is thin.
3. Choose **Run site plans**. Start with the `ingress` placement rule. Compare
   `upgrade` and `extension` with `baseline`. Choose a morning or evening
   estimate to see the corresponding counts. Read the zone map beside the
   site table. A task that ran locally will never enter the queue at a site.
4. Choose **Check disclosure**, then **Prepare package**. Use **Verify a
   package** to check the downloaded ZIP. Only share aggregates after reviewing
   the data-use terms, exact locations, dates, labels and small counts.

The example has two 30-second periods on each of five weekdays. The morning
has weight 0.6 and the evening 0.4. Both periods on a day belong to the same
block. Ten windows × three plans × two rules × one seed give **60 runs**.

| Plan | What changes | What to check |
| --- | --- | --- |
| `baseline` | Two small sites cover the west and centre | Look for local execution in the east. |
| `upgrade` | More and faster units plus larger waiting rooms at the same sites | Check admissions and queue rejections within existing coverage. |
| `extension` | A third site with extra capacity also covers the east | Compare local offers, forwarding and queueing. Coverage and capacity both change. |

The example includes 2,630 offers per plan when both rules are counted.
The two rules replay the same workload. Summing them counts each offered task
twice. The baseline and upgrade each have 886 local offers across those runs.
The extension has none. These numbers describe the synthetic fixture.

## Reproduce it from a checkout

Run from the repository root with Python 3.11 or 3.12 and uv. The commands
create a private working directory outside the checkout. Each output needs a
new name. Keep this shell open for the second comparison below.

```bash
set -eu
umask 077
uv sync --locked --extra studio
repo="$PWD"
export PATH="$repo/.venv/bin:$PATH" PROJ_NETWORK=OFF
study="$(mktemp -d)"
cd "$study"
printf 'Study files are in %s\n' "$study"
traffictwin siting example --output inputs
traffictwin mobility window --input inputs/mobility.csv \
  --manifest inputs/manifest.json --windows inputs/windows.csv \
  --time-zone Europe/London --output private
traffictwin siting freeze --settings inputs/settings.json \
  --windows-dir private --sites baseline=inputs/baseline.csv \
  --sites upgrade=inputs/upgrade.csv --sites extension=inputs/extension.csv \
  --classes inputs/classes.csv --groups inputs/zone_groups.csv --output frozen
traffictwin siting run --protocol frozen/protocol.json \
  --windows-dir private --output report.json
traffictwin siting export --report report.json --output plans.zip
traffictwin siting verify plans.zip
python -I -S "$repo/examples/reanalyse_siting.py" plans.zip
traffictwin siting audit plans.zip --min-offers 5 --output audit.json
```

The [standalone script](../examples/reanalyse_siting.py) uses the Python
standard library. It reconstructs paired point estimates and missing values
from `cells.csv` and the frozen design and compares them with `trace_means.csv`
and `effects.csv`. Expect 96 effect rows and 320 trace means. The example has
24 unavailable effects because nothing visits the `outside` zone or its
corresponding group. A missing denominator stays missing.

### Compare the extension directly with the upgrade

Choose this design before examining outcomes in a real study. The default
compares every alternative with the first plan. With **Compare every pair of
plans** or `--pairwise`, each later plan is compared with each earlier one.
In Studio choose `extension` and set **Compared with** to `upgrade`. The
comparison uses the paired task counts. Subtracting endpoints of the two
baseline intervals would ignore the shared observations.

```bash
traffictwin siting freeze --settings inputs/settings.json \
  --windows-dir private --sites baseline=inputs/baseline.csv \
  --sites upgrade=inputs/upgrade.csv --sites extension=inputs/extension.csv \
  --classes inputs/classes.csv --groups inputs/zone_groups.csv \
  --pairwise --output all-pairs
traffictwin siting run --protocol all-pairs/protocol.json \
  --windows-dir private --output pairs.json
traffictwin siting export --report pairs.json --output pairs.zip
traffictwin siting verify pairs.zip
traffictwin siting audit pairs.zip --min-offers 5 --output pairs-audit.json
python -I -S "$repo/examples/reanalyse_siting.py" pairs.zip
```

The three contrasts use the same 60 runs, with 144 effect rows and 480 trace
means. This example runs the two designs separately to demonstrate the
difference between their frozen protocols. A single all-pairs analysis computes
every contrast from one set of runs. The Holm adjustment includes all three
pairs in the declared family. Check the `reference` **column** for each row.

The synthetic example shows why the rule matters. With `ingress`, the
extension is 36.4 percentage points below the upgrade. With `least-loaded`,
it is 6.0 points above it. Both adjusted p-values are 0.375. This example
helps test the comparison and does not establish which plan to build.

## Plan your recording

Use the [mobility fields, coordinate systems and site definitions](urban_studies.md)
from the single-plan workflow. Start with the templates in `inputs/`. Replace
the synthetic manifest, sites, workload and recording together. Declare the
fleet, source class and clock honestly. A detector check is a separate
descriptive comparison of movements. It cannot validate simulated service.

* **Recording.** Use UTF-8 CSV or Parquet. Put UTC timestamps or epoch seconds
  in `t_utc`. Set the manifest's `wall_clock_start_utc` to the recording origin.
  Keep rows within the following 31 days. The importer allows 64 MB and one
  million rows. Give the site and grid coordinates in the manifest's metric CRS.
* **Windows.** Declare 1–40 disjoint windows in local wall time with an IANA
  time zone. Each must contain samples and have the same duration, 10–3,600
  seconds. The importer rejects ambiguous or nonexistent daylight-saving
  starts. The start belongs to the window and the end belongs to the next
  window if one starts there. Windows never borrow positions across an edge.
* **Blocks.** Assign every local date to one block, including dates touched
  across midnight. Group days too if you expect dependence. Declare the
  weights for the day type and period combinations in settings. More seeds
  reduce sensitivity to simulated workload noise. They cannot add independent days.

```csv
window_id,start_local,duration_s,day_type,period,block_id
w01,2026-01-12T08:00:00,30,weekday,AM,day-1
w02,2026-01-12T17:00:00,30,weekday,PM,day-1
```

Keep the entire `private/` folder under access control, including its audit
and QA files. Check that `input_rows = window_rows + outside_rows` in
`window-audit.json`. Review `edge_truncated_spans` and within-window gaps.
The numbered traces follow window-file order. With the audit present, the
CLI checks their hashes against that order. Freezing also checks the contexts.
An explicit series of `--trace` arguments must follow the declared order.

## Check support before running

The frozen `support.csv` describes each plan, window, origin zone and time bin.
`span_s` sums represented vehicle seconds. `covered_s` counts the subset within
at least one nominal coverage disc. Overlaps count once. `expected_tasks` is
the rate times represented seconds for one pass. Multiple vehicles can supply
more seconds than the bin width. A gap supplies no vehicle time.

`low_support` marks cells with fewer than `min_spans` distinct presence spans.
Set the threshold in v2 settings or with `--min-spans`. A vehicle can contribute
several spans. A span can cross many cells. Check the geography and the
resolution of the data before freezing the final design.

For a supplied polygon partition use `--zones zones.geojson` and remove the
grid from settings. To pool areas, supply `--groups` with up to four complete
partitions. Each set must assign each named zone exactly once. The software
adds `outside` as a separate group. The bundled example uses this mapping.

```csv
zone_id,group_set,group
r00c00,corridor,served
r00c01,corridor,served
r00c02,corridor,east_gap
```

The analysis adds counts within each group before forming fractions. This
gives the on-time fraction of tasks in those areas. It has no population
weights. Group differences cannot identify the effects on individuals.

## Read differences and uncertainty

An effect of +0.03 is **three percentage points** higher on-time service.
Every offer stays in the denominator, including drops. Under each fixed rule,
queue age, link variant and outage setting, the calculation subtracts the two
on-time fractions at each matched seed. It averages seed differences within a
trace, traces within each block and stratum, then blocks within a stratum.
The declared weights combine strata. Pooled task counts in the descriptive
tables can give a different number.

* Fewer than three independent blocks give point estimates only. If some
  blocks lack a stratum, the weighted interval and test are unavailable.
  A stratum may still have its own estimate. Independence is an assumption.
* The two-sided sign-flip test enumerates assignments through 16 blocks.
  The theoretical floor is `2 / 2^B` for B complete blocks. For larger samples
  the Monte Carlo floor is `1 / (repetitions + 1)`. Ties can raise the floor.
* Read `resolution.json` for the number of tests and minimum adjusted p-value
  for the overall family, the zone family and each grouping separately.
  Unavailable comparisons remain in the family. Period-specific p-values are
  unadjusted. Intervals are pointwise and can be imprecise with few blocks.
* In the reference example five blocks give a raw floor of 0.0625.
  The Holm floors are 0.25 overall, 1.0 across zones and 0.75 for the
  corridor grouping. Even a pointwise interval excluding zero cannot establish
  a 5% adjusted result here. These bounds describe resolution. They cannot predict power.

## Follow tasks through the system

| Table | Reading |
| --- | --- |
| `runs.csv`, `class_counts.csv` | Per-run totals and counts by task class. Check matched workload hashes. |
| `cells.csv` | Offers by creation zone, bin and ingress. `offered_local` counts local execution and `offered_v2i` counts vehicle-to-infrastructure offers. |
| `service.csv` | Local execution, channel failures and in-flight residual by run. Local offers plus channel failures, in-flight tasks and site arrivals account for all offers. |
| `site_load.csv` | Counts by execution target and **creation** bin. Forwarded arrivals are a subset. Arrivals equal admissions plus rejections from full queues or unavailable sites. |
| `busy_unit_s` and `utilisation` in `site_load.csv` | Service time falls in the **clock** bin where the work ran. Utilisation divides busy unit-seconds by fixed units times bin seconds. The clock stops at the horizon even if a queued task finishes later. |

The Studio page supports up to 400 runs and 200,000 expected tasks. The CLI
allows up to 4,096 runs and 1.5 million expected tasks across plans, with
additional limits on cells, site updates, resampling work and file sizes.
Consider wider bins or fewer predeclared conditions for larger studies.

## Verify and share responsibly

`siting verify` checks the canonical package bytes, embedded reports, service
balances, support and paired calculations. The standalone script checks point
estimates only. Neither reconstructs private movements, verifies authorship
or independently validates field measurements. Retain the original digest
separately. `siting audit` adds a disclosure inventory in plan order without
repeating the site and plan labels. Review all releases together because
overlapping tables can reveal small groups by subtraction.

The ZIP includes exact site and zone geography, time information, the
protocol, aggregate reports, method descriptions and checksums. Keep raw
recordings, private windows, identifiable labels and sensitive locations
out of shared material. If necessary, coarsen the design and rerun the study.
Use [the single-plan guide](urban_studies.md) and `study verify` for v1 study
packages.
