"""Summarise one user-supplied campaign without opening files or running jobs."""

from collections import Counter
from dataclasses import dataclass
from math import fsum

from traffictwin.ui.campaigns_csv import count_value, identifier, measure, rows

HEADER = "campaign,variant,run,status,elapsed_s,output_bytes"
EXAMPLE = (
    HEADER
    + """
trial,baseline,b1,completed,12.5,1024
trial,baseline,b2,failed,3,80
trial,alternate,a1,completed,10,960
trial,alternate,a2,skipped,,
"""
)
STATUSES = ("completed", "failed", "skipped", "reused")


@dataclass(frozen=True)
class Run:
    variant: str
    run: str
    status: str
    elapsed_s: float | None
    output_bytes: int | None


@dataclass(frozen=True)
class Campaign:
    name: str
    runs: tuple[Run, ...]

    @property
    def elapsed_s(self) -> float | None:
        values = [run.elapsed_s for run in self.runs if run.elapsed_s is not None]
        return fsum(values) if len(values) == len(self.runs) else None

    @property
    def output_bytes(self) -> int | None:
        values = [run.output_bytes for run in self.runs if run.output_bytes is not None]
        return sum(values) if len(values) == len(self.runs) else None

    def summaries(self) -> list[dict[str, str | int]]:
        grouped: dict[str, Counter[str]] = {}
        for run in self.runs:
            grouped.setdefault(run.variant, Counter())[run.status] += 1
        return [
            {"Variant": variant, "Runs": counts.total(), **{s: counts[s] for s in STATUSES}}
            for variant, counts in grouped.items()
        ]


def parse_campaign(text: str) -> Campaign:
    name = ""
    runs: dict[str, Run] = {}
    for line, fields in rows(text, HEADER):
        campaign, variant, run, status, seconds, size = fields
        if name and campaign != name:
            raise ValueError(f"Line {line} belongs to another campaign.")
        name = identifier(campaign, line)
        if run in runs:
            raise ValueError(f"Line {line} repeats a run ID.")
        if status not in STATUSES:
            raise ValueError(f"Line {line} needs one of {', '.join(STATUSES)}.")
        runs[run] = Run(
            identifier(variant, line),
            identifier(run, line),
            status,
            measure(seconds, line) if seconds else None,
            count_value(size, line) if size else None,
        )
    return Campaign(name, tuple(runs.values()))
