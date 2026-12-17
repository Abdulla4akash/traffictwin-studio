# TrafficTwin benchmark: grid-small

**SIMULATED_EXPLORATORY.** Simulated, exploratory output from the TrafficTwin open core. Vehicle positions are an input and never react to computing decisions. Each uplink has its own channel: there is no radio contention, interference, fading or handover. Vehicle-to-vehicle offloading, energy and task migration are not modelled. The model is checked against queueing theory only; it is not calibrated to any city or deployment.

- Scenario: Synthetic 800 m street grid, 80 vehicles, 4 roadside units, moderate load.
- Seeds: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 (10 matched runs for each policy set)
- Baseline: `ingress`

| Policy set | Vehicle / placement / scaling | On time | Dropped | Mean ms | P95 ms | Unit-seconds |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `ingress` | always-offload / ingress / fixed | 0.649 | 0.058 | 283.8 | 912.7 | 480 |
| `mine` | always-offload / shortest-queue / fixed | 0.885 | 0.000 | 175.3 | 611.7 | 480 |

## On-time rate against `ingress`

| Policy set | Mean difference | 95% interval | p-value |
| --- | ---: | --- | ---: |
| `mine` | +0.236 | +0.226 to +0.245 | 0.002 |

Differences are the policy set minus the baseline on the same seeds. The intervals are not adjusted for the number of policy sets. Seeds vary the workload and the draws of random policies, not the street layout or the vehicle paths.
