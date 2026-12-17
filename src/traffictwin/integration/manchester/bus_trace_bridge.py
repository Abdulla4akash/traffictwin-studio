"""Construct dense one-second motion arrays from derived bus trajectories.

Slots are reused after a contiguous run ends. The span table identifies the
vehicle occupying each active slot. Entry and exit are inclusive row indices
relative to the start of the window. Gaps remain unoccupied, including empty
seconds between runs. Reconciliation checks this mapping in both directions.

No network matching, placement, file access or simulation occurs here.
A draft can bind caller-supplied FCD and network digests without granting
admission. Derived bus movement cannot establish general road traffic.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

import numpy as np
import numpy.typing as npt
from pydantic import Field, field_validator, model_validator

from traffictwin.integration.manchester.bus_trajectory import (
    BusTraceDerivation,
    TracePoint,
    VehicleTrack,
)
from traffictwin.integration.manchester.models import ManchesterSnapshotModel

#: Trace-contract ceilings, owned here so the bridge depends on no external
#: preprocessing adapter. Values match the historical bus motion contract.
MAX_TIMESTEPS = 100_000
MAX_VEHICLES_PER_TIMESTEP = 10_000
MAX_VEHICLE_OBSERVATIONS = 20_000_000
MAX_DENSE_TRACE_CELLS = 50_000_000
MAX_OCCUPIED_PLACEMENT_CELLS = 5_000
_REQUEST_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


class BusTracePlacement(ManchesterSnapshotModel):
    """Bounded parameters for a downstream greedy urban RSU set-cover stage.

    Recorded for the downstream stage; nothing here computes placement.
    """

    strategy: Literal["greedy_urban_cover"] = "greedy_urban_cover"
    radius_m: float = Field(default=500.0, ge=10.0, le=5_000.0)
    cell_m: float = Field(default=50.0, ge=1.0, le=500.0)
    max_rsus: int = Field(default=64, ge=1, le=256)
    max_occupied_cells: int = Field(default=2_000, ge=1, le=MAX_OCCUPIED_PLACEMENT_CELLS)

    @model_validator(mode="after")
    def validate_effective_radius(self) -> BusTracePlacement:
        if self.radius_m <= self.cell_m * math.sqrt(2.0) / 2.0:
            raise ValueError("radius_m must exceed the grid-cell half diagonal")
        return self


class BusTracePreprocessRequest(ManchesterSnapshotModel):
    """Evaluator-neutral preprocessing request composed from one bridge draft.

    It pins no external source commit and names no external evaluator; a
    downstream preprocessing stage decides admission on the real files.
    """

    schema_version: Literal["1.0"] = "1.0"
    capability_id: Literal["bus-motion-v1"] = "bus-motion-v1"
    input_id: str
    scenario_day: str
    window_label: str
    fcd_file: str
    network_file: str
    fcd_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    network_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sumo_seed: int = Field(ge=0, le=2_147_483_647)
    placement: BusTracePlacement = Field(default_factory=BusTracePlacement)
    trace_admitted: Literal[False] = False

    @field_validator("input_id", "scenario_day", "window_label")
    @classmethod
    def validate_label(cls, value: str) -> str:
        if not _REQUEST_LABEL_RE.fullmatch(value):
            raise ValueError("labels must be 1-96 ASCII letters, numbers, '.', '_' or '-'")
        return value

    @field_validator("fcd_file", "network_file")
    @classmethod
    def validate_relative_file(cls, value: str) -> str:
        if len(value) > 256 or "\\" in value:
            raise ValueError("input files must be bounded POSIX relative paths")
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or not path.parts
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise ValueError("input files must be safe relative paths")
        return path.as_posix()

    @model_validator(mode="after")
    def validate_files(self) -> BusTracePreprocessRequest:
        if self.fcd_file == self.network_file:
            raise ValueError("FCD and network files must be distinct")
        if not self.fcd_file.lower().endswith(".xml"):
            raise ValueError("the FCD input must be an uncompressed XML file")
        if not self.network_file.lower().endswith(".xml"):
            raise ValueError("the network input must be a SUMO network XML file")
        return self


BUS_TRACE_BRIDGE_SCHEMA_VERSION: Literal["1.0"] = "1.0"
BUS_TRACE_BRIDGE_METHOD_VERSION: Literal["manchester-bus-trace-bridge-1.0"] = (
    "manchester-bus-trace-bridge-1.0"
)

#: The accepted bus motion trace bundle's keys. The bridge emits the motion subset.
BUS_TRACE_KEYS: tuple[str, ...] = (
    "pos_x",
    "pos_y",
    "speed",
    "mask",
    "rsu_xy",
    "times",
    "dt",
    "maxN",
    "T",
    "window",
    "sumo_seed",
)

#: Emitted here: the arrays that are a function of the derived motion alone.
BRIDGED_TRACE_KEYS: tuple[str, ...] = (
    "pos_x",
    "pos_y",
    "speed",
    "mask",
    "times",
    "dt",
    "maxN",
    "T",
)

#: Not emitted here, and why. ``rsu_xy`` is bus motion's reviewed placement stage's
#: output; ``window`` and ``sumo_seed`` are declared on the request, not derived.
UNBRIDGED_TRACE_KEYS: tuple[str, ...] = ("rsu_xy", "window", "sumo_seed")

#: The exact occupancy header the accepted identity reconciliation requires.
OCCUPANCY_HEADER: tuple[str, str, str, str] = (
    "sumo_vehicle_id",
    "slot",
    "t_enter",
    "t_exit",
)

STANDING_BRIDGE_LIMITATIONS = (
    "Construction only: the output is an input for a downstream motion analysis, "
    "never a preprocessing receipt, an accepted trace, or admitted evidence.",
    "Derived scenario, not observed FCD. Only the fleet motion is "
    "observation-derived, and buses are never general traffic.",
    "RSU placement is not produced here. Sites require a separate placement stage.",
    "Slot indices are an array layout, not an identity. The occupancy span table "
    "is the identity of record, and slots are reused across unrelated vehicles.",
    "Assembling a valid trace shape says nothing about whether the derivation "
    "behind it is fit for any scientific purpose.",
)


class BusTraceBridgeError(ValueError):
    """Raised when a derivation cannot be assembled into the bus motion shape."""


@dataclass(frozen=True, slots=True)
class OccupancySpan:
    """One vehicle's uninterrupted tenancy of one slot, inclusive at both ends.

    ``t_enter`` and ``t_exit`` are **row indices** into the trace arrays, not
    absolute seconds; add ``window_start_s`` to recover wall-clock time.
    """

    sumo_vehicle_id: str
    slot: int
    t_enter: int
    t_exit: int

    def as_row(self) -> tuple[str, str, str, str]:
        """Return this span as the accepted occupancy CSV row."""

        return (self.sumo_vehicle_id, str(self.slot), str(self.t_enter), str(self.t_exit))


@dataclass(frozen=True)
class BusTraceArrays:
    """The dense motion arrays in the shape the accepted bus motion bundle uses."""

    t_count: int
    max_n: int
    window_start_s: int
    times: npt.NDArray[np.float32]
    pos_x: npt.NDArray[np.float32]
    pos_y: npt.NDArray[np.float32]
    speed: npt.NDArray[np.float32]
    mask: npt.NDArray[np.bool_]

    def as_npz_mapping(self) -> dict[str, Any]:
        """Return the emitted keys under their exact contract names.

        The three contract keys this bridge does not derive are absent rather
        than present-and-empty, so a caller cannot mistake a placeholder for a
        placement.
        """

        return {
            "pos_x": self.pos_x,
            "pos_y": self.pos_y,
            "speed": self.speed,
            "mask": self.mask,
            "times": self.times,
            "dt": np.float32(1.0),
            "maxN": np.int32(self.max_n),
            "T": np.int32(self.t_count),
        }


class BusTraceRequestDraft(ManchesterSnapshotModel):
    """A proposed bus motion preprocessing request, explicitly not an admission.

    It carries every control the accepted request needs that the derivation
    determines, and none of the ones it cannot know. The two raw-input
    identities — the FCD and network files with their digests — are supplied by
    whoever writes those files, which is why :meth:`to_preprocess_request`
    requires them rather than defaulting them.
    """

    schema_version: Literal["1.0"] = BUS_TRACE_BRIDGE_SCHEMA_VERSION
    method_version: Literal["manchester-bus-trace-bridge-1.0"] = BUS_TRACE_BRIDGE_METHOD_VERSION

    # Status, fixed in the type. There is no path that sets these otherwise.
    trace_admitted: Literal[False] = False
    derived_scenario: Literal[True] = True
    observed_fcd: Literal[False] = False
    buses_only: Literal[True] = True
    research_status: Literal["owner_approved_candidate"] = "owner_approved_candidate"

    # Declared controls carried through to the accepted request.
    input_id: str = Field(min_length=1, max_length=200)
    scenario_day: str = Field(min_length=1, max_length=200)
    window_label: str = Field(min_length=1, max_length=200)
    sumo_seed: int = Field(ge=0, le=2_147_483_647)
    placement: BusTracePlacement

    # What the derivation determined, recorded so the draft is self-describing.
    trace_label: str = Field(min_length=1, max_length=200)
    window_start_s: int
    timestep_count: int = Field(ge=1)
    peak_concurrent_vehicles: int = Field(ge=1)
    vehicle_observation_count: int = Field(ge=1)
    unique_vehicle_count: int = Field(ge=1)
    occupancy_span_count: int = Field(ge=1)
    dense_trace_cells: int = Field(ge=1)

    limitations: tuple[str, ...] = STANDING_BRIDGE_LIMITATIONS

    def to_preprocess_request(
        self,
        *,
        fcd_file: str,
        fcd_sha256: str,
        network_file: str,
        network_sha256: str,
    ) -> BusTracePreprocessRequest:
        """Compose the accepted bus motion request from this draft and two raw inputs.

        The digests are the caller's: they identify files this module never
        wrote and cannot hash. Composing the request is still not an admission —
        the accepted preflight decides that, on the real files.
        """

        return BusTracePreprocessRequest(
            input_id=self.input_id,
            scenario_day=self.scenario_day,
            window_label=self.window_label,
            fcd_file=fcd_file,
            fcd_sha256=fcd_sha256,
            network_file=network_file,
            network_sha256=network_sha256,
            sumo_seed=self.sumo_seed,
            placement=self.placement,
        )


@dataclass(frozen=True)
class BusTraceBridgeResult:
    """Motion arrays, identity spans and preprocessing metadata."""

    arrays: BusTraceArrays
    spans: tuple[OccupancySpan, ...]
    request_draft: BusTraceRequestDraft
    trace_admitted: Literal[False] = False

    def occupancy_rows(self) -> tuple[tuple[str, str, str, str], ...]:
        """Return the occupancy table body in the accepted header's column order."""

        return tuple(span.as_row() for span in self.spans)


@dataclass(frozen=True, slots=True)
class _Run:
    """One contiguous run of derived seconds for one vehicle."""

    vehicle_key: str
    t_enter: int
    t_exit: int
    points: tuple[TracePoint, ...]


def build_bus_trace_inputs(
    derivation: BusTraceDerivation,
    *,
    input_id: str,
    scenario_day: str,
    window_label: str,
    sumo_seed: int,
    placement: BusTracePlacement | None = None,
) -> BusTraceBridgeResult:
    """Assemble one derivation into the bus motion trace shape, spans, and request draft.

    ``placement`` defaults to the accepted request model's own declared default
    rather than to a value chosen here, so the placement controls remain the
    accepted contract's, not this module's.
    """

    runs = _contiguous_runs(derivation.tracks)
    if not runs:
        raise BusTraceBridgeError(
            "the derivation contributed no derived seconds; bus motion requires at least "
            "one timestep and one vehicle observation"
        )

    window_start_s = min(run.t_enter for run in runs)
    window_end_s = max(run.t_exit for run in runs)
    t_count = window_end_s - window_start_s + 1
    assignments = _assign_slots(runs)
    max_n = 1 + max(slot for _, slot in assignments)
    observation_count = sum(len(run.points) for run in runs)
    _check_contract_limits(
        t_count=t_count,
        max_n=max_n,
        observation_count=observation_count,
    )

    arrays = _dense_arrays(assignments, t_count=t_count, max_n=max_n, offset=window_start_s)
    spans = tuple(
        OccupancySpan(
            sumo_vehicle_id=run.vehicle_key,
            slot=slot,
            t_enter=run.t_enter - window_start_s,
            t_exit=run.t_exit - window_start_s,
        )
        for run, slot in assignments
    )
    draft = BusTraceRequestDraft(
        input_id=input_id,
        scenario_day=scenario_day,
        window_label=window_label,
        sumo_seed=sumo_seed,
        placement=placement if placement is not None else BusTracePlacement(),
        trace_label=derivation.report.trace_label,
        window_start_s=window_start_s,
        timestep_count=t_count,
        peak_concurrent_vehicles=max_n,
        vehicle_observation_count=observation_count,
        unique_vehicle_count=len({run.vehicle_key for run in runs}),
        occupancy_span_count=len(spans),
        dense_trace_cells=t_count * max_n,
    )
    return BusTraceBridgeResult(
        arrays=BusTraceArrays(
            t_count=t_count,
            max_n=max_n,
            window_start_s=window_start_s,
            times=arrays["times"],
            pos_x=arrays["pos_x"],
            pos_y=arrays["pos_y"],
            speed=arrays["speed"],
            mask=arrays["mask"],
        ),
        spans=spans,
        request_draft=draft,
    )


def reconcile_spans_with_mask(spans: Iterable[OccupancySpan], mask: npt.NDArray[np.bool_]) -> None:
    """Raise unless the spans reconstruct the mask exactly, cell for cell.

    The accepted identity boundary refuses an active cell without an identity
    and an identity on an inactive cell. Checking it here means a bridge defect
    surfaces at construction rather than as a rejected bus motion admission.
    """

    reconstructed = np.zeros_like(mask, dtype=bool)
    for span in spans:
        if span.t_enter < 0 or span.t_exit >= mask.shape[0]:
            raise BusTraceBridgeError(
                f"span for {span.sumo_vehicle_id} falls outside the trace window"
            )
        if span.slot < 0 or span.slot >= mask.shape[1]:
            raise BusTraceBridgeError(f"span for {span.sumo_vehicle_id} names an unallocated slot")
        window = reconstructed[span.t_enter : span.t_exit + 1, span.slot]
        if window.any():
            raise BusTraceBridgeError(
                f"slot {span.slot} is claimed by more than one span at the same second"
            )
        window[:] = True
    missing = int(np.count_nonzero(mask & ~reconstructed))
    inactive = int(np.count_nonzero(reconstructed & ~mask))
    if missing or inactive:
        raise BusTraceBridgeError(
            f"spans do not reconcile with the mask: {missing} active cells without an "
            f"identity, {inactive} identities on inactive cells"
        )


def _contiguous_runs(tracks: Sequence[VehicleTrack]) -> tuple[_Run, ...]:
    """Split every track into runs of consecutive seconds, in derivation order."""

    runs: list[_Run] = []
    for track in tracks:
        if not track.points:
            continue
        ordered = sorted(track.points, key=lambda point: point.time_s)
        for index in range(1, len(ordered)):
            if ordered[index].time_s == ordered[index - 1].time_s:
                raise BusTraceBridgeError(
                    f"vehicle {track.vehicle_key} has two derived points at the same second"
                )
        current: list[TracePoint] = [ordered[0]]
        for point in ordered[1:]:
            if point.time_s == current[-1].time_s + 1:
                current.append(point)
                continue
            runs.append(_run(track.vehicle_key, current))
            current = [point]
        runs.append(_run(track.vehicle_key, current))
    return tuple(runs)


def _run(vehicle_key: str, points: Sequence[TracePoint]) -> _Run:
    return _Run(
        vehicle_key=vehicle_key,
        t_enter=points[0].time_s,
        t_exit=points[-1].time_s,
        points=tuple(points),
    )


def _assign_slots(runs: Sequence[_Run]) -> tuple[tuple[_Run, int], ...]:
    """Give every run the lowest slot free at its start second.

    Deterministic by ``(t_enter, vehicle_key, t_exit)`` so two identical
    derivations always produce identical slots — the property that makes a
    bridged trace reproducible.
    """

    ordered = sorted(runs, key=lambda run: (run.t_enter, run.vehicle_key, run.t_exit))
    #: slot index -> the last second that slot stays occupied.
    occupied_until: list[int] = []
    assignments: list[tuple[_Run, int]] = []
    for run in ordered:
        slot = next(
            (index for index, until in enumerate(occupied_until) if until < run.t_enter),
            None,
        )
        if slot is None:
            slot = len(occupied_until)
            occupied_until.append(run.t_exit)
        else:
            occupied_until[slot] = run.t_exit
        assignments.append((run, slot))
    return tuple(assignments)


def _check_contract_limits(*, t_count: int, max_n: int, observation_count: int) -> None:
    """Refuse an over-sized bundle before any dense array is allocated."""

    if t_count > MAX_TIMESTEPS:
        raise BusTraceBridgeError(
            f"the derived window spans {t_count} seconds; the accepted contract allows "
            f"{MAX_TIMESTEPS}"
        )
    if max_n > MAX_VEHICLES_PER_TIMESTEP:
        raise BusTraceBridgeError(
            f"the derivation needs {max_n} concurrent slots; the accepted contract allows "
            f"{MAX_VEHICLES_PER_TIMESTEP}"
        )
    if t_count * max_n > MAX_DENSE_TRACE_CELLS:
        raise BusTraceBridgeError(
            f"a {t_count} x {max_n} dense trace is {t_count * max_n} cells; the accepted "
            f"contract allows {MAX_DENSE_TRACE_CELLS}"
        )
    if observation_count > MAX_VEHICLE_OBSERVATIONS:
        raise BusTraceBridgeError(
            f"the derivation carries {observation_count} vehicle observations; the accepted "
            f"contract allows {MAX_VEHICLE_OBSERVATIONS}"
        )


def _dense_arrays(
    assignments: Sequence[tuple[_Run, int]], *, t_count: int, max_n: int, offset: int
) -> dict[str, Any]:
    shape = (t_count, max_n)
    pos_x: npt.NDArray[np.float32] = np.zeros(shape, dtype=np.float32)
    pos_y: npt.NDArray[np.float32] = np.zeros(shape, dtype=np.float32)
    speed: npt.NDArray[np.float32] = np.zeros(shape, dtype=np.float32)
    mask: npt.NDArray[np.bool_] = np.zeros(shape, dtype=bool)
    for run, slot in assignments:
        for point in run.points:
            row = point.time_s - offset
            pos_x[row, slot] = np.float32(point.x_m)
            pos_y[row, slot] = np.float32(point.y_m)
            speed[row, slot] = np.float32(point.speed_mps)
            mask[row, slot] = True
    return {
        "times": np.arange(t_count, dtype=np.float32),
        "pos_x": pos_x,
        "pos_y": pos_y,
        "speed": speed,
        "mask": mask,
    }
