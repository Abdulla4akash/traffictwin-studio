"""Write a placement policy and compare it with a baseline on matched seeds.

Run it with: python examples/my_first_policy.py
"""

from __future__ import annotations

from traffictwin import env


class ShortestQueue:
    """Send each task to the roadside unit with the fewest tasks in service or waiting."""

    name = "shortest-queue"

    def reset(self, scenario: env.Scenario, seed: int) -> None:
        """Called once before every run. Seed any random numbers here."""

    def place(self, request: env.PlacementRequest) -> str:
        best = min(request.state, key=lambda rsu: (rsu.busy + rsu.queued, rsu.rsu_id))
        return best.rsu_id


def main() -> None:
    report = env.run_benchmark(
        env.SCENARIOS["grid-small"](),
        [
            env.PolicySet("ingress", placement="ingress"),
            env.PolicySet("mine", placement=ShortestQueue),
        ],
        seeds=range(1, 11),
    )
    print(env.benchmark_markdown(report))


if __name__ == "__main__":
    main()
