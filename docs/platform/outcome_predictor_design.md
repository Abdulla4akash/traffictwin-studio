# Synthetic service preview

What-If Composer uses six one-tick demand windows and eight vehicles. The steady, burst and ramp traces are defined in [the model](../../src/traffictwin/platform/outcome_predictor.py). Each tick serves the smaller of demand and usable capacity. The full-service policy uses all capacity. Reserve-quarter makes 75% available. Unused service expires.

The preview interpolates between the configured capacities from 0.25 to 3.0. Proposed seeds have no role in this calculation. A value outside the supported range receives a refusal. The model describes a synthetic example only. For a scheduling comparison with matched seeds, open [Benchmarks](../user_guide.md#compare-scheduling-policies).
