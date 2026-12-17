# TrafficTwin benchmark: grid-check

**SIMULATED_EXPLORATORY.** Simulated, exploratory output from the TrafficTwin open core. Vehicle positions are an input and never react to computing decisions. Each uplink has its own channel: there is no radio contention, interference, fading or handover. Vehicle-to-vehicle offloading, energy and task migration are not modelled. The model is checked against queueing theory only; it is not calibrated to any city or deployment.

- Scenario: Synthetic development fixture, first three seconds of grid-small.
- Seeds: 1, 2, 3, 4, 5 (5 matched runs for each policy set)
- Baseline: `ingress`

| Policy set | Vehicle / placement / scaling | On time | Dropped | Mean ms | P95 ms | Unit-seconds |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `ingress` | always-offload / ingress / fixed | 0.700 | 0.018 | 279.0 | 757.8 | 12 |
| `balanced` | always-offload / least-loaded / fixed | 0.899 | 0.000 | 187.2 | 640.5 | 12 |

## On-time rate against `ingress`

| Policy set | Mean difference | 95% interval | p-value |
| --- | ---: | --- | ---: |
| `balanced` | +0.199 | +0.162 to +0.251 | 0.062 |

Differences are the policy set minus the baseline on the same seeds. The intervals are not adjusted for the number of policy sets. Seeds vary the workload and the draws of random policies, not the street layout or the vehicle paths.

## Ranking by on_time_rate (higher is better)

Each matched seed has equal weight. Complete seeds: 5 of 5.

- Rank 1 · balanced · 0.89922
- Rank 2 · ingress · 0.69994
