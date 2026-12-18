"""Unit tests for the standalone v2 urban siting point-estimate reanalysis script.

Uses a tiny hand-worked synthetic v2 aggregate ZIP with:
- 2 plans: ``baseline`` (reference) and ``upgrade`` (candidate)
- 2 policies: ``ingress`` and ``least-loaded``
- 4 traces across 2 strata (``weekday/am`` 0.75, ``weekday/pm`` 0.25) and 2 blocks
  (``A`` holds two ``am`` traces and one ``pm`` trace; ``B`` holds one ``am`` trace)
- 3 zones (``z1``, ``z2``, ``outside``) and 1 group set ``tier`` (``core`` = ``z1``+``z2``,
  ``outside`` = ``outside``), with ``z2`` having zero offers on trace 4.
- 2 seeds per trace from ``first_seed`` 1, so trace ``t`` runs seeds ``2t - 1`` and ``2t``.

Fields follow the actual v2 package schema; values are tiny synthetic counts only.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import sys
import warnings
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "examples" / "reanalyse_siting.py"

CONTEXTS = [
    ("2026-03-02", "weekday", "am", "A"),
    ("2026-03-02", "weekday", "am", "A"),
    ("2026-03-03", "weekday", "am", "B"),
    ("2026-03-02", "weekday", "pm", "A"),
]
WEIGHTS = {"weekday/am": 0.75, "weekday/pm": 0.25}
POLICIES = ("ingress", "least-loaded")
ZONES = ("z1", "z2", "outside")
BINS = (0, 60_000_000)
FIRST_SEED = 1
SEEDS_PER_TRACE = 2

# Upgrade z1 on_time counts per (trace, seed index) for policy "ingress"; baseline is 5/10.
UPGRADE_Z1_INGRESS = {1: (7, 9), 2: (5, 5), 3: (6, 6), 4: (4, 8)}

# Hand-worked trace means: (policy, scope, zone_id, group_set, group) -> {trace: mean}
TRACE_MEANS: dict[tuple[str, str, str, str, str], dict[int, float | None]] = {
    ("ingress", "overall", "", "", ""): {1: 0.1, 2: 0.0, 3: 1 / 30, 4: 0.05},
    ("ingress", "zone", "z1", "", ""): {1: 0.3, 2: 0.0, 3: 0.1, 4: 0.1},
    ("ingress", "zone", "z2", "", ""): {1: 0.0, 2: 0.0, 3: 0.0, 4: None},
    ("ingress", "zone", "outside", "", ""): {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0},
    ("ingress", "group", "", "tier", "core"): {1: 0.15, 2: 0.0, 3: 0.05, 4: 0.1},
    ("ingress", "group", "", "tier", "outside"): {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0},
    ("least-loaded", "overall", "", "", ""): {1: 0.1, 2: 0.1, 3: 0.1, 4: 0.15},
    ("least-loaded", "zone", "z1", "", ""): {1: 0.3, 2: 0.3, 3: 0.3, 4: 0.3},
    ("least-loaded", "zone", "z2", "", ""): {1: 0.0, 2: 0.0, 3: 0.0, 4: None},
    ("least-loaded", "zone", "outside", "", ""): {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0},
    ("least-loaded", "group", "", "tier", "core"): {1: 0.15, 2: 0.15, 3: 0.15, 4: 0.3},
    ("least-loaded", "group", "", "tier", "outside"): {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0},
}

# Hand-worked effects: (policy, scope, zone_id, group_set, group, stratum) -> (mean, n_units)
EFFECTS: dict[tuple[str, str, str, str, str, str], tuple[float | None, int]] = {
    ("ingress", "overall", "", "", "", ""): (0.04375, 2),
    ("ingress", "overall", "", "", "", "weekday/am"): (1 / 24, 2),
    ("ingress", "overall", "", "", "", "weekday/pm"): (0.05, 1),
    ("ingress", "zone", "z1", "", "", ""): (0.11875, 2),
    ("ingress", "zone", "z1", "", "", "weekday/am"): (0.125, 2),
    ("ingress", "zone", "z1", "", "", "weekday/pm"): (0.1, 1),
    ("ingress", "zone", "z2", "", "", ""): (None, 2),
    ("ingress", "zone", "z2", "", "", "weekday/am"): (0.0, 2),
    ("ingress", "zone", "z2", "", "", "weekday/pm"): (None, 1),
    ("ingress", "zone", "outside", "", "", ""): (0.0, 2),
    ("ingress", "zone", "outside", "", "", "weekday/am"): (0.0, 2),
    ("ingress", "zone", "outside", "", "", "weekday/pm"): (0.0, 1),
    ("ingress", "group", "", "tier", "core", ""): (0.071875, 2),
    ("ingress", "group", "", "tier", "core", "weekday/am"): (0.0625, 2),
    ("ingress", "group", "", "tier", "core", "weekday/pm"): (0.1, 1),
    ("ingress", "group", "", "tier", "outside", ""): (0.0, 2),
    ("ingress", "group", "", "tier", "outside", "weekday/am"): (0.0, 2),
    ("ingress", "group", "", "tier", "outside", "weekday/pm"): (0.0, 1),
    ("least-loaded", "overall", "", "", "", ""): (0.1125, 2),
    ("least-loaded", "overall", "", "", "", "weekday/am"): (0.1, 2),
    ("least-loaded", "overall", "", "", "", "weekday/pm"): (0.15, 1),
    ("least-loaded", "zone", "z1", "", "", ""): (0.3, 2),
    ("least-loaded", "zone", "z1", "", "", "weekday/am"): (0.3, 2),
    ("least-loaded", "zone", "z1", "", "", "weekday/pm"): (0.3, 1),
    ("least-loaded", "zone", "z2", "", "", ""): (None, 2),
    ("least-loaded", "zone", "z2", "", "", "weekday/am"): (0.0, 2),
    ("least-loaded", "zone", "z2", "", "", "weekday/pm"): (None, 1),
    ("least-loaded", "zone", "outside", "", "", ""): (0.0, 2),
    ("least-loaded", "zone", "outside", "", "", "weekday/am"): (0.0, 2),
    ("least-loaded", "zone", "outside", "", "", "weekday/pm"): (0.0, 1),
    ("least-loaded", "group", "", "tier", "core", ""): (0.1875, 2),
    ("least-loaded", "group", "", "tier", "core", "weekday/am"): (0.15, 2),
    ("least-loaded", "group", "", "tier", "core", "weekday/pm"): (0.3, 1),
    ("least-loaded", "group", "", "tier", "outside", ""): (0.0, 2),
    ("least-loaded", "group", "", "tier", "outside", "weekday/am"): (0.0, 2),
    ("least-loaded", "group", "", "tier", "outside", "weekday/pm"): (0.0, 1),
}

CELL_HEAD = [
    "plan",
    "trace",
    "seed",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "zone_id",
    "ingress",
    "bin_start_us",
    "offered",
    "on_time",
    "dropped",
    "dropped_queue_full",
    "dropped_rsu_unavailable",
    "dropped_channel_busy",
    "dropped_other",
    "status",
    "on_time_rate",
    "bin_start_utc",
    "bin_start_local",
    "bin_s",
    "offered_local",
    "offered_v2i",
]
TRACE_HEAD = [
    "scope",
    "zone_id",
    "group_set",
    "group",
    "stratum",
    "trace",
    "block_id",
    "plan",
    "reference",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "mean",
]
EFFECT_HEAD = [
    "scope",
    "zone_id",
    "group_set",
    "group",
    "stratum",
    "plan",
    "reference",
    "policy",
    "age_ms",
    "variant",
    "outage",
    "mean",
    "n_units",
    "status",
    "lower",
    "upper",
    "p_value",
    "holm_p_value",
]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("reanalyse_siting", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tool = load()


def table(head: list[str], rows: list[list[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(head)
    writer.writerows(
        ["" if v is None else repr(v) if isinstance(v, float) else v for v in row] for row in rows
    )
    return buffer.getvalue()


Counter = Callable[[str, int, int, str, str], tuple[int, int]]
Effects = Mapping[tuple[str, str, str, str, str, str], tuple[float | None, int]]
TraceMeans = Mapping[tuple[str, str, str, str, str], Mapping[int, float | None]]


def seed_of(trace: int, index: int) -> int:
    """Seed ``index`` of ``trace`` as the product assigns it from ``first_seed``."""
    return FIRST_SEED + (trace - 1) * SEEDS_PER_TRACE + index


def cell_counts(plan: str, trace: int, index: int, policy: str, zone: str) -> tuple[int, int]:
    if zone == "z2":
        return (0, 0) if trace == 4 else (10, 5)
    if zone == "outside":
        return (10, 4)
    if plan == "baseline":
        return (10, 5)
    if policy == "ingress":
        return (10, UPGRADE_Z1_INGRESS[trace][index])
    return (10, 8)


def legacy_status(mean: float | None, stratum: str) -> str:
    """Two incomplete blocks: point estimates only, weighted rows flag incomplete blocks."""
    if mean is None:
        return "zero_denominator"
    return "incomplete_blocks" if stratum == "" else "too_few_blocks"


def members(
    *,
    include_groups: bool = True,
    contexts: list[tuple[str, str, str, str]] = CONTEXTS,
    weights: Mapping[str, float] = WEIGHTS,
    counts: Counter = cell_counts,
    trace_means: TraceMeans = TRACE_MEANS,
    effects: Effects = EFFECTS,
    status_of: Callable[[float | None, str], str] = legacy_status,
    plans: tuple[str, ...] = ("baseline", "upgrade"),
    published: Mapping[tuple[str, str], tuple[TraceMeans, Effects]] | None = None,
) -> dict[str, str]:
    """Build package members; ``published`` maps ``(plan, reference)`` to its rows."""
    if published is None:
        published = {("upgrade", "baseline"): (trace_means, effects)}
    cells: list[list[Any]] = []
    for plan in plans:
        for trace in range(1, len(contexts) + 1):
            for index in range(SEEDS_PER_TRACE):
                seed = seed_of(trace, index)
                for policy in POLICIES:
                    for zone in ZONES:
                        offered, on_time = counts(plan, trace, index, policy, zone)
                        for idx, bin_start_us in enumerate(BINS):
                            b_off = offered // 2 + idx * (offered % 2)
                            b_on = on_time // 2 + idx * (on_time % 2)
                            ingress = "rsu-01" if (plan != plans[0] and b_off > 0) else ""
                            off_local = b_off if ingress == "" else 0
                            off_v2i = b_off - off_local
                            rate = b_on / b_off if b_off else None
                            status = "complete" if b_off else "no_offers"
                            minute = f"08:0{idx}:00"
                            cells.append(
                                [
                                    plan,
                                    trace,
                                    seed,
                                    policy,
                                    0,
                                    "independent",
                                    "false",
                                    zone,
                                    ingress,
                                    bin_start_us,
                                    b_off,
                                    b_on,
                                    0,
                                    0,
                                    0,
                                    0,
                                    0,
                                    status,
                                    rate,
                                    f"2026-03-02T{minute}Z",
                                    f"2026-03-02T{minute}+00:00",
                                    60,
                                    off_local,
                                    off_v2i,
                                ]
                            )

    trace_rows = [
        [
            scope,
            zone_id,
            group_set,
            group,
            f"{contexts[t - 1][1]}/{contexts[t - 1][2]}",
            t,
            contexts[t - 1][3],
            plan,
            reference,
            policy,
            0,
            "independent",
            "false",
            value,
        ]
        for (plan, reference), (pair_means, _) in published.items()
        for (policy, scope, zone_id, group_set, group), values in pair_means.items()
        if include_groups or scope != "group"
        for t, value in values.items()
    ]

    effect_rows: list[list[Any]] = []
    for (plan, reference), (_, pair_effects) in published.items():
        for (policy, scope, zone_id, group_set, group, stratum), (
            mean,
            n_units,
        ) in pair_effects.items():
            if not include_groups and scope == "group":
                continue
            effect_rows.append(
                [
                    scope,
                    zone_id,
                    group_set,
                    group,
                    stratum,
                    plan,
                    reference,
                    policy,
                    0,
                    "independent",
                    "false",
                    mean,
                    n_units,
                    status_of(mean, stratum),
                    None,
                    None,
                    None,
                    None,
                ]
            )

    settings = {
        "format": "traffictwin.urban.settings.v1",
        "contexts": [
            {"recorded_date": d, "day_type": dt, "period": p, "block_id": b}
            for d, dt, p, b in contexts
        ],
        "weights": dict(weights),
        "time_zone": "UTC",
        "duration_s": 120,
        "bin_s": 60,
        "grid": {"columns": 2, "rows": 1, "size_m": 100.0, "x_m": 0.0, "y_m": 0.0},
        "rate": 0.1,
        "seeds_per_trace": SEEDS_PER_TRACE,
        "first_seed": FIRST_SEED,
        "ages_ms": [0],
        "policies": list(POLICIES),
        "variants": ["independent"],
        "outages": [],
        "repetitions": 1000,
        "resampling_seed": 202612,
    }
    design: dict[str, Any] = {"classes": [], "polygons": None, "settings": settings}
    support = [
        {
            "plan": plan,
            "trace": trace,
            "zone_id": zone,
            "bin_start_us": bin_start_us,
            "span_s": 60.0,
            "covered_s": 60.0,
            "spans": 6,
            "expected_tasks": 5.0,
            "low_support": False,
        }
        for plan in plans
        for trace in range(1, len(contexts) + 1)
        for zone in ZONES
        for bin_start_us in BINS
    ]
    groups = (
        [
            {"zone_id": "z1", "group_set": "tier", "group": "core"},
            {"zone_id": "z2", "group_set": "tier", "group": "core"},
            {"zone_id": "outside", "group_set": "tier", "group": "outside"},
        ]
        if include_groups
        else []
    )
    protocol = {
        "format": "traffictwin.urban.protocol.v2",
        "evidence": "SIMULATED_EXPLORATORY",
        "mobility_source_class": "synthetic",
        "protocol_sha256": "0" * 64,
        "reference": plans[0],
        "plans": [
            {
                "plan": plan,
                "protocol": {
                    "design": {**design, "sites": [{"rsu_id": f"rsu-{plan}"}]},
                    "sites_geojson": {"type": "FeatureCollection", "features": [], "plan": plan},
                    "protocol_sha256": str(number) * 64,
                    "run_count": 4 * len(contexts),
                },
            }
            for number, plan in enumerate(plans)
        ],
        "groups": groups,
        "min_spans": 5,
        "run_count": 32,
        "expected_tasks": 100,
        "support": support,
        "resolution": {
            "n_blocks": 2,
            "complete_blocks": False,
            "method": "paired_block",
            "min_p": None,
            "families": [],
            "note": "Synthetic fixture",
        },
    }
    return {
        "protocol.json": json.dumps(protocol, indent=2),
        "cells.csv": table(CELL_HEAD, cells),
        "trace_means.csv": table(TRACE_HEAD, trace_rows),
        "effects.csv": table(EFFECT_HEAD, effect_rows),
    }


def pack(files: Mapping[str, str | bytes], extra: tuple[tuple[str, str], ...] = ()) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, data in [*files.items(), *extra]:
            archive.writestr(name, data)
    return target.getvalue()


def edit(files: dict[str, str], name: str, old: str, new: str) -> dict[str, str]:
    assert files[name].count(old) == 1, old
    return {**files, name: files[name].replace(old, new)}


def rewrite(
    files: dict[str, str], name: str, change: Callable[[dict[str, str]], dict[str, str] | None]
) -> dict[str, str]:
    """Apply ``change`` to every data row of one CSV; ``None`` drops the row."""
    rows = list(csv.DictReader(io.StringIO(files[name])))
    head = list(rows[0])
    kept = [new for row in rows if (new := change(dict(row))) is not None]
    return {**files, name: table(head, [[row[column] for column in head] for row in kept])}


def with_protocol(
    files: dict[str, str], change: Callable[[dict[str, Any]], None]
) -> dict[str, str]:
    protocol = json.loads(files["protocol.json"])
    change(protocol)
    return {**files, "protocol.json": json.dumps(protocol)}


def with_settings(
    files: dict[str, str], change: Callable[[dict[str, Any]], None]
) -> dict[str, str]:
    """Change the frozen settings of every plan alike."""

    def apply(protocol: dict[str, Any]) -> None:
        for entry in protocol["plans"]:
            change(entry["protocol"]["design"]["settings"])

    return with_protocol(files, apply)


def updater(change: dict[str, Any]) -> Callable[[dict[str, Any]], None]:
    return lambda settings: settings.update(change)


def uniform_counts(plan: str, trace: int, index: int, policy: str, zone: str) -> tuple[int, int]:
    """Upgrade lifts z1 from 5/10 to 8/10 on every run; other zones are unchanged."""
    if zone == "z1":
        return (10, 8) if plan == "upgrade" else (10, 5)
    return (10, 5) if zone == "z2" else (10, 4)


def uniform_members(n_blocks: int) -> dict[str, str]:
    """One stratum observed once in each of ``n_blocks`` complete blocks."""
    contexts = [(f"2026-03-0{n + 2}", "weekday", "am", f"B{n}") for n in range(n_blocks)]
    # overall (8+5+4 vs 5+5+4)/30 = 0.1, z1 0.3, core (8+5 vs 5+5)/20 = 0.15, others 0.
    values = {
        ("overall", "", "", ""): 0.1,
        ("zone", "z1", "", ""): 0.3,
        ("zone", "z2", "", ""): 0.0,
        ("zone", "outside", "", ""): 0.0,
        ("group", "", "tier", "core"): 0.15,
        ("group", "", "tier", "outside"): 0.0,
    }
    trace_means = {
        (policy, *scope): dict.fromkeys(range(1, n_blocks + 1), value)
        for policy in POLICIES
        for scope, value in values.items()
    }
    effects = {
        (policy, *scope, stratum): (value, n_blocks)
        for policy in POLICIES
        for scope, value in values.items()
        for stratum in ("", "weekday/am")
    }
    expected = "available" if n_blocks >= 3 else "too_few_blocks"
    return members(
        contexts=contexts,
        weights={"weekday/am": 1.0},
        counts=uniform_counts,
        trace_means=trace_means,
        effects=effects,
        status_of=lambda mean, stratum: expected,
    )


def test_recomputes_plan_zone_group_and_weighted_estimates() -> None:
    assert tool.reanalyse(pack(members())) == {
        "plans": 1,
        "effects": 36,
        "trace_means": 48,
        "unavailable": 4,
    }


def test_empty_groups_accepted_when_no_group_rows_published() -> None:
    assert tool.reanalyse(pack(members(include_groups=False))) == {
        "plans": 1,
        "effects": 24,
        "trace_means": 32,
        "unavailable": 4,
    }


def test_block_votes_once_and_tolerance_bounds() -> None:
    files = members()
    pooled = (0.15 + 0.0 + 0.05) / 3
    wrong = edit(
        files,
        "effects.csv",
        "group,,tier,core,weekday/am,upgrade,baseline,ingress,0,independent,false,0.0625,",
        f"group,,tier,core,weekday/am,upgrade,baseline,ingress,0,independent,false,{pooled!r},",
    )
    with pytest.raises(tool.MismatchError, match="mean differs for"):
        tool.reanalyse(pack(wrong))

    near = edit(files, "effects.csv", ",0.071875,", ",0.0718750000001,")
    assert tool.reanalyse(pack(near))["effects"] == 36

    far = edit(files, "effects.csv", ",0.071875,", ",0.0719,")
    with pytest.raises(tool.MismatchError, match="1 disagreement"):
        tool.reanalyse(pack(far))


def test_mutated_counts_and_origin_offered_mismatch() -> None:
    files = members()
    # Mutate on_time in one upgrade cell: propagates to overall, z1 and tier/core.
    changed = edit(
        files,
        "cells.csv",
        "upgrade,3,5,ingress,0,independent,false,z1,rsu-01,60000000,5,3,",
        "upgrade,3,5,ingress,0,independent,false,z1,rsu-01,60000000,5,4,",
    )
    with pytest.raises(tool.MismatchError) as caught:
        tool.reanalyse(pack(changed))
    text = str(caught.value)
    assert "trace_means.csv: mean differs" in text
    assert "effects.csv: mean differs" in text
    assert "60000000" not in text  # Raw cell rows are never echoed.

    # Mutate offered count in upgrade only: must fail BEFORE rates on origin mismatch.
    origin_bad = edit(
        files,
        "cells.csv",
        "upgrade,1,1,ingress,0,independent,false,z1,rsu-01,0,5,3,0,0,0,0,0,complete,0.6,"
        "2026-03-02T08:00:00Z,2026-03-02T08:00:00+00:00,60,0,5",
        "upgrade,1,1,ingress,0,independent,false,z1,rsu-01,0,6,3,0,0,0,0,0,complete,0.5,"
        "2026-03-02T08:00:00Z,2026-03-02T08:00:00+00:00,60,0,6",
    )
    with pytest.raises(ValueError, match="Offered origin counts differ") as origin_err:
        tool.reanalyse(pack(origin_bad))
    assert not isinstance(origin_err.value, tool.MismatchError)

    # Violate offered_local + offered_v2i == offered.
    split_bad = edit(
        files,
        "cells.csv",
        "2026-03-02T08:00:00+00:00,60,0,5\nupgrade,1,1,ingress,0,independent,false,z1,rsu-01,60",
        "2026-03-02T08:00:00+00:00,60,1,5\nupgrade,1,1,ingress,0,independent,false,z1,rsu-01,60",
    )
    with pytest.raises(ValueError, match="offered_local \\+ offered_v2i"):
        tool.reanalyse(pack(split_bad))


def test_missing_outcomes_n_units_and_status_checks() -> None:
    files = members()
    imputed_effect = edit(
        files,
        "effects.csv",
        "zone,z2,,,weekday/pm,upgrade,baseline,ingress,0,independent,false,,1,zero_denominator",
        "zone,z2,,,weekday/pm,upgrade,baseline,ingress,0,independent,false,0.0,1,zero_denominator",
    )
    with pytest.raises(tool.MismatchError, match="mean differs"):
        tool.reanalyse(pack(imputed_effect))

    wrong_status = edit(
        files,
        "effects.csv",
        "zone,z2,,,weekday/am,upgrade,baseline,ingress,0,independent,false,0.0,2,too_few_blocks",
        "zone,z2,,,weekday/am,upgrade,baseline,ingress,0,independent,false,0.0,2,zero_denominator",
    )
    with pytest.raises(tool.MismatchError, match="status zero_denominator should be too_few"):
        tool.reanalyse(pack(wrong_status))

    wrong_incomplete = edit(
        files,
        "effects.csv",
        "overall,,,,,upgrade,baseline,ingress,0,independent,false,0.04375,2,incomplete_blocks",
        "overall,,,,,upgrade,baseline,ingress,0,independent,false,0.04375,2,too_few_blocks",
    )
    with pytest.raises(tool.MismatchError, match="status too_few_blocks should be incomplete"):
        tool.reanalyse(pack(wrong_incomplete))

    wrong_units = edit(
        files,
        "effects.csv",
        "overall,,,,weekday/pm,upgrade,baseline,ingress,0,independent,false,0.05,1,too_few_blocks",
        "overall,,,,weekday/pm,upgrade,baseline,ingress,0,independent,false,0.05,2,too_few_blocks",
    )
    with pytest.raises(tool.MismatchError, match="n_units 2 should be 1"):
        tool.reanalyse(pack(wrong_units))


def test_completeness_duplicates_and_tampered_rows() -> None:
    files = members()
    line = (
        "zone,z1,,,weekday/pm,upgrade,baseline,ingress,0,independent,false,"
        "0.1,1,too_few_blocks,,,,\n"
    )
    with pytest.raises(tool.MismatchError, match="expected row .* is missing"):
        tool.reanalyse(pack(edit(files, "effects.csv", line, "")))
    with pytest.raises(tool.MismatchError, match="unexpected row"):
        tool.reanalyse(
            pack({**files, "effects.csv": files["effects.csv"] + line.replace("z1", "z9")})
        )
    with pytest.raises(ValueError, match="repeats a row"):
        tool.reanalyse(pack({**files, "effects.csv": files["effects.csv"] + line}))

    # Duplicate a cell row.
    first_cell = files["cells.csv"].splitlines()[1] + "\n"
    with pytest.raises(ValueError, match="repeats a cell key"):
        tool.reanalyse(pack({**files, "cells.csv": files["cells.csv"] + first_cell}))

    # Drop a bin row from cells.csv.
    with pytest.raises(ValueError, match="missing expected zone or bin"):
        tool.reanalyse(pack(edit(files, "cells.csv", first_cell, "")))


def test_group_set_must_include_outside() -> None:
    files = members()
    protocol = json.loads(files["protocol.json"])
    protocol["groups"] = [g for g in protocol["groups"] if g["zone_id"] != "outside"]
    files["protocol.json"] = json.dumps(protocol)
    with pytest.raises(ValueError, match="must cover every zone including outside"):
        tool.reanalyse(pack(files))


def test_fails_closed_on_bad_zip_bom_and_malformed_inputs() -> None:
    files = members()
    for raw, message in [
        (b"not a zip", "not a readable ZIP"),
        (pack({k: v for k, v in files.items() if k != "cells.csv"}), "lacks required"),
        (pack(files, (("cells.csv", files["cells.csv"]),)), "repeated member"),
        (
            pack({**files, "protocol.json": b"\xef\xbb\xbf" + files["protocol.json"].encode()}),
            "UTF-8 BOM",
        ),
        (
            pack({**files, "cells.csv": b"\xef\xbb\xbf" + files["cells.csv"].encode()}),
            "UTF-8 BOM",
        ),
    ]:
        with pytest.raises(ValueError, match=message):
            tool.reanalyse(raw)

    bad_bool = edit(
        files,
        "cells.csv",
        "baseline,1,1,ingress,0,independent,false,z1,,0,",
        "baseline,1,1,ingress,0,independent,False,z1,,0,",
    )
    with pytest.raises(ValueError, match="lowercase true or false"):
        tool.reanalyse(pack(bad_bool))

    bad_json = edit(
        files, "protocol.json", '\n  "min_spans": 5', '\n  "min_spans": 5, "min_spans": 6'
    )
    with pytest.raises(ValueError, match="unique-key"):
        tool.reanalyse(pack(bad_json))


def test_cli_pass_fail_and_no_private_path_leak(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "good.zip"
    bad = tmp_path / "bad.zip"
    good.write_bytes(pack(members()))
    bad.write_bytes(pack(edit(members(), "effects.csv", ",0.071875,", ",0.2,")))

    assert tool.main([str(good)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PASS: 36 effect rows and 48 trace means")
    assert "point estimates only" in out
    assert "integrity" in out and "uncertainty" in out

    assert tool.main([str(bad)]) == 1
    assert capsys.readouterr().err.startswith("FAIL: 1 disagreement")

    secret_missing = tmp_path / "private_secret_dir" / "hidden.zip"
    assert tool.main([str(secret_missing)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("FAIL: ")
    assert "private_secret_dir" not in err and "hidden.zip" not in err

    assert tool.main([]) == 1
    assert capsys.readouterr().err.startswith("FAIL: usage:")


@pytest.mark.parametrize(("n_blocks", "status"), [(2, "too_few_blocks"), (3, "available")])
def test_status_follows_the_three_block_minimum(n_blocks: int, status: str) -> None:
    files = uniform_members(n_blocks)
    assert tool.reanalyse(pack(files)) == {
        "plans": 1,
        "effects": 24,
        "trace_means": 12 * n_blocks,
        "unavailable": 0,
    }
    other = "available" if status == "too_few_blocks" else "too_few_blocks"
    for stratum in ("", "weekday/am"):

        def drift(row: dict[str, str], stratum: str = stratum) -> dict[str, str]:
            if row["scope"] == "overall" and row["stratum"] == stratum:
                row["status"] = other
            return row

        with pytest.raises(tool.MismatchError, match=f"status {other} should be {status}"):
            tool.reanalyse(pack(rewrite(files, "effects.csv", drift)))


def test_legacy_two_block_strata_cannot_claim_available() -> None:
    files = edit(
        members(),
        "effects.csv",
        "overall,,,,weekday/am,upgrade,baseline,ingress,0,independent,false,"
        "0.041666666666666664,2,too_few_blocks",
        "overall,,,,weekday/am,upgrade,baseline,ingress,0,independent,false,"
        "0.041666666666666664,2,available",
    )
    with pytest.raises(tool.MismatchError, match="status available should be too_few_blocks"):
        tool.reanalyse(pack(files))


def test_seeds_must_follow_first_seed_and_seeds_per_trace() -> None:
    files = members()

    # Declared seeds that the cells do not hold, and cells that are not declared.
    for change in ({"first_seed": 2}, {"first_seed": 101}):
        with pytest.raises(ValueError, match="outside the declared grid"):
            tool.reanalyse(pack(with_settings(files, updater(change))))
    # Three seeds per trace move trace 2 to seeds 4-6, so its seed 3 is undeclared.
    with pytest.raises(ValueError, match="row 25 names a plan, seed"):
        tool.reanalyse(pack(with_settings(files, updater({"seeds_per_trace": 3}))))
    with pytest.raises(ValueError, match=r"first_seed must be an integer from 0 to 1000000"):
        tool.reanalyse(pack(with_settings(files, updater({"first_seed": -1}))))

    # Trace 2 reuses trace 1 seed numbers: each trace owns its own seed range.
    def reuse(row: dict[str, str]) -> dict[str, str]:
        if row["trace"] == "2":
            row["seed"] = str(int(row["seed"]) - SEEDS_PER_TRACE)
        return row

    with pytest.raises(ValueError, match="row 25 names a plan, seed"):
        tool.reanalyse(pack(rewrite(files, "cells.csv", reuse)))

    negative = edit(
        files,
        "cells.csv",
        "baseline,1,1,ingress,0,independent,false,z1,,0,",
        "baseline,1,-1,ingress,0,independent,false,z1,,0,",
    )
    with pytest.raises(ValueError, match="seed must be an integer from 0"):
        tool.reanalyse(pack(negative))


def test_offered_denominators_must_match_across_policies() -> None:
    def extra_task(row: dict[str, str]) -> dict[str, str]:
        # Same extra task in both plans, so plans still agree within the policy.
        if (row["trace"], row["seed"], row["policy"], row["zone_id"], row["bin_start_us"]) == (
            "1",
            "1",
            "least-loaded",
            "outside",
            "0",
        ):
            row["offered"] = str(int(row["offered"]) + 1)
            split = "offered_local" if row["ingress"] == "" else "offered_v2i"
            row[split] = str(int(row[split]) + 1)
        return row

    with pytest.raises(ValueError, match="differ between plan baseline policy least-loaded") as err:
        tool.reanalyse(pack(rewrite(members(), "cells.csv", extra_task)))
    assert not isinstance(err.value, tool.MismatchError)


def test_candidate_plans_share_every_frozen_setting_but_sites() -> None:
    files = members()
    plans = json.loads(files["protocol.json"])["plans"]
    assert plans[0]["protocol"]["design"]["sites"] != plans[1]["protocol"]["design"]["sites"]

    def candidate(change: Callable[[dict[str, Any]], None]) -> dict[str, str]:
        return with_protocol(files, lambda p: change(p["plans"][1]["protocol"]))

    for change in (
        lambda p: p["design"]["settings"].update(rate=0.2),
        lambda p: p["design"]["settings"].update(first_seed=3),
        lambda p: p["design"].update(classes=[{"name": "other"}]),
        lambda p: p.update(run_count=99),
        lambda p: p.pop("run_count"),
    ):
        with pytest.raises(ValueError, match="only the site table may differ"):
            tool.reanalyse(pack(candidate(change)))


def test_plan_names_are_unique_ignoring_case_and_bounded() -> None:
    files = members()
    with pytest.raises(ValueError, match="unique ignoring case"):
        tool.reanalyse(pack(with_protocol(files, lambda p: p["plans"][1].update(plan="BaseLine"))))
    with pytest.raises(ValueError, match="plans must be a list of 2 to 4"):
        tool.reanalyse(pack(with_protocol(files, lambda p: p.update(plans=p["plans"] * 3))))
    with pytest.raises(ValueError, match="exactly plan and protocol"):
        tool.reanalyse(pack(with_protocol(files, lambda p: p["plans"][1].update(note="x"))))


@pytest.mark.parametrize(
    "key",
    [
        "contexts",
        "weights",
        "policies",
        "ages_ms",
        "variants",
        "outages",
        "first_seed",
        "seeds_per_trace",
        "duration_s",
        "bin_s",
        "format",
    ],
)
def test_settings_must_declare_every_grid(key: str) -> None:
    with pytest.raises(ValueError, match="settings|Stratum weights|contexts"):
        tool.reanalyse(pack(with_settings(members(), lambda settings: settings.pop(key))))


def test_declared_condition_grid_matches_cells() -> None:
    files = members()
    # 2 plans x 8 trace seeds per extra condition, times 2 policies unless adding a policy.
    grids: tuple[tuple[dict[str, Any], int], ...] = (
        ({"ages_ms": [0, 100]}, 32),
        ({"variants": ["independent", "shared"]}, 32),
        ({"outages": [{"rsu_id": "rsu-01", "start_us": 0, "end_us": 1}]}, 32),
        ({"policies": ["ingress", "least-loaded", "random"]}, 16),
    )
    for change, missing in grids:
        with pytest.raises(ValueError, match=f"lacks {missing} declared"):
            tool.reanalyse(pack(with_settings(files, updater(change))))
    with pytest.raises(ValueError, match="outside the declared grid"):
        tool.reanalyse(pack(with_settings(files, lambda s: s.update(ages_ms=[5]))))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"seeds_per_trace": 10**12}, "seeds_per_trace must be an integer from 1 to 40"),
        ({"first_seed": 10**30}, "first_seed must be an integer"),
        ({"first_seed": 1.0}, "first_seed must be an integer"),
        ({"first_seed": True}, "first_seed must be an integer"),
        ({"ages_ms": list(range(11))}, "ages_ms must be a list of 1 to 10"),
        ({"ages_ms": [0, 0]}, "ages_ms must not repeat"),
        ({"policies": ["ingress"]}, "policies must be a list of 2 to 4"),
        ({"variants": ["independent"] * 5}, "variants must be a list of 1 to 4"),
        ({"outages": [{}] * 33}, "outages must be a list of 0 to 32"),
        ({"duration_s": 10**9}, "duration_s must be an integer from 10 to 3600"),
        ({"bin_s": 50}, "whole number of bins"),
        ({"seeds_per_trace": 40, "ages_ms": list(range(10))}, "more than 4096 runs"),
    ],
)
def test_settings_bounds_stop_runaway_grids(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        tool.reanalyse(pack(with_settings(members(), lambda s: s.update(change))))


def test_contexts_bounded_and_one_block_per_date() -> None:
    files = members()
    with pytest.raises(ValueError, match="contexts must be a list of 1 to 40"):
        tool.reanalyse(pack(with_settings(files, lambda s: s.update(contexts=s["contexts"] * 11))))

    def split_date(settings: dict[str, Any]) -> None:
        settings["contexts"][2]["recorded_date"] = settings["contexts"][0]["recorded_date"]

    with pytest.raises(ValueError, match="already used recorded date in another block"):
        tool.reanalyse(pack(with_settings(files, split_date)))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda g: g.append({"zone_id": "z1", "group_set": "tier", "group": "core"}),
            "repeats a zone within group_set tier",
        ),
        (
            lambda g: g[2].update(group="core"),  # outside zone pooled into core
            "must keep outside as its own group",
        ),
        (
            lambda g: g[0].update(group="outside"),  # z1 relabelled as the outside group
            "must keep outside as its own group",
        ),
        (
            lambda g: g.extend(
                {"zone_id": "z1", "group_set": f"s{n}", "group": "core"} for n in range(5)
            ),
            "at most 4 group sets",
        ),
        (
            lambda g: g.extend(
                {"zone_id": z, "group_set": f"s{n}", "group": "g"} for n in range(4) for z in ZONES
            ),
            "groups must be a list of 0 to 12",
        ),
        (lambda g: g[0].update(note="x"), "must hold zone_id, group_set, group"),
        (lambda g: g[0].update(zone_id="z9"), "undeclared zone"),
    ],
)
def test_group_assignments_are_well_formed(
    change: Callable[[list[dict[str, str]]], None], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        tool.reanalyse(pack(with_protocol(members(), lambda p: change(p["groups"]))))


def test_second_group_set_is_recomputed() -> None:
    files = members()
    extra = [{**g, "group_set": "ring"} for g in json.loads(files["protocol.json"])["groups"]]
    files = with_protocol(files, lambda p: p["groups"].extend(extra))
    for name in ("trace_means.csv", "effects.csv"):
        rows = [line for line in files[name].splitlines(keepends=True) if ",tier," in line]
        files[name] += "".join(line.replace(",tier,", ",ring,") for line in rows)
    assert tool.reanalyse(pack(files))["effects"] == 48

    wrong = edit(
        files,
        "effects.csv",
        "group,,ring,core,,upgrade,baseline,ingress,0,independent,false,0.071875,",
        "group,,ring,core,,upgrade,baseline,ingress,0,independent,false,0.0725,",
    )
    with pytest.raises(tool.MismatchError, match="1 disagreement"):
        tool.reanalyse(pack(wrong))


def test_support_covers_every_plan_trace_zone_and_bin() -> None:
    files = members()
    with pytest.raises(ValueError, match="cover every plan, trace, zone and time bin"):
        tool.reanalyse(pack(with_protocol(files, lambda p: p["support"].pop())))
    with pytest.raises(ValueError, match="undeclared plan or time bin"):
        tool.reanalyse(
            pack(with_protocol(files, lambda p: p["support"][1].update(bin_start_us=30_000_000)))
        )

    def drop_outside(protocol: dict[str, Any]) -> None:
        protocol["support"] = [r for r in protocol["support"] if r["zone_id"] != "outside"]

    with pytest.raises(ValueError, match="must list the outside zone"):
        tool.reanalyse(pack(with_protocol(files, drop_outside)))


def test_result_is_invariant_to_row_order() -> None:
    files = members()
    shuffled = dict(files)
    for name in ("cells.csv", "trace_means.csv", "effects.csv"):
        head, *rows = files[name].splitlines(keepends=True)
        # Reverse, then interleave halves: no published or recomputed order survives.
        rows.reverse()
        half = len(rows) // 2
        mixed = [row for pair in zip(rows[half:], rows[:half], strict=False) for row in pair]
        shuffled[name] = head + "".join(mixed + rows[2 * half :])
    assert shuffled != files
    assert tool.reanalyse(pack(shuffled)) == tool.reanalyse(pack(files))


def test_row_cap_applies_while_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    files = members()
    head = files["cells.csv"].splitlines()[0]
    monkeypatch.setattr(tool, "MAX_ROWS", 5)
    with pytest.raises(ValueError, match="cells.csv row 1 has the wrong number of fields"):
        tool.read_table((head + "\n" * 1001).encode(), "cells.csv", tool.CELL_COLUMNS)
    full_width = "," * head.count(",") + "\n"
    with pytest.raises(ValueError, match="cells.csv has more than 5 rows"):
        tool.read_table(f"{head}\n{full_width * 1000}".encode(), "cells.csv", tool.CELL_COLUMNS)
    with pytest.raises(ValueError, match="cells.csv has more than 5 rows"):
        tool.reanalyse(pack(files))


# Optional pairwise comparisons --------------------------------------------------------

THREE_PLANS = ("baseline", "upgrade", "dense")
# Every plan serves z1 at 10 offers per run: baseline 5, upgrade 8 and dense 9 on time.
Z1_ON_TIME = {"baseline": 5, "upgrade": 8, "dense": 9}
PAIRWISE = (("upgrade", "baseline"), ("dense", "baseline"), ("dense", "upgrade"))


def three_plan_counts(plan: str, trace: int, index: int, policy: str, zone: str) -> tuple[int, int]:
    if zone == "z1":
        return (10, Z1_ON_TIME[plan])
    return (10, 5) if zone == "z2" else (10, 4)


def pair_rows(plan: str, reference: str, n_blocks: int) -> tuple[TraceMeans, Effects]:
    """Hand-worked ``plan - reference`` rows: z1 lift d over 10 offers, core /20, overall /30."""
    lift = Z1_ON_TIME[plan] - Z1_ON_TIME[reference]
    values = {
        ("overall", "", "", ""): lift / 30,
        ("zone", "z1", "", ""): lift / 10,
        ("zone", "z2", "", ""): 0.0,
        ("zone", "outside", "", ""): 0.0,
        ("group", "", "tier", "core"): lift / 20,
        ("group", "", "tier", "outside"): 0.0,
    }
    trace_means = {
        (policy, *scope): dict.fromkeys(range(1, n_blocks + 1), value)
        for policy in POLICIES
        for scope, value in values.items()
    }
    effects = {
        (policy, *scope, stratum): (value, n_blocks)
        for policy in POLICIES
        for scope, value in values.items()
        for stratum in ("", "weekday/am")
    }
    return trace_means, effects


def three_plan_members(
    pairs: tuple[tuple[str, str], ...] = PAIRWISE, *, pairwise: bool | None = True
) -> dict[str, str]:
    """Three plans in three complete blocks publishing ``pairs``; ``None`` omits the flag."""
    n_blocks = 3
    files = members(
        contexts=[(f"2026-03-0{n + 2}", "weekday", "am", f"B{n}") for n in range(n_blocks)],
        weights={"weekday/am": 1.0},
        counts=three_plan_counts,
        status_of=lambda mean, stratum: "available",
        plans=THREE_PLANS,
        published={pair: pair_rows(*pair, n_blocks) for pair in pairs},
    )
    if pairwise is None:
        return files
    return with_protocol(files, lambda p: p.update(pairwise=pairwise))


def test_pairwise_recomputes_every_later_minus_earlier_plan() -> None:
    # 6 scopes x 3 comparisons x 2 policies x (weighted + 1 stratum) and x 3 traces.
    assert tool.reanalyse(pack(three_plan_members())) == {
        "plans": 2,
        "effects": 72,
        "trace_means": 108,
        "unavailable": 0,
        "comparisons": 3,
    }
    design = tool.read_protocol(three_plan_members()["protocol.json"].encode())
    assert design.reference == "baseline"
    assert design.comparisons() == PAIRWISE

    # Four plans give six ordered comparisons; the default keeps the reference only.
    four = tool.ProtocolDesign(**{**vars(design), "plans": ("a", "b", "c", "d")})
    assert four.comparisons() == (
        ("b", "a"),
        ("c", "a"),
        ("c", "b"),
        ("d", "a"),
        ("d", "b"),
        ("d", "c"),
    )
    reference_only = tool.ProtocolDesign(**{**vars(design), "pairwise": False})
    assert reference_only.comparisons() == (("upgrade", "baseline"), ("dense", "baseline"))


def test_pairwise_sign_is_later_minus_earlier() -> None:
    files = three_plan_members()
    line = "zone,z1,,,,dense,upgrade,ingress,0,independent,false,"
    assert files["effects.csv"].count(line + "0.1,3,available") == 1
    flipped = edit(files, "effects.csv", line + "0.1,3,", line + "-0.1,3,")
    with pytest.raises(tool.MismatchError, match=r"(?s)1 disagreement.*effects.csv: mean differs"):
        tool.reanalyse(pack(flipped))


def test_default_three_plans_compare_reference_only() -> None:
    reference_pairs = PAIRWISE[:2]
    assert tool.reanalyse(pack(three_plan_members(reference_pairs, pairwise=None))) == {
        "plans": 2,
        "effects": 48,
        "trace_means": 72,
        "unavailable": 0,
    }
    # Without the flag a published later-minus-earlier pair is undeclared.
    with pytest.raises(tool.MismatchError, match="comparison dense minus upgrade is not declared"):
        tool.reanalyse(pack(three_plan_members(pairwise=None)))
    # With the flag the reference-only tables lack a declared pair.
    with pytest.raises(tool.MismatchError, match="comparison dense minus upgrade is missing"):
        tool.reanalyse(pack(three_plan_members(reference_pairs)))


@pytest.mark.parametrize("value", [False, None, 1, "true", [True], {"enabled": True}])
def test_pairwise_flag_must_be_strictly_true_when_present(value: object) -> None:
    with pytest.raises(ValueError, match="pairwise must be true when present"):
        files = with_protocol(three_plan_members(pairwise=None), lambda p: p.update(pairwise=value))
        tool.reanalyse(pack(files))


def test_pairwise_rejects_reversed_missing_and_duplicate_pairs() -> None:
    reversed_pair = (*PAIRWISE[:2], ("upgrade", "dense"))
    with pytest.raises(tool.MismatchError) as caught:
        tool.reanalyse(pack(three_plan_members(reversed_pair)))
    text = str(caught.value)
    assert "comparison dense minus upgrade is missing" in text
    assert "comparison upgrade minus dense is not declared" in text

    # A pair repeated against itself is not a comparison.
    self_pair = (*PAIRWISE, ("dense", "dense"))
    with pytest.raises(tool.MismatchError, match="comparison dense minus dense is not declared"):
        tool.reanalyse(pack(three_plan_members(self_pair)))

    # One row of an otherwise complete pair is still caught row by row.
    files = three_plan_members()
    line = "zone,z1,,,weekday/am,dense,upgrade,ingress,0,independent,false,0.1,3,available,,,,\n"
    with pytest.raises(tool.MismatchError, match="expected row .* is missing"):
        tool.reanalyse(pack(edit(files, "effects.csv", line, "")))
    with pytest.raises(ValueError, match="effects.csv row .* repeats a row"):
        tool.reanalyse(pack({**files, "effects.csv": files["effects.csv"] + line}))

    trace_line = next(
        row + "\n"
        for row in files["trace_means.csv"].splitlines()
        if ",dense,upgrade,least-loaded," in row
    )
    with pytest.raises(ValueError, match="trace_means.csv row .* repeats a row"):
        tool.reanalyse(pack({**files, "trace_means.csv": files["trace_means.csv"] + trace_line}))


def test_expected_table_size_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {name: data.encode() for name, data in three_plan_members().items()}
    design = tool.read_protocol(files["protocol.json"])
    overall, zones = tool.read_cells(files["cells.csv"], design)
    # Pairwise: 6 scopes x 3 comparisons x 2 policies x 3 traces = 108 trace means.
    monkeypatch.setattr(tool, "MAX_ROWS", 107)
    with pytest.raises(ValueError, match="implies tables of more than 107 rows"):
        tool.recompute(design, overall, zones)
    monkeypatch.setattr(tool, "MAX_ROWS", 108)
    assert len(tool.recompute(design, overall, zones)[0]) == 108
    # The same grid compared with the reference only implies 72 rows.
    monkeypatch.setattr(tool, "MAX_ROWS", 72)
    reference_only = tool.ProtocolDesign(**{**vars(design), "pairwise": False})
    assert len(tool.recompute(reference_only, overall, zones)[0]) == 72


def test_pairwise_cli_and_row_order_invariance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = three_plan_members()
    shuffled = dict(files)
    for name in ("cells.csv", "trace_means.csv", "effects.csv"):
        head, *rows = files[name].splitlines(keepends=True)
        shuffled[name] = head + "".join(reversed(rows))
    assert tool.reanalyse(pack(shuffled)) == tool.reanalyse(pack(files))

    package = tmp_path / "pairwise.zip"
    package.write_bytes(pack(shuffled))
    assert tool.main([str(package)]) == 0
    assert capsys.readouterr().out.startswith(
        "PASS: 72 effect rows and 108 trace means across 2 candidate plan(s) in 3 pairwise "
        "comparison(s) match recomputed point estimates"
    )
