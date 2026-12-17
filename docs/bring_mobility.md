# Bring local SUMO mobility to a benchmark

Use an installed TrafficTwin environment and a trusted local `sumo` executable on
`PATH`. Preparation runs SUMO once, offline. The separate benchmark reuses the
resulting positions for each scheduling policy. Neither step needs a scenario
download or an external evaluator.

When reading an FCD file directly, the benchmark rounds the inferred span up
to include the final partial second. For spans above 5,000,000 seconds, set
`--duration` explicitly. Check the time units and gaps before choosing a long run.

## Prepare a trace

For a small synthetic example, start in the TrafficTwin checkout.

```sh
square=src/traffictwin/integration/sumo_execution/scenario_synthetic_square
python -m traffictwin.env.sumo_inputs \
  --net "$square/square.net.xml" --routes "$square/square.rou.xml" \
  --source "TrafficTwin synthetic square" --terms "See scenario README" \
  --duration 60 --seed 1 --auto-rsus 4 --output mobility
```

For a city scenario, substitute your own self-contained network and route XML
and give the source revision and applicable terms reference. Both labels are
user-supplied and recorded verbatim. Keep paths, credentials and personal data
out of them. Use a new directory each time. If the demand refers to vehicle
types kept in a separate file, pass that file with `--vehicle-types` (see below).

The last line printed is a shell command for `traffictwin bench run`. Copy it to
use the suggested sites. It includes the trace path, duration, coordinates and
a new results directory named `benchmark`. For a known layout, replace the
suggestions with your own metre coordinates. For example, on the square run

```sh
traffictwin bench run --fcd mobility/trace.xml --duration 60 \
  --rsu 0,0 --rsu 100,100 --output benchmark
```

Read `benchmark/benchmark.md` and keep `benchmark/benchmark.json` with the
mobility directory. Start with a short window and `--seeds 1 --no-bundles`
for a smoke check on larger inputs. If a short run generates no tasks, use a
longer trace or explicitly choose a higher benchmark `--rate`. The SUMO seed
controls driving. Benchmark seeds control the scheduling workload.

## What preparation accepts

- One local, uncompressed `<net>` and one `<routes>` document, up to 128 MiB
  each. Use Cartesian metre coordinates. Ordinary lanes, junctions, connections,
  signal phases, turn restrictions, vehicle types, vehicles, routes, trips and
  flows are supported within the attribute list in
  [sumo_inputs.py](../src/traffictwin/env/sumo_inputs.py).
  Each top-level `<prohibition>` must describe a pair of edge movements.
  Projection metadata is restricted to simple markers and basic WGS84 UTM.
- An optional local `--vehicle-types` file (`vehicle_types=` in Python), up to
  128 MiB. Its root must be `<additional>` or `<routes>`. Include at least
  one vehicle type. Put each `<vType>` directly under the root or in a
  top-level `<vTypeDistribution>` group. Each group needs at least one
  `<vType>` and only accepts the `id` attribute. Types cannot have children.
  Every `vType` and distribution id must be non-empty, unique in the file and not
  also defined by a `vType` or `vTypeDistribution` in the routes. The same
  attribute list and rejections apply. In this file `vType` may also set
  `emissionClass`, limited to built-in names such as `HBEFA2/P_7_7`, `HBEFA3/...`,
  `Energy/...` or `zero` (no PHEMlight, dots or paths), and a plain decimal
  `lcCooperative`. Vehicles, routes, flows, stops, detectors, parameters, includes,
  nested distributions and distribution references are rejected. It is checked
  before SUMO starts, rewritten under an `<additional>` root and loaded as an
  additional file.
- The adapter rewrites supported elements into private temporary files. It drops
  schema hints and comments, rejects DTDs, includes, generic parameters, file
  and output directives and unsupported attributes, and never loads a
  `.sumocfg`. Use trusted inputs and binaries. The adapter restricts XML and provides
  no operating system sandbox.
- SUMO starts at second zero with a one-second step. Choose 2–86,400 seconds
  and an integer seed from 0 to 2,147,483,647. Vehicles must appear within the
  window. The process has a 120-second timeout and a polled 512 MiB FCD size
  limit. The existing FCD reader accepts up to five million vehicle samples.
  Reduce the window or demand if these bounds are exceeded.
- For unsupported scenarios with completed FCD, use `bench run --fcd` directly
  with evenly spaced positions and explicit sites. The Python helper
  `site_rsus(load_fcd(path), count=4)` also accepts an existing trace. Import
  `site_rsus` from `traffictwin.env.sumo_inputs` and `load_fcd` from `traffictwin.env`.

## Reproduction and limits

`trace.xml` keeps the FCD root and data, removing SUMO's timestamped preamble.
`provenance.json` records SHA-256 digests of the original files (with
`vehicle_types_sha256` only when a vehicle type file was given), resolved
executable and saved FCD, the parsed mobility fingerprint, settings, source,
terms and suggested sites. Keep the same SUMO installation and dependencies
for replay. Different builds can produce different trajectories. Record any
manual site changes alongside the report.

To match an FCD benchmark to its prepared input, compare
`scenario.mobility_sha256` in `benchmark/benchmark.json` with
`mobility_sha256` in `mobility/provenance.json`. The fingerprint covers
the parsed positions, times, step size and source label. Renaming the FCD
file changes its source label. Use `fcd_sha256` to check the original XML
bytes. Different source scenarios can produce the same positions, so keep
the provenance file with the report for the original input hashes and terms.
The benchmark reads only the FCD file you specify. It does not import nearby
metadata or verify the source licence.

Automatic siting considers at most 8,192 regularly spaced samples in vehicle
ID and time order. It starts at the first sample, then picks the point farthest
from its nearest selected site. Ties go to the earlier sample. Request 1–64
sites. Fewer are returned if candidate positions repeat. This heuristic uses
the full trace and default RSU settings. It cannot establish physical feasibility,
coverage, or an optimal layout.

Results are **SIMULATED_EXPLORATORY**. Positions are held between samples.
Scheduling decisions cannot change driving. Workload, radio and computing
assumptions remain those of the benchmark. A city network alone establishes
neither local calibration nor observed traffic conditions.
