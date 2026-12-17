"""Open simulation core for dynamic resource scheduling research.

Write a policy, run it on a scenario with matched seeds, and compare it with the
baselines. The core needs only the standard library, Pydantic and defusedxml.
"""

from traffictwin.env.bench import PolicySet, benchmark_markdown, run_benchmark, run_policy_set
from traffictwin.env.mobility import grid_mobility, load_fcd
from traffictwin.env.model import (
    EVIDENCE_LABEL,
    LIMITATIONS,
    MODEL_VERSION,
    Energy,
    ExplicitTask,
    Link,
    MobilityTrace,
    Outage,
    PeerLink,
    RateSample,
    Rsu,
    Scenario,
    TaskClass,
    Workload,
)
from traffictwin.env.policies import PLACEMENTS, SCALINGS, VEHICLE_POLICIES
from traffictwin.env.scenarios import SCENARIOS, grid_rsus, scenario_from_mobility
from traffictwin.env.simulator import (
    LinkModel,
    PeerOption,
    Placement,
    PlacementRequest,
    RsuState,
    RunResult,
    Scaling,
    Simulation,
    Task,
    TaskOutcome,
    VehiclePolicy,
    VehicleView,
    simulate,
)

__all__ = [
    "EVIDENCE_LABEL",
    "LIMITATIONS",
    "MODEL_VERSION",
    "PLACEMENTS",
    "SCALINGS",
    "SCENARIOS",
    "VEHICLE_POLICIES",
    "Energy",
    "ExplicitTask",
    "Link",
    "LinkModel",
    "MobilityTrace",
    "Outage",
    "PeerLink",
    "PeerOption",
    "Placement",
    "PlacementRequest",
    "PolicySet",
    "RateSample",
    "Rsu",
    "RsuState",
    "RunResult",
    "Scaling",
    "Scenario",
    "Simulation",
    "Task",
    "TaskClass",
    "TaskOutcome",
    "VehiclePolicy",
    "VehicleView",
    "Workload",
    "benchmark_markdown",
    "grid_mobility",
    "grid_rsus",
    "load_fcd",
    "run_benchmark",
    "run_policy_set",
    "scenario_from_mobility",
    "simulate",
]
