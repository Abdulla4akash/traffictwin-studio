"""Typed scenario description for the open simulation core.

Every quantity carries its unit in the field name. Times inside the simulator are
integer microseconds. The models are frozen so that one scenario can be shared by
many runs.
"""

from __future__ import annotations

import bisect
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

MODEL_VERSION: Literal["traffictwin.env.v1"] = "traffictwin.env.v1"
EVIDENCE_LABEL: Literal["SIMULATED_EXPLORATORY"] = "SIMULATED_EXPLORATORY"
MICROSECONDS = 1_000_000
LIMITATIONS = (
    "Simulated, exploratory output from the TrafficTwin open core. Vehicle positions are "
    "an input and never react to computing decisions. Each uplink has its own channel: "
    "there is no radio contention, interference, fading or handover. Vehicle-to-vehicle "
    "offloading, energy and task migration are not modelled. The model is checked against "
    "queueing theory only; it is not calibrated to any city or deployment."
)
EXTENDED_LIMITATIONS = (
    "Simulated, exploratory output from the TrafficTwin open core. Vehicle positions are "
    "an input and never react to computing decisions. Independent uplinks by default. "
    "Optional shared uplinks, peer execution and active energy are simplified estimates. "
    "No packet simulation, handover or migration. Input rates do not validate the model. "
    "Queueing checks do not establish city or deployment calibration."
)
OUTAGE_LIMITATION = (
    "Scheduled roadside outages are admission blackouts: during a window coverage, "
    "upload, placement and forwarding continue and admitted work drains, but every "
    "task that reaches the unit is rejected as rsu_unavailable. Compute units stay "
    "active and counted. Tasks are not redirected."
)
_IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Rsu(_Frozen):
    """One roadside unit with a bounded waiting room and identical compute units.

    Speeds are in million cycles per second, so ``cycles / speed`` is in microseconds.
    """

    rsu_id: str = Field(pattern=_IDENTIFIER)
    x_m: float
    y_m: float
    coverage_m: float = Field(default=300.0, gt=0)
    units: int = Field(default=1, ge=1, le=64)
    max_units: int = Field(default=3, ge=1, le=64)
    unit_speed_mcycles_s: int = Field(default=2000, ge=1)
    waiting_spaces: int = Field(default=8, ge=0)

    @model_validator(mode="after")
    def _units_within_limit(self) -> Rsu:
        if self.units > self.max_units:
            raise ValueError("units must not exceed max_units")
        return self


class TaskClass(_Frozen):
    """One kind of computing request."""

    name: str = Field(pattern=_IDENTIFIER)
    weight: float = Field(gt=0)
    cycles: int = Field(ge=1)
    size_bytes: int = Field(ge=0)
    deadline_ms: int = Field(ge=1)
    cycles_distribution: Literal["fixed", "exponential"] = "fixed"


class Workload(_Frozen):
    """Independent Poisson requests from every vehicle while it is present."""

    arrival_rate_per_vehicle_s: float = Field(gt=0)
    classes: tuple[TaskClass, ...] = Field(min_length=1)
    split_streams: bool = Field(default=False, strict=True)


class ExplicitTask(_Frozen):
    """One request supplied by the user instead of drawn from a workload.

    With ``ingress`` set, the task uploads to that unit from distance zero and the
    coverage check is skipped.
    """

    task_id: str = Field(pattern=_IDENTIFIER)
    vehicle_id: str = Field(min_length=1)
    task_class: str = Field(default="unknown", pattern=_IDENTIFIER)
    arrival_us: int = Field(ge=0)
    deadline_us: int = Field(ge=1)
    cycles: int = Field(ge=1)
    size_bytes: int = Field(ge=0)
    ingress: str | None = None


class Outage(_Frozen):
    """One scheduled admission blackout at one roadside unit over ``[start_us, end_us)``."""

    rsu_id: str = Field(pattern=_IDENTIFIER)
    start_us: int = Field(ge=0, strict=True)
    end_us: int = Field(ge=1, strict=True)

    @model_validator(mode="after")
    def _positive_window(self) -> Outage:
        if self.end_us <= self.start_us:
            raise ValueError("an outage must end after it starts")
        return self

    def covers(self, time_us: int) -> bool:
        return self.start_us <= time_us < self.end_us


class RateSample(_Frozen):
    time_us: int = Field(ge=0, strict=True)
    mbps: int = Field(gt=0, strict=True)


class Energy(_Frozen):
    """Assumed active power in milliwatts. All three inputs are required."""

    transmit_mw: int = Field(gt=0, strict=True)
    vehicle_mw: int = Field(gt=0, strict=True)
    rsu_mw: int = Field(gt=0, strict=True)


class PeerLink(_Frozen):
    range_m: float = Field(gt=0, allow_inf_nan=False, strict=True)
    mbps: int = Field(gt=0, strict=True)


class Link(_Frozen):
    """Uplink, return and backhaul timing.

    ``log_distance`` uses the path loss ``32.4 + 10 n log10(d) + 20 log10(f)`` with
    distance ``d`` in metres (at least one metre), carrier ``f`` in gigahertz and
    exponent ``n``, thermal noise over the bandwidth plus a noise figure, and the
    Shannon rate capped at ``max_spectral_efficiency``. The rate is taken at the
    position where the task is created, rounded down to whole megabits per second
    (at least one), and held for the whole upload.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    model: Literal["fixed", "log_distance", "measured", "custom"] = "log_distance"
    source: str | None = Field(default=None, pattern=r"\S", max_length=256)
    samples: tuple[RateSample, ...] = ()
    shared_wait_limit_us: int | None = Field(default=None, ge=0, strict=True)
    fixed_uplink_mbps: int = Field(default=20, ge=1)
    carrier_ghz: float = Field(default=5.9, gt=0)
    path_loss_exponent: float = Field(default=2.7, ge=2.0, le=5.0)
    bandwidth_mhz: float = Field(default=10.0, gt=0)
    tx_power_dbm: float = 23.0
    noise_figure_db: float = Field(default=9.0, ge=0)
    max_spectral_efficiency: float = Field(default=7.4, gt=0)
    return_ms: int = Field(default=10, ge=0)
    backhaul_ms: int = Field(default=5, ge=0)

    @model_validator(mode="after")
    def _rate_inputs(self) -> Link:
        if (self.model in ("measured", "custom")) != (self.source is not None):
            raise ValueError("specify source only and always for measured or custom links")
        if self.model == "measured":
            if not self.samples or self.samples[0].time_us != 0:
                raise ValueError("measured samples must start at zero")
            if any(
                a.time_us >= b.time_us for a, b in zip(self.samples, self.samples[1:], strict=False)
            ):
                raise ValueError("sample times must increase strictly")
        elif self.samples:
            raise ValueError("samples require a measured link")
        return self


@dataclass(frozen=True)
class MobilityTrace:
    """Recorded or generated vehicle positions. Positions are held between samples."""

    source: str
    step_us: int
    times_us: Mapping[str, tuple[int, ...]]
    xs_m: Mapping[str, tuple[float, ...]]
    ys_m: Mapping[str, tuple[float, ...]]

    def __post_init__(self) -> None:
        if self.step_us < 1:
            raise ValueError("step_us must be positive")
        if not self.times_us:
            raise ValueError("a mobility trace needs at least one vehicle")
        if set(self.times_us) != set(self.xs_m) or set(self.times_us) != set(self.ys_m):
            raise ValueError("times, x and y must describe the same vehicles")
        for vehicle, times in self.times_us.items():
            if not times:
                raise ValueError(f"vehicle {vehicle} has no samples")
            if not len(times) == len(self.xs_m[vehicle]) == len(self.ys_m[vehicle]):
                raise ValueError(f"vehicle {vehicle} has unequal columns")
            if any(later <= earlier for earlier, later in zip(times, times[1:], strict=False)):
                raise ValueError(f"vehicle {vehicle} has samples that do not advance in time")

    @property
    def vehicles(self) -> tuple[str, ...]:
        return tuple(sorted(self.times_us))

    def presence_us(self, vehicle: str) -> tuple[int, int]:
        """Return the first sample time and the end of the last sample's hold."""

        times = self.times_us[vehicle]
        return times[0], times[-1] + self.step_us

    def position(self, vehicle: str, time_us: int) -> tuple[float, float] | None:
        """Return the last recorded position at or before ``time_us``."""

        if vehicle not in self.times_us:
            return None
        first, end = self.presence_us(vehicle)
        if not first <= time_us < end:
            return None
        index = bisect.bisect_right(self.times_us[vehicle], time_us) - 1
        return self.xs_m[vehicle][index], self.ys_m[vehicle][index]

    def fingerprint(self) -> str:
        digest = hashlib.sha256()
        digest.update(f"{self.source}|{self.step_us}".encode())
        for vehicle in self.vehicles:
            digest.update(vehicle.encode())
            for values in (self.times_us[vehicle], self.xs_m[vehicle], self.ys_m[vehicle]):
                digest.update(repr(values).encode())
        return digest.hexdigest()


class Scenario(BaseModel):
    """Everything a run needs except the seed and the policies."""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    name: str = Field(pattern=_IDENTIFIER)
    description: str = Field(min_length=1)
    duration_s: int = Field(ge=1)
    mobility: MobilityTrace
    rsus: tuple[Rsu, ...] = Field(min_length=1)
    workload: Workload | None = None
    explicit_tasks: tuple[ExplicitTask, ...] = ()
    link: Link = Link()
    energy: Energy | None = None
    peer: PeerLink | None = None
    local_speed_mcycles_s: int = Field(default=300, ge=1)
    control_interval_s: int = Field(default=1, ge=1)
    state_age_ms: int = Field(default=0, ge=0)
    scaling_delay_s: int = Field(default=0, ge=0)
    outages: tuple[Outage, ...] = ()

    @field_validator("outages", mode="after")
    @classmethod
    def _canonical_outages(cls, value: tuple[Outage, ...]) -> tuple[Outage, ...]:
        return tuple(sorted(value, key=lambda item: (item.rsu_id, item.start_us, item.end_us)))

    @model_serializer(mode="wrap")
    def _omit_no_outages(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Keep the serialised form of scenarios without outages exactly as before."""
        data: dict[str, Any] = handler(self)
        if not self.outages:
            data.pop("outages", None)
        return data

    @model_validator(mode="after")
    def _consistent(self) -> Scenario:
        identifiers = [rsu.rsu_id for rsu in self.rsus]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("rsu_id values must be unique")
        if (self.workload is None) == (not self.explicit_tasks):
            raise ValueError("give either a workload or explicit_tasks, not both and not neither")
        for task in self.explicit_tasks:
            if task.ingress is not None and task.ingress not in identifiers:
                raise ValueError(f"task {task.task_id} names an unknown ingress {task.ingress}")
            if task.arrival_us >= self.duration_s * MICROSECONDS:
                raise ValueError(f"task {task.task_id} arrives after the end of the scenario")
        names = [task.task_id for task in self.explicit_tasks]
        if len(names) != len(set(names)):
            raise ValueError("explicit task_id values must be unique")
        horizon = self.duration_s * MICROSECONDS
        for earlier, later in zip(self.outages, self.outages[1:], strict=False):
            if earlier.rsu_id == later.rsu_id and later.start_us < earlier.end_us:
                raise ValueError(f"outage windows overlap at {later.rsu_id}")
        for outage in self.outages:
            if outage.rsu_id not in identifiers:
                raise ValueError(f"an outage names an unknown roadside unit {outage.rsu_id}")
            if outage.end_us > horizon:
                raise ValueError(f"an outage at {outage.rsu_id} ends after the scenario")
        return self

    @property
    def limitations(self) -> str:
        """Keep the v1 wording for runs which still have exactly those assumptions."""
        extended = (
            self.energy is not None
            or self.peer is not None
            or self.link.shared_wait_limit_us is not None
            or self.link.model in {"measured", "custom"}
        )
        text = EXTENDED_LIMITATIONS if extended else LIMITATIONS
        return f"{text} {OUTAGE_LIMITATION}" if self.outages else text

    def unavailable(self, rsu_id: str, time_us: int) -> bool:
        """Return whether a scheduled outage blocks admission at ``rsu_id`` now."""
        return any(item.rsu_id == rsu_id and item.covers(time_us) for item in self.outages)

    def fingerprint(self) -> str:
        """Return a stable identity for the scenario, including its mobility."""

        payload = self.model_dump(mode="json", exclude={"mobility"})
        # Preserve v1 identity including all original default fields.
        for key in ("peer", "energy"):
            if payload[key] is None:
                del payload[key]
        for key in ("source", "samples", "shared_wait_limit_us"):
            if payload["link"][key] in (None, []):
                del payload["link"][key]
        if self.workload is not None and not self.workload.split_streams:
            del payload["workload"]["split_streams"]
        payload["mobility"] = self.mobility.fingerprint()
        payload["model_version"] = MODEL_VERSION
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
