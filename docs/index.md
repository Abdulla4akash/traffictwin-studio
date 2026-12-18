# TrafficTwin Studio documentation

[Try TrafficTwin](https://abdulla4akash.github.io/traffictwin-studio/) · [Start with a comparison](demo_quickstart.md) · [Run your first benchmark](getting_started.md) · [Browse examples](../examples/README.md) · [Open the full catalogue](reference-index.md)

TrafficTwin lets you compare two runs, inspect the inputs behind a change and trace a measurement back to the rows used to calculate it. Start with the synthetic workspace. Bring in your own evidence once the workflow is familiar.

## Learn the workflow

| I want to… | Start here | Next |
| --- | --- | --- |
| Open the app for the first time | [Install and start](demo_quickstart.md) | [Walk through the app](user_guide.md) |
| Explore without a server | [Python example](../examples/first_comparison.py) | [Offline HTML demonstration](deployment.md) |
| Create a variation | [What-If Studio](user_guide.md#what-if-studio) | [Synthetic model and assumptions](synthetic_data_model.md) |
| Run my first benchmark | [Your first benchmark](getting_started.md) | [Link and compute model](link_and_compute_model.md) |
| Compare schedulers on matched workloads | [Run Benchmarks](user_guide.md#compare-scheduling-policies) | [Reproduce a comparison](open_core.md) |
| Compare service across districts and days | [Local urban studies](urban_studies.md) | [Four-day example](../examples/urban_corridor.py) · [Verify the estimates](../examples/reanalyse_urban_study.py) |
| Add capacity or extend coverage | [Compare site plans](siting_studies.md) | [Recompute the differences](../examples/reanalyse_siting.py) |
| Compare placement across traffic traces | [Trace studies](trace_studies.md) | [Example settings](../examples/trace_study.json) |
| Test my own scheduling policy | [Open simulation core](open_core.md) | [First policy example](../examples/my_first_policy.py) |
| Investigate a deadline | [Read a task](queue_planner.md#read-a-task-record) | [Test changes under a budget](queue_planner.md#plan-under-a-budget) |
| Follow vehicles on a lane map | [SUMO recording viewer](queue_planner.md#replay-sumo-trajectories) | [Model assumptions](queue_planner.md#model-and-limits) |
| Compare runs from a simulator | [SUMO output adapter](integration/sumo_output_adapter.md) | [Controlled SUMO example](integration/sumo_controlled_execution.md) |
| Import files from another tool | [Data contract](data_contract.md) | [Validation and import](user_guide.md#bundle-import--validation) |
| Interpret results | [Metric catalogue](metrics_catalogue.md) | [Diagnostic rules](diagnostic_report_spec.md) |
| Reproduce or share results | [Report export](report_export.md) | [Research objects and citation](research_objects.md) |

## Reference

- [Installation options](demo_quickstart.md#install-and-launch): a plain install is the simulation core, and the `studio` extra adds the app
- [Link and compute model](link_and_compute_model.md) and [simulator checks](benchmark_validation.md)
- [Worked commands](cli_reference.md), [command index](reference/generated/command_index.md) and [Python API](api_reference.md)
- [Workspace checks](doctor.md), [full demo](standalone_demo.md) and [reproducibility](reproducibility.md)
- [Real workspaces](v07_usage.md), [source boundaries](integration/manchester_operational_history.md) and [security and privacy](security_and_privacy.md)
- [Current architecture](architecture_current_release.md), [product design](traffictwin_product_design_v3.md) and [use cases](traffictwin_use_cases_v3.md)
- [Contribution guide](../CONTRIBUTING.md), [developer guide](developer_guide.md) and [release history](../CHANGELOG.md)

## Research and history

The starter examples are deterministic simulations. A Manchester workspace carries separate evidence and permissions. Bus positions describe buses, signal locations describe infrastructure, and strategic-road incidents cover only the relevant roads.

The [release record](quality/final_release_status_20260815.md) distinguishes software availability from scientific evidence. The E3 design has no research results. The [full catalogue](reference-index.md) includes specialist tools, decision records and a link to the preservation tag. [Earlier development handoffs](history/handoffs/README.md) preserve their original context.
