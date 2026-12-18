# Link and compute model

These are exploratory simulations (`SIMULATED_EXPLORATORY`). The equations below
describe the [first-party simulator](../src/traffictwin/env/simulator.py) and
[scenario parameters](../src/traffictwin/env/model.py). Parameter defaults are
modelling choices. The [manual timelines](../tests/unit/test_env_dynamics.py)
check arithmetic and accounting. They establish no deployment calibration or
research results.

## Formula sources and assumptions

* The distance law follows the one-metre reference in [Sun et al., equations 2 and 3](https://arxiv.org/pdf/1511.07311#page=2).
  TrafficTwin uses horizontal distance, omits the random shadowing term and rounds the
  free-space constant to 32.4 dB. The exponent is a scenario input.
* The [additive white Gaussian noise capacity formula](https://ocw.mit.edu/courses/6-451-principles-of-digital-communication-ii-spring-2005/a05a253379aba3efbd400e8b82dde603_midterm03solns.pdf#page=1)
  supplies the log term. The [room-temperature noise density](https://naic.nrao.edu/arecibo/phil/hardware/spectrumAnalyzer/spectrum-analysis-basics.pdf#page=46)
  sets the baseline. The efficiency cap, rate floor and snapshot timing are simulator assumptions.
* The service equations divide a task's work by its configured execution rate.
  The energy equation uses [the SI relationship between watts, joules and seconds](https://www.nist.gov/glossary-term/26261).
  Users supply the active power levels. The [reference implementation](../src/traffictwin/env/simulator.py)
  defines rounding, queue ordering and when each cost accrues.

## Upload rates

At creation the simulator checks each RSU's coverage against the held vehicle
position in metres. Explicit ingress pins one RSU at distance zero. The selected
rate stays fixed through any wait and upload. One decimal Mbps is one bit/µs,
so upload duration is `ceil(8 × size_bytes / mbps)` µs.

* `Link(model="fixed")` uses `fixed_uplink_mbps`.
* The default `log_distance` combines a one-metre free-space reference, a
  log-distance loss exponent and capped Shannon–Hartley spectral efficiency.
  In the equations below, d is distance in metres, f is carrier in GHz,
  n is the loss exponent, B is bandwidth in MHz, F is noise figure in dB,
  P is transmit power in dBm and C is the efficiency cap in bits/s/Hz.
  The simulator assumes −174 dBm/Hz noise density and a 1 Mbps floor.

```text
loss_dB = 32.4 + 10 n log10(max(1, d)) + 20 log10(f)
noise_dBm = -174 + 10 log10(B × 10⁶) + F
SNR = 10^((P - loss_dB - noise_dBm) / 10)
mbps = max(1, floor(B × min(C, log2(1 + SNR))))
```

* `Link(model="measured", source=identifier, samples=samples)` takes a
  scenario-wide tuple of `RateSample(time_us=..., mbps=...)` from the caller.
  Start at zero, increase integer times strictly and supply positive whole
  Mbps. The latest sample at or before creation applies to all covered RSUs,
  including after the last sample. No interpolation or inferred outages.
  Record the trace origin and version in `source`. The caller is responsible
  for measurement quality and deciding whether the rates already include contention.
* For Python replacements set `Link(model="custom", source=identifier)` and
  pass `link_model=` to `simulate` or `Simulation`. Implement
  `simulator.LinkModel` with matching `source` and a pure
  `rate_mbps(task, rsu, distance_m, seed) -> int` returning positive Mbps.
  Derive any randomness from the seed and stable task and RSU identifiers.
  Include implementation and settings digests in the identifier. The scenario
  fingerprint includes the identifier and supplied samples. It cannot verify
  custom code or reconstruct it from the identifier.

## Timing, contention and decisions

By default uploads are independent. Set `Link.shared_wait_limit_us` to a
nonnegative integer for one FIFO channel per ingress. Each nonempty upload
starts at the later of creation and channel release, in task order for ties.
A wait exceeding the limit yields `channel_busy` before transmission or
placement and leaves the channel unchanged. Zero bytes bypass the channel.
`upload_started_us` and `uploaded_us` bracket transmission only.

At upload completion t, `TaskOutcome.placement_request` retains the exact
immutable request handed to placement, including the RSU state at
`max(0, t - 1000 × state_age_ms)`. The difference from t is
`observation_age_us`. Same-time observations include changes already processed.
Both fields survive forwarding and queue rejection. Both are absent without
a placement decision.

Service takes `ceil(cycles / speed_mcycles_s)` µs by unit conversion.
Local work waits for the vehicle's single processor. At an RSU a free unit
starts immediately, otherwise work enters the bounded FIFO or gets
`queue_full`. Forwarding adds `1000 × backhaul_ms` µs before admission
and again after computation. Remote completion adds `1000 × return_ms` µs.
Success requires completion by arrival plus the relative deadline.

Set `Scenario.peer=PeerLink(range_m=..., mbps=...)` and use
`policies.PeerIfAvailable()` or return `VehicleView.peer` from a vehicle
policy. The nearest idle other vehicle in range at creation wins, breaking
ties by vehicle ID. It must remain present through computation. Its processor
is reserved from creation through upload and service at the local speed.
Peer uploads use an independent fixed rate. The built-in policy falls back
to local when no peer is offered. A `PeerOption` selects `decision="v2v"`
and `peer_id`. String choices still select V2I ingress. Peer tasks have no
RSU ingress, target, admission or placement. Offload share counts V2I and
V2V attempts over all tasks. Forward share counts forwarded choices over V2I
attempts only. Mobility never reacts to decisions. No packet scheduling,
interference, handover, mid-transfer range checks or migration is simulated.

## Scheduled admission outages

Set `outages` in a `bench run --model-config` JSON file or in a
[trace study](trace_studies.md). Times are integer microseconds since the start.

```json
{"outages": [{"rsu_id": "rsu-01", "start_us": 2000000, "end_us": 6000000}]}
```

This unit refuses new work at admission from 2 s inclusive to 6 s exclusive.
A request reaching this site during the closure gets `rsu_unavailable` once.
An upload can start before the outage and reach the unit during it. Coverage,
uplinks, forwarding and the compute capacity of accepted jobs remain unchanged.
Queued and running jobs drain. Intervals on the same unit may touch but cannot
overlap. Omitting the schedule preserves the original scenario fingerprint.

## Active energy and reproducibility

Supply `Scenario.energy=Energy(transmit_mw=..., vehicle_mw=..., rsu_mw=...)`.
These assumed active electrical powers are independent of RF power in dBm.
From energy = power × time, one mW × one µs equals one nJ.

* `transmit_energy_nj` is transmit power times upload duration.
* `compute_energy_nj` is executing processor power times service duration.
* `energy_nj` is their sum. Unused stages cost zero, so a queue rejection
  retains upload cost. All three are `None` with accounting disabled.

Waiting, idle, reception, backhaul and result delivery energy are excluded.
Active unit-seconds remain a separate capacity measure.

`Workload(split_streams=True)` separates per-vehicle arrival, class (including
payload size) and cycle draws. The default retains v1 draw order. Built-in links
need no random draws. The original preset fingerprints are unchanged. The policy registry also
exposes peer execution and [proactive scaling](scaling_baselines.md). For exact replay retain the scenario, seed, policy and simulator
source revisions, including any custom link implementation.
