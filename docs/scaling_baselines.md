# Simulated RSU scaling baselines

Use `PolicySet("forecast", scaling="proactive")` or the policy string
`forecast=always-offload/ingress/proactive` to select the proactive baseline.
Scaling changes the number of compute units at each RSU. Waiting spaces, unit
speed, vehicle decisions and placement remain separate settings.

| Scaling name | Rule |
| --- | --- |
| `fixed` (default) | Keep the scenario's initial unit counts. |
| `max` | Request each RSU's maximum at time zero. |
| `reactive` | Request one more unit per tick with a backlog. Remove one after a quiet period (10 seconds by default). |
| `proactive` | Request one more unit when projected load exceeds active capacity. Remove one after two consecutive ticks with projected spare capacity. |

The simulator samples active capacity before asking the scaler for changes.
Requests take effect after `scaling_delay_s`, including the initial request
from `max`. With zero delay, the change takes effect after that tick's sample.
Unit-seconds count active capacity during the scenario.

## How proactive scaling works

At each control tick, load is the number of busy units plus waiting tasks.
The first observation uses that load directly. For later observations, project
only increases, using integer arithmetic and the elapsed time between samples.

```text
horizon = scaling_delay_s + control_interval_s
growth = max(0, load - previous_load)
forecast = load + ceil(growth * horizon / elapsed_seconds)
```

For example, with one-second ticks and a two-second delay, a rise from zero
to one busy unit projects four tasks. An RSU with two units and a ceiling of
four requests three units even with an empty queue. The one-unit step limits
the effect of a transient spike.

Each RSU keeps sampling while its requested count differs from its active
count. It waits for the change to appear before requesting another. A new
request clears the spare-capacity count. Capacity stays between the scenario's
initial count and `max_units`. Reset clears all history and pending targets.
The policy uses constant memory per RSU and reads no future tasks or mobility.

This heuristic counts tasks equally regardless of service time. It can miss
bursts between ticks and overestimate short spikes. Benchmark outputs are
exploratory simulation results. These rules describe simulated compute
capacity only.

The vehicle registry also includes `peer-if-available`. It chooses the offered
peer and otherwise runs locally, including when peer links are disabled.
