"""Unit tests for the standalone v2 urban siting point-estimate reanalysis script.

Uses a tiny hand-worked synthetic v2 aggregate ZIP with:
- 2 plans: ``baseline`` (reference) and ``upgrade`` (candidate)
- 2 policies: ``ingress`` and ``least-loaded``
- 4 traces across 2 strata (``weekday/am`` 0.75, ``weekday/pm`` 0.25) and 2 blocks
  (``A`` holds two ``am`` traces and one ``pm`` trace; ``B`` holds one ``am`` trace)
- 3 zones (``z1``, ``z2``, ``outside``) and 1 group set ``tier`` (``core`` = ``z1``+``z2``,
  ``outside`` = ``outside``), with ``z2`` having zero offers on trace 4.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import sys
import warnings
import zipfile
from collections.abc import Mapping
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

# Upgrade z1 on_time counts per (trace, seed) for policy "ingress"; baseline is always 5/10.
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


def cell_counts(plan: str, trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
    if zone == "z2":
        return (0, 0) if trace == 4 else (10, 5)
    if zone == "outside":
        return (10, 4)
    if plan == "baseline":
        return (10, 5)
    if policy == "ingress":
        return (10, UPGRADE_Z1_INGRESS[trace][seed - 1])
    return (10, 8)


def members(*, include_groups: bool = True) -> dict[str, str]:
    cells: list[list[Any]] = []
    for plan in ("baseline", "upgrade"):
        for trace in range(1, 5):
            for seed in (1, 2):
                for policy in POLICIES:
                    for zone in ZONES:
                        offered, on_time = cell_counts(plan, trace, seed, policy, zone)
                        for idx, bin_start_us in enumerate(BINS):
                            b_off = offered // 2 + idx * (offered % 2)
                            b_on = on_time // 2 + idx * (on_time % 2)
                            ingress = "rsu-01" if (plan == "upgrade" and b_off > 0) else ""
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
            f"{CONTEXTS[t - 1][1]}/{CONTEXTS[t - 1][2]}",
            t,
            CONTEXTS[t - 1][3],
            "upgrade",
            "baseline",
            policy,
            0,
            "independent",
            "false",
            value,
        ]
        for (policy, scope, zone_id, group_set, group), values in TRACE_MEANS.items()
        if include_groups or scope != "group"
        for t, value in values.items()
    ]

    effect_rows: list[list[Any]] = []
    for (policy, scope, zone_id, group_set, group, stratum), (mean, n_units) in EFFECTS.items():
        if not include_groups and scope == "group":
            continue
        if mean is None:
            status = "zero_denominator"
        elif stratum == "":
            status = "incomplete_blocks"
        else:
            status = "too_few_blocks"
        effect_rows.append(
            [
                scope,
                zone_id,
                group_set,
                group,
                stratum,
                "upgrade",
                "baseline",
                policy,
                0,
                "independent",
                "false",
                mean,
                n_units,
                status,
                None,
                None,
                None,
                None,
            ]
        )

    settings = {
        "format": "traffictwin.urban.settings.v2",
        "contexts": [
            {"recorded_date": d, "day_type": dt, "period": p, "block_id": b}
            for d, dt, p, b in CONTEXTS
        ],
        "weights": WEIGHTS,
        "policies": list(POLICIES),
        "ages_ms": [0],
        "variants": ["independent"],
        "outages": [],
        "seeds_per_trace": 2,
        "bin_s": 60,
        "duration_s": 120,
        "min_spans": 5,
    }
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
        for plan in ("baseline", "upgrade")
        for trace in range(1, 5)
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
        "reference": "baseline",
        "plans": [
            {"plan": "baseline", "protocol": {"design": {"settings": settings}}},
            {"plan": "upgrade", "protocol": {"design": {"settings": settings}}},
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
        "upgrade,3,1,ingress,0,independent,false,z1,rsu-01,60000000,5,3,",
        "upgrade,3,1,ingress,0,independent,false,z1,rsu-01,60000000,5,4,",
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
    with pytest.raises(tool.MismatchError, match="disagrees with estimate"):
        tool.reanalyse(pack(wrong_status))

    wrong_incomplete = edit(
        files,
        "effects.csv",
        "overall,,,,,upgrade,baseline,ingress,0,independent,false,0.04375,2,incomplete_blocks",
        "overall,,,,,upgrade,baseline,ingress,0,independent,false,0.04375,2,too_few_blocks",
    )
    with pytest.raises(tool.MismatchError, match="block completeness"):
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
