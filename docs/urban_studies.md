# Compare roadside placement with local traffic data

Where does a change in scheduling help, and which parts of a corridor lose service?
Use the same journeys and task arrivals for each rule. Examine the fraction of
requests completed on time across the whole fleet, then inspect its distribution
by zone, time of day and serving area.

**All computing outcomes are simulated and exploratory.** The label
`SIMULATED_EXPLORATORY` stays on the study even when the journeys are observed.
A sample of buses describes those buses. Penetration alone cannot make it
represent other travellers.

To vary the infrastructure, [compare two to four site plans](siting_studies.md).
That workflow can also split one long recording into private traces for
reuse here.

## Start in Studio

From a source checkout run `uv run traffictwin start`. An installed wheel needs
the `studio` extra. Open **Benchmarks → Trace study → Local data**.

1. Select **Built-in synthetic example** and **Process example trace**. Review
   the ten input positions and 42 positions after interpolation.
2. Try the optional detector check. The two detectors have different roles.
   The fit and check results stay separate.
3. Choose **Check and freeze**. Inspect the number of traces, independent blocks,
   runs and expected tasks. Save the protocol before choosing **Run study**.
4. Change the queue age in **Condition**. Compare the weighted differences on
   the map with the actual denominators in the tables. One day supplies only
   one independent block, so the example has no interval.
5. Use **Prepare portable package** and download the ZIP. Use **Verify a package**
   to check it in a new session. A change to the inputs clears dependent results.

For your own data, choose **My local files** and download the six templates.
Process each recording separately. Choose **Use processed trace.json files** for
a set of recordings and check the numbered order against the contexts in
`settings.json`. Even identically named files have distinct content fingerprints.

To repeat a saved design with processed files, select **Use a saved protocol**. Supply the original
protocol and upload the processed traces in any order. **Check traces against
protocol** matches the content digests and restores the frozen order. A missing,
changed or duplicate input prevents a run. Review the match table before running.

Choose **Check disclosure** to screen for small counts before sharing. To
check the internal arithmetic of an exported study, use **Recalculate from
the package tables**. This checks the run grid, class and spatial counts and
recomputes the paired results from aggregates. It cannot authenticate the
private trajectories or certify that disclosure is safe.

**Keep mobility private.** Use a trusted local instance. The Studio server
receives uploaded files. Raw positions, detector records, converted CSV and
`trace.json` should stay in controlled storage. A processed trace still contains
individual movements. Review dates, labels, site locations, zone boundaries,
small counts and your data-use terms before sharing any result.

## Run the same workflow from a checkout

Use a fresh working directory for results or new output names. The commands
refuse existing outputs. Set `PROJ_NETWORK=OFF` to use local projection data.

```bash
export PROJ_NETWORK=OFF
uv run traffictwin study example --output inputs
uv run traffictwin mobility import --input inputs/mobility.csv \
  --manifest inputs/manifest.json --output private
uv run traffictwin mobility check --trace private/trace.json \
  --observations inputs/observations.csv --duration 20 --gate-width-m 10 \
  --output fit.json
uv run traffictwin study freeze --settings inputs/settings.json \
  --trace private/trace.json --sites inputs/sites.csv \
  --classes inputs/classes.csv --output protocol.json
uv run traffictwin study run --protocol protocol.json \
  --trace private/trace.json --output report.json
uv run traffictwin study export --report report.json --output study.zip
uv run traffictwin study verify study.zip
uv run traffictwin study audit study.zip --min-offers 5 --output audit.json
python examples/reanalyse_urban_study.py study.zip
```

The fabricated 20-second corridor uses two vehicles, two sites, two workload
seeds, two placement rules and two queue ages. Expect eight runs. Check
`private/qa.json` for input quality, `fit.json` for the separate detector
comparison and `report.json` for computing outcomes. The final
[standalone script](../examples/reanalyse_urban_study.py) uses only the Python
standard library to recompute paired trace means and weighted point estimates
from aggregate tables. It does not need the private trace or TrafficTwin.

For a second example, run a [four-day corridor](../examples/urban_corridor.py)
with two periods each day. Eight windows contribute four independent units.

```bash
uv run python examples/urban_corridor.py --output corridor.zip
uv run traffictwin study verify corridor.zip
python examples/reanalyse_urban_study.py corridor.zip
```

## Prepare a recording

Use UTF-8 CSV or Parquet with the four columns in order. Pick one geometry for
the file. The importer takes the coordinate system from the manifest.

| Manifest setting | Position columns | Meaning |
| --- | --- | --- |
| `coordinates: "xy"` | `vehicle_id,t_utc,x_m,y_m` | Easting and northing in the declared projected CRS, in metres |
| `coordinates: "lonlat"` | `vehicle_id,t_utc,lon,lat` | WGS 84 longitude then latitude in degrees, projected locally |

Use one clock format throughout a file. UTC text such as
`2026-01-05T08:00:01.250Z` and Unix epoch seconds are supported to microsecond
precision. Set `wall_clock_start_utc` to the UTC instant at second zero,
using whole seconds and a trailing `Z`. The example uses EPSG:32630. Choose
a local projected EPSG code in metres for your area and give all sites, grid
origins and detectors in the same coordinates. Web Mercator is refused.
Check a known landmark against the site map before interpreting results.

In `manifest.json` declare these fields as well.

| Field | Decision |
| --- | --- |
| `source_class` | Choose `observed`, `simulated` or `synthetic`. Freeze separate studies for each source. |
| `fleet_population` | Give a public, non-identifying population label. Keep the fleet and projected EPSG code constant within the study. |
| `penetration` | Supply the share sampled, strictly above zero and at most one, or `"unknown"`. The detector comparison requires a known share. |
| `terms_reference` | Record the applicable source terms privately. Only a digest of the reference goes into the protocol. |
| `gap_ceiling_s`, `step_s` | Specify the longest silence you will interpolate over and the regular sampling interval. The step cannot exceed the ceiling. |
| `speed_flag_mps` | Set a screening threshold appropriate for the fleet. Flagged segments stay in the data. |

Read the quality report before freezing. Identical duplicates count as drops.
Conflicting positions for one vehicle at one time stop import. Gaps longer
than the ceiling split the vehicle's presence into spans. No tasks arrive in
the missing interval. The importer interpolates within each span and counts
original samples that do not contribute to the grid separately. Kept plus
dropped equals input. Output counts can be larger because of interpolation.
The CLI accepts up to 64 MB of raw data per file, one million input positions
and 300,000 regular positions. Split longer recordings into meaningful windows.

### Use completed SUMO output

The [FCD converter](../examples/urban_from_sumo.py) accepts a completed,
georeferenced FCD XML file. Make a manifest with `source_class` set to
`simulated`. Set the clock to simulation second zero even if the first
record occurs later. For projected output, copy both signed numbers from
the network's [SUMO location and offsets](https://sumo.dlr.de/docs/Networks/SUMO_Road_Networks.html#location_and_offsets).
The converter subtracts them before writing the private position table.

```bash
uv run python examples/urban_from_sumo.py --fcd prepared/trace.xml \
  --manifest simulated.json --output positions.csv \
  --net-offset-x-m -523412.25 --net-offset-y-m -5931250.00
uv run traffictwin mobility import --input positions.csv \
  --manifest simulated.json --output simulated-trace
```

Replace the illustrative offsets with your network's values. For geographic
FCD output, use `coordinates` set to `lonlat` and replace the offset arguments
with `--geo`. Verify the coordinate mode and EPSG code against the original
network. An arbitrary unreferenced SUMO grid belongs in a
[plain trace study](trace_studies.md).

## Compare simulated mobility with detector measurements

Use `mobility check` on simulated or synthetic mobility before examining the
placement results. The `observations.csv` header is ordered.

```csv
detector_id,x_m,y_m,heading_deg,bin_start_utc,bin_s,count_veh,mean_speed_mps,quality,split
```

- Use one bin width and UTC boundaries aligned to the trace clock. A crossing
  at the start of a bin belongs to that bin. The end belongs to the next bin.
- A heading in degrees clockwise from grid north selects forward crossings of
  a line perpendicular to the heading. A blank heading counts entries into a
  disc. The gate width gives the line length or disc diameter in metres.
- Set `split` per detector. Use `fit` for tuning and keep `check` for independent
  inspection. Supply usable held-out bins. Only `good` rows take measured counts
  and optional speeds. Leave both values empty for `missing`, `suspect` and
  `imputed` rows. A missing bin stays unavailable.
- Check bin coverage, exclusions and any `TEMPORAL_MISALIGNMENT` warning before
  comparing errors. The diagnostic checks adjacent bins without correcting
  the clock. Inspect the original timestamps if it flags a possible shift.

Count estimates divide crossings by the declared penetration. Signed errors
subtract the measurement from the estimate. The output reports count errors,
speed errors in m/s, and GEH using hourly-equivalent flows. This is a
`DESCRIPTIVE_FIT` check of the input. It establishes neither detector
independence nor model validity. Record your split, gate width and rationale
alongside the separate fit file.

## Freeze the study design

Change the templates before freezing and keep the plan with the report.
Repeat `--trace` for each recording **in the same order** for both freeze and
run. The runner rechecks the protocol against the supplied traces. A digest
cannot establish when you chose a design. Use a dated registration if the
study calls for one.

| Input | Choices bound to the protocol |
| --- | --- |
| `sites.csv` | One row per roadside site. Set `site_id,x_m,y_m,coverage_m,units,max_units,unit_speed_mcycles_s,waiting_spaces`. Optional trailing `zone_id` must agree with the geometry. The placement comparison uses fixed compute capacity. |
| `classes.csv` | Optional table of `name,cycles,size_bytes,deadline_ms,weight`. Weights sum to one. Optional trailing `cycles_distribution` is `fixed` or `exponential`. Omitting the file uses the standard task classes. |
| `settings.json` | Set `duration_s`, `bin_s`, per-vehicle task arrival `rate` per second, workload seeds, ordered `policies`, queue ages and optional link variants and outages. The first policy is the baseline. |
| `contexts` | Give each trace a `recorded_date` matching its start in `time_zone`, a `day_type`, a `period` and a `block_id`. A date can belong to only one block. Related dates may share a block. |
| `weights` | Give every observed `day_type/period` a positive weight, with a total of one. Choose them for the target population before viewing the outcomes. |

For example, combine two periods with `{"weekday/AM": 0.6, "weekday/PM": 0.4}`.
Use the same block for all windows of one day. Avoid overlapping windows.
Dependence across days may require larger blocks. Increasing the number of
seeds improves the estimate within a window and leaves the number of blocks
unchanged.

### Choose one spatial partition

Keep `grid` in the settings for square cells. Give the lower-left origin
(`x_m`, `y_m`), `size_m`, `columns` and `rows`. Cells include their lower and
left edges. Row zero is the southernmost row. For named districts, remove
`grid` and pass `--zones districts.geojson` at freeze. Provide a WGS 84 GeoJSON
FeatureCollection with unique `properties.zone_id` and Polygon or MultiPolygon
geometry. Use longitude then latitude. Shared boundaries should have matching
vertices. Extraneous feature attributes are discarded. Reserve `outside` for
positions beyond the study areas or in holes.

Tasks are grouped by the vehicle position at creation. The ingress column
identifies the roadside site first reached. A task without ingress may run
locally. Site location, task origin and final execution location can differ.
Changing the boundaries or time bins can change the apparent pattern. Store
the partition you used and assess sensitivity with a separate plan.

### Fit the workload to the question

The urban path accepts 10 to 3,600 seconds and equal, complete bins, up to
40 traces (128 MB total), 64 sites and 16 workload classes. A grid may contain
up to 64 cells. Polygon files can describe up to 256 zones subject to geometry
limits. The runner also bounds total work to 4,096 runs, 40,000 expected
tasks per run and 1.5 million overall. Site updates, contrasts and the
150,000-row spatial table have separate limits. For a large design, first
reduce the number of conditions or widen the time bins. Document changes
to the study population or window.

## Interpret the estimates

The outcome is the fraction of all offered requests that finish by their
deadline, including dropped and unfinished requests in the denominator.
A difference of +0.03 means three percentage points higher than the baseline.

1. For each trace, seed, age, link variant and outage condition, subtract
   the baseline fraction from the alternative fraction. For a zone, sum the
   counts over ingress and bins before forming the fraction.
2. Average differences equally across seeds in a trace. Average trace means
   within each block and stratum. Give each block represented in a stratum
   equal weight.
3. Combine the stratum means using the declared weights divided by their
   sum to absorb rounding. Pooled counts in the time chart answer a separate
   descriptive question.

| Status | Interpretation |
| --- | --- |
| `available` | A paired 95% percentile bootstrap interval and a two-sided sign-flip test use independent blocks. |
| `too_few_blocks` | Fewer than three independent blocks. Read the point estimate only. |
| `incomplete_blocks` | The weighted point estimate is available. The weighted interval and test require every block to cover every stratum. |
| `zero_denominator` | At least one required paired run had no offers. The dependent estimate is unavailable. |

The two Holm families cover weighted overall comparisons and weighted zone
comparisons separately. Stratum tests are unadjusted. Intervals are pointwise.
A few blocks give limited resolution even when the software reports an
interval. The block assumption and the choice of target fleet remain the
researcher's responsibility.

## Inspect or share a package

| File | How to use it |
| --- | --- |
| `runs.csv`, `class_counts.csv` | Audit the offered, on-time and dropped task counts by matched run and task class. |
| `cells.csv` | Inspect zone, ingress, UTC and local time bin, counts and drop reasons. Include `outside` when reconciling totals. Blank ingress with positive offers means no ingress. A zero-offer cell has no rate. |
| `trace_means.csv`, `effects.csv` | Read paired differences, block counts, status and uncertainty. Empty `stratum` selects the weighted estimate. A blank numeric value denotes an unavailable quantity. |
| `zones.geojson`, `sites.geojson` | Open geographic layers in GIS software. Vertices are in WGS 84 longitude and latitude. The protocol retains the projected EPSG code. |
| `protocol.json`, `methods.json`, `qa.json`, `limitations.txt` | Inspect inputs, weights, units of analysis, quality checks, assumptions and the evidence label. |
| `datapackage.json`, `checksums.sha256` | Inspect [Data Package](https://datapackage.org/standard/data-package/) field types, units, resource hashes and the package member checksums. |

For a choropleth in QGIS, filter `effects.csv` to `scope = zone`, blank
`stratum`, one policy, one age, one link variant and one outage setting.
Check for a single row per zone before joining to `zones.geojson` on
`zone_id`. Use a diverging scale centred on zero for `mean`. Give unavailable
values their own symbol and report `outside` separately. Never treat multiple
rows from one zone as independent replications.

The default ZIP contains CSV tables. Add `--parquet` for a second copy of
each table with types and units. For a release, give **both** an accurate
`--publication-date YYYY-MM-DD` and `--license` with a short public identifier
or usage statement to include [RO-Crate metadata](https://www.researchobject.org/ro-crate/specification/1.3/root-data-entity.html).
Omit both for a working copy. Export creates a local file and publishes nothing.

Keep the exact ZIP intact for verification. `study verify` checks membership,
checksums, schemas, protocol and report digests and canonical encoding in
memory. Verification is sensitive to software versions. Use the original
TrafficTwin checkout and, for Parquet, the PyArrow version recorded in
`datapackage.json`. The standalone
script can read the CSV copy without PyArrow. Compare the report digest to a
trusted independent record to establish that you have the intended study.
Checksums alone cannot authenticate authorship or establish scientific validity.
