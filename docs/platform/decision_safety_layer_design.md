# Decision safety

The example uses a [bus collection plan](bods_schedule.json) to demonstrate eligibility checks. Each session starts with a fresh block. Round the planned snapshots up to whole blocks and average the unused slots. A partial-session option fails the full-schedule requirement. The deterministic calculation can have a zero-width interval for its inputs without proving anything about observed service.

The [assessment](../../src/traffictwin/platform/decision_safety.py) checks matching, support, declared comparisons, deviations and scope before ranking. An instructional draft is not executable. No acquisition or scheduling action follows from the ranking.
