"""Built-in scenarios. All of them are synthetic and need no download."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from traffictwin.env.mobility import grid_mobility
from traffictwin.env.model import Link, MobilityTrace, Rsu, Scenario, TaskClass, Workload

DEFAULT_TASK_CLASSES = (
    TaskClass(name="T1", weight=0.5, cycles=30_000_000, size_bytes=20_000, deadline_ms=150),
    TaskClass(name="T2", weight=0.3, cycles=120_000_000, size_bytes=100_000, deadline_ms=300),
    TaskClass(
        name="T3",
        weight=0.2,
        cycles=400_000_000,
        size_bytes=400_000,
        deadline_ms=800,
        cycles_distribution="exponential",
    ),
)


def grid_rsus(
    blocks: int, spacing_m: int, *, units: int = 1, max_units: int = 3
) -> tuple[Rsu, ...]:
    """Place one roadside unit at the centre of every second block, row by row."""

    rsus: list[Rsu] = []
    for row in range(0, blocks, 2):
        for column in range(0, blocks, 2):
            rsus.append(
                Rsu(
                    rsu_id=f"rsu-{len(rsus) + 1:02d}",
                    x_m=(column + 1) * spacing_m,
                    y_m=(row + 1) * spacing_m,
                    coverage_m=1.5 * spacing_m,
                    units=units,
                    max_units=max_units,
                )
            )
    return tuple(rsus)


def scenario_from_mobility(
    name: str,
    mobility: MobilityTrace,
    rsus: tuple[Rsu, ...],
    *,
    duration_s: int,
    arrival_rate_per_vehicle_s: float = 0.5,
    description: str = "User scenario.",
    classes: tuple[TaskClass, ...] = DEFAULT_TASK_CLASSES,
) -> Scenario:
    """Build a scenario around recorded positions and a weighted task mix."""

    return Scenario(
        name=name,
        description=description,
        duration_s=duration_s,
        mobility=mobility,
        rsus=rsus,
        workload=Workload(arrival_rate_per_vehicle_s=arrival_rate_per_vehicle_s, classes=classes),
        link=Link(),
    )


def _grid(name: str, description: str, *, vehicles: int, rate: float) -> Scenario:
    duration_s = 120
    mobility = grid_mobility(
        vehicles=vehicles, blocks=4, spacing_m=200, speed_m_s=10, duration_s=duration_s
    )
    return scenario_from_mobility(
        name,
        mobility,
        grid_rsus(4, 200),
        duration_s=duration_s,
        arrival_rate_per_vehicle_s=rate,
        description=description,
    )


def grid_small() -> Scenario:
    """Eighty vehicles on a four-by-four grid with four roadside units. Moderate load."""

    return _grid(
        "grid-small",
        "Synthetic 800 m street grid, 80 vehicles, 4 roadside units, moderate load.",
        vehicles=80,
        rate=0.5,
    )


def grid_rush() -> Scenario:
    """The same grid with 160 vehicles. The roadside units are overloaded at fixed size."""

    return _grid(
        "grid-rush",
        "Synthetic 800 m street grid, 160 vehicles, 4 roadside units, overload.",
        vehicles=160,
        rate=0.5,
    )


SCENARIOS: Mapping[str, Callable[[], Scenario]] = {
    "grid-small": grid_small,
    "grid-rush": grid_rush,
}
