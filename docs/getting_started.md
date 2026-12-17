# Your first TrafficTwin benchmark

Should a busy roadside unit forward a task to an idle one? In about 15 minutes,
[run the notebook](../examples/first_benchmark.ipynb), change one placement rule
and follow a task from upload to return. The street grid and tasks are synthetic.
All results are exploratory.

## Install the core

[Get the source](demo_quickstart.md#get-the-source) and open a terminal beside
`pyproject.toml`. With [uv](https://docs.astral.sh/uv/getting-started/installation/),
run this check to prepare the locked environment and print the bundled scenarios.

```bash
uv run --locked python -c "from traffictwin import env; print(sorted(env.SCENARIOS))"
```

With pip instead, run `python -m pip install .` from the checkout in a fresh
Python 3.11+ environment. Use that environment's `python` for the core.

## Run the five pairs

Open [first_benchmark.ipynb](../examples/first_benchmark.ipynb) in a notebook
editor with the installed environment selected and run the cells in order.
Without a notebook editor, copy the Python cells in order into a new
`tutorial.py` file and run `uv run --locked python tutorial.py`.

1. Start with **ingress**, which keeps each upload at the unit that received it.
2. Run **TryIdle** on the same grid. Look for each seed's two on-time rates.
   A positive mean change favours TryIdle. The interval describes variation
   across five paired workloads on this grid, so treat it as illustrative.
3. Find the first forwarded task. Compare its targets and return times with
   its deadline. The final cell reopens the JSON summary before deleting
   the temporary folder.

## Reopen runs in Studio

To keep the comparison, create `my_policy.py` in the checkout root with
`from traffictwin import env` followed by the notebook's **TryIdle** class.
Copy just the class, without the benchmark calls. Only load code you trust.
From that directory, rerun with the optional Studio tools and a new output folder.

```bash
uv run --locked --extra studio traffictwin bench run --output first-grid --scenario grid-small --seeds 5 \
  --policy ingress=always-offload/ingress/fixed --policy idle=always-offload/my_policy:TryIdle/fixed
uv run --locked --extra studio traffictwin start first-grid
```

Read `first-grid/benchmark.md` for the comparison. In Studio, open **idle**
for seed 1 and look up the task ID printed by the notebook. Compare it with
**ingress** for seed 1. Keep the whole folder, including `runs/`, and repeat
only the `start` command to reopen it. Keep your policy source for future reruns.

## Ten topics

| Topic | Where to go |
| --- | --- |
| 1. Install | [Prepare the checkout](#install-the-core) |
| 2. First benchmark | [Work through the notebook](../examples/first_benchmark.ipynb) |
| 3. Controllers | [Choose which decision to change](open_core.md#the-three-decisions) |
| 4. Scenarios | [Use recorded vehicle positions](open_core.md#use-recorded-vehicle-positions) |
| 5. Model | [Check link, queue and compute assumptions](open_core.md#model-and-limits) |
| 6. Validation | [See the simulator checks](open_core.md#what-the-model-is-checked-against) |
| 7. Statistics | [Interpret paired differences and intervals](open_core.md#how-runs-are-compared) |
| 8. Studio | [Open runs](#reopen-runs-in-studio) and [investigate a measurement](user_guide.md#investigate-a-measurement) |
| 9. API | [Python reference](api_reference.md#first-party-simulation) |
| 10. Contributing | [Development and review guide](../CONTRIBUTING.md) |
