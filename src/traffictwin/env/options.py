"""Validated JSON overrides for a built-in or recorded benchmark scenario."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, NonNegativeInt, PositiveInt

from traffictwin.env.model import Energy, Link, Outage, PeerLink, Scenario


class ModelOptions(BaseModel):
    """A supplied link object specifies the whole link, including its defaults.

    A supplied ``outages`` array replaces every scheduled outage; ``[]`` clears them.
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    state_age_ms: NonNegativeInt | None = None
    scaling_delay_s: NonNegativeInt | None = None
    control_interval_s: PositiveInt | None = None
    local_speed_mcycles_s: PositiveInt | None = None
    link: Link | None = None
    peer: PeerLink | None = None
    energy: Energy | None = None
    split_streams: bool | None = None
    outages: tuple[Outage, ...] | None = None

    def apply(self, scenario: Scenario) -> Scenario:
        if self.link and self.link.model == "custom":
            raise ValueError(
                "A custom link requires a Python LinkModel. Use measured rates in JSON."
            )
        changes = self.model_dump(exclude_none=True, exclude={"split_streams"})
        if self.split_streams is not None:
            if scenario.workload is None:
                raise ValueError("split_streams requires a generated workload")
            changes["workload"] = scenario.workload.model_copy(
                update={"split_streams": self.split_streams}
            )
        return Scenario.model_validate({**dict(scenario), **changes})


def configure_scenario(scenario: Scenario, path: Path) -> Scenario:
    return ModelOptions.model_validate_json(path.read_bytes()).apply(scenario)
