# Step a local SUMO simulation from Python

Use `traffictwin.env.coupled_sumo.coupled_sumo` when a decision based on a
simulated position should influence the next movement. SUMO handles driving.
TrafficTwin exports the sampled positions for a separate, fixed-mobility
scheduling benchmark. For ordinary replay, [offline preparation](bring_mobility.md)
is sufficient.

## Try the synthetic square

Use an installed TrafficTwin package (editable is fine) in a POSIX virtual
environment with the optional `sumo` extra (from a checkout, run
`uv sync --locked --extra sumo`). The smoke check used Python 3.12,
libsumo and TraCI 1.27.1, and sumo-data and sumolib 1.29.0. Coupling uses the
wheel's SUMO engine. Offline preparation separately needs `sumo` on PATH.

Run from the checkout with a fresh output directory.

```python
from pathlib import Path

from traffictwin.env import load_fcd
from traffictwin.env.coupled_sumo import coupled_sumo

square = Path("src/traffictwin/integration/sumo_execution/scenario_synthetic_square")
output = Path("square-brake")
with coupled_sumo(
    square / "square.net.xml",
    square / "square.rou.xml",
    output,
    source="TrafficTwin synthetic square",
    terms="See synthetic square README",
    duration=3,
    seed=7,
    auto_rsus=2,
) as session:
    first = session.step()
    car = first.vehicles[0]
    braking = session.step(car.vehicle_id, speed_m_s=0)
    released = session.step()

trace = load_fcd(output / "trace.xml")
print(trace.fingerprint())
```

The first call advances SUMO once and returns a `Frame` labelled second 0,
following FCD time conventions. Each frame has `second` and an immutable tuple
of `vehicles`, sorted by ID. Each vehicle has `vehicle_id`, `x_m`, `y_m` and
`speed_m_s`. Empty frames are possible. Select at most one vehicle from the
previous frame and request a finite speed from 0 to 50 m/s. SUMO keeps its
safety and acceleration constraints, so requesting zero can mean gradual
braking. Repeat a request to maintain it. Omitting it or choosing a different
vehicle releases the previous override before stepping.

Call `step` exactly once per simulated second, in order, from one thread.
Only successful context exit with the full window and at least one vehicle
sample publishes the directory. An incomplete run or exception discards
temporary output and reaps the private process.

## Inputs and bounds

The [same XML filter and options](bring_mobility.md#what-preparation-accepts)
apply to both adapters. Provide a trusted local net and routes file, each at
most 128 MiB, and nonblank source and terms labels. Keep sensitive information
out of labels and IDs. Defaults are 60 seconds, seed 1 and four suggested
sites. Choose 2–86,400 seconds, seed 0–2,147,483,647 and 1–64 sites.
The session budget is 120 wall-clock seconds including Python decisions.
The deadline is checked during communication and shutdown. It cannot
interrupt caller code. Limits include 100,000 vehicles per frame, 512 UTF-8
bytes per ID, 8 MiB per encoded frame, five million samples and 512 MiB of FCD.

A fresh interpreter loads libsumo in a temporary directory and exchanges
data over an inherited Unix socket pair. No TCP listener, server address,
running instance, configuration file, plugin or policy loader is involved.
Use trusted inputs and installations. Process isolation protects the caller's
SUMO state and provides cleanup, without sandboxing native code.

## Replay and evidence

Keep the original files, TrafficTwin revision and dependency lock alongside
`provenance.json`. It records the input hashes, user labels, seed, duration,
step size, engine and binding versions, native extension hash, requested
speeds, suggested RSUs, FCD hash and parsed mobility fingerprint. Recreate
the session with the same inputs and settings under a new output name.
For each second from zero, pass the recorded `vehicle_id` and `speed_m_s`
for that second to `step`, or call `step()` if absent. Compare both output
hashes. Different builds can change trajectories.

`trace.xml` contains only time, ID and Cartesian metre positions sampled via
libsumo, at Python float precision. It can differ from rounded native FCD.
For example, the benchmark accepts the saved positions with an explicit site.

```sh
traffictwin bench run --fcd square-brake/trace.xml --duration 3 \
  --rsu 0,0 --seeds 1 --rate 5 --no-bundles --output square-bench
```

**SIMULATED_EXPLORATORY** applies throughout. Scheduling policies replay the
same positions and cannot change driving during that benchmark. The speed
interface provides no automatic feedback from the computing model, field
observations, calibration, operational control or research results.
