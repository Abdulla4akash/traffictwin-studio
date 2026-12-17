# Learning with the open simulator

From a checkout, install the optional environments with `uv sync --extra rl`.
Both adapters run the [open core](open_core.md). Outputs are
`SIMULATED_EXPLORATORY`. These examples use synthetic inputs and make no
claims about real traffic, deployments or research results.

## Parallel vehicle decisions

```python
from traffictwin.env.pettingzoo_env import VehicleEnv

env = VehicleEnv("grid-small", placement="ingress", scaling="fixed")
obs, infos = env.reset(seed=7)
while env.agents:
    # Prefer uploading when covered by any roadside unit at the current tick.
    actions = {a: int(obs[a][3::4].any()) for a in env.agents}
    obs, rewards, terminated, truncated, infos = env.step(actions)
env.close()
```

Pass a scenario name or a `Scenario`. Each vehicle ID in the mobility trace
or explicit task roster stays in the episode, including idle vehicles.
Supply one `Discrete(2)` action for each ID. The preference applies to all
tasks created during the next `control_interval_s` seconds, starting at the
current tick and excluding the next tick. The last window may be shorter.

* **0** runs locally.
* **1** uses the core's `always-offload` policy. At each task's arrival it
  uses the fastest available link and falls back to local without coverage.
  An explicit ingress overrides coverage under the usual simulator rules.
  Infrastructure placement still chooses the serving unit. A full queue
  can drop the task.

Each float32 observation starts with elapsed fraction, current presence
(0 or 1) and local backlog in seconds. Each RSU in scenario order adds
four values. They give current geometric coverage (0 or 1), busy compute
units, queued tasks and active units. The last three use the scenario's
`state_age_ms` and the initial state before time zero. Observations precede
new task creation at the tick. Coverage can change during the window.
The adapter pauses one continuous simulation at control ticks.

Reset with the same nonnegative integer for matched workloads and seeded
action spaces. Omitting it advances the workload seed by one, starting at 1.
Reset info includes `workload_seed`. Step info gives each vehicle's
`offered` count in this window and its newly resolved `outcomes` as copies
of core `TaskOutcome` records. A task earns +1 for on-time completion and
−1 for a late completion or drop. Rewards sum by vehicle when returns or
drops occur, so they can relate to earlier actions. The final step drains
outstanding tasks, includes the shared core `summary` in each info
(`None` with no tasks), returns zero observations and terminates all agents
without truncation. Call reset before another step.

## Learn infrastructure placement

[learn_placement.py](../examples/learn_placement.py) uses the existing
Gymnasium `PlacementEnv`. One action selects the serving RSU index for one
uploaded task. The observation includes per-RSU load and ingress indicators,
service time, deadline and remaining budget. In general several outcomes can
contribute to a step's reward. The example uses exactly one request per
episode so the entire reward belongs to that placement.

Run the optional CPU example from the checkout after installing the RL extra.

```sh
uv pip install 'mabwiser==2.7.4'
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 .venv/bin/python examples/learn_placement.py
```

MABWiser's LinUCB contextual bandit uses the observation as context and
two RSU indices as arms. The example tries both arms at both ingresses,
then updates from its own choices for four episodes and prints the
predicted indices. This checks the library integration on the same two
contexts. It provides no estimate of generalisation or policy performance.
MABWiser is needed only for this script.
