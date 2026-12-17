"""Opt-in NumPy coverage filtering for the reference scheduling simulator."""

from __future__ import annotations

from functools import cached_property

import numpy as np
from numpy.typing import NDArray

from traffictwin.env.simulator import LinkOption, Simulation, Task

_MAX_TASKS = 256
_MAX_PAIRS = 65_536


class VectorizedSimulation(Simulation):
    """Batch static geometry only. All decisions still run at their event times."""

    _batch_start = 0
    _positions: tuple[tuple[float, float] | None, ...] = ()
    _mask: NDArray[np.bool_]

    @cached_property
    def _geometry(self) -> NDArray[np.float64]:
        return np.array(
            [(r.x_m, r.y_m, r.coverage_m) for r in self.scenario.rsus], dtype=np.float64
        ).T

    def _prepare(self, start: int) -> None:
        count = min(_MAX_TASKS, _MAX_PAIRS // len(self.scenario.rsus))
        trace = self.scenario.mobility
        positions = tuple(
            trace.position(t.vehicle_id, t.arrival_us) if t.ingress is None else None
            for t in self.tasks[start : start + count]
        )
        x, y = np.array([p or (0.0, 0.0) for p in positions], dtype=np.float64).T
        rx, ry, radius = self._geometry
        # A circle lies inside its closed bounding square. Reject only strict
        # misses, leaving corners, boundary points and NaNs to scalar math.hypot.
        with np.errstate(over="ignore", invalid="ignore", under="ignore"):
            dx = np.abs(x[:, None] - rx)
            dy = np.abs(y[:, None] - ry)
            self._mask = ~(np.maximum(dx, dy) > radius)
        self._positions = positions
        self._batch_start = start

    def _links(self, task: Task) -> tuple[LinkOption, ...]:
        rsus = self.scenario.rsus
        if task.ingress is not None or len(rsus) > _MAX_PAIRS:
            return super()._links(task)
        if not self._batch_start <= task.index < self._batch_start + len(self._positions):
            self._prepare(task.index)
        row = task.index - self._batch_start
        position = self._positions[row]
        if position is None:
            return ()
        indices = np.flatnonzero(self._mask[row])
        return self._links_from(task, position, (rsus[i] for i in indices))
