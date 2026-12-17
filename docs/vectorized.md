# Optional NumPy coverage filter

Install the `[rl]` extra from a checkout with `python -m pip install -e '.[rl]'`.
Import `VectorizedSimulation` explicitly to use it with the Python step API.
The default `Simulation`, `simulate`, CLI and Studio paths are unchanged.

```python
from traffictwin.env import grid_mobility, grid_rsus, scenario_from_mobility
from traffictwin.env.policies import AlwaysOffload
from traffictwin.env.vectorized import VectorizedSimulation

trace = grid_mobility(
    vehicles=10, blocks=4, spacing_m=200, speed_m_s=10, duration_s=4
)
scenario = scenario_from_mobility(
    "example", trace, grid_rsus(4, 200), duration_s=4
)
vehicle = AlwaysOffload()
sim = VectorizedSimulation(scenario, seed=7, vehicle_policy=vehicle)
while (request := sim.advance()) is not None:
    sim.place(request.ingress)
result = sim.result(
    {"vehicle": vehicle.name, "placement": "ingress", "scaling": "fixed"}
)
```

The filter reads the fixed mobility trace at upcoming task creation times.
Keep the trace unchanged throughout the run. NumPy compares both coordinate
differences with each RSU's coverage radius. A point strictly outside the
bounding square cannot be inside the circle. The simulator checks all remaining
candidates in scenario order with its usual `math.hypot`, rate model, integer
upload calculation and tie ordering. Explicit ingress bypasses this filter.
Policy calls, channel contention, peer availability, placement and queue events
still occur in the reference event loop.

Each batch covers at most 256 tasks and 65,536 task–RSU pairs. Larger RSU sets
that exceed the pair limit for one task use the scalar path. The simulator
still retains its ordinary workload and result records. Small or densely
covered scenarios may spend more time preparing arrays than they save.

The synthetic tests in `tests/unit/test_env_vectorized.py` compare observations,
each placement step, finished tasks and the complete run record for exact
equality. Output remains `SIMULATED_EXPLORATORY`.
