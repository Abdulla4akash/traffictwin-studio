"""The standalone reanalysis example on a tiny hand-built urban study ZIP.

Design: four traces, two seeds, policies ``base`` (baseline) and ``alt``, one
condition, zones ``z1`` and ``z2`` and two strata with declared weights.

    trace 1  weekday/am  block A
    trace 2  weekday/am  block A   (block A holds two am traces: unequal groups)
    trace 3  weekday/am  block B
    trace 4  weekday/pm  block A   (zone z2 is empty here: sparse zone)

Every z1 cell offers 10 tasks with 5 on time for ``base``; ``alt`` is on time
for ALT[trace] tasks per seed. Zone z2 offers 10 with 5 on time for both
policies on traces 1 to 3 and nothing on trace 4. Expected values below were
worked out by hand, not by the script.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import sys
import warnings
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "examples" / "reanalyse_urban_study.py"
ALT = {1: (7, 9), 2: (5, 5), 3: (6, 6), 4: (4, 8)}
CONTEXTS = [
    ("2026-03-02", "weekday", "am", "A"),
    ("2026-03-02", "weekday", "am", "A"),
    ("2026-03-03", "weekday", "am", "B"),
    ("2026-03-02", "weekday", "pm", "A"),
]
STRATA = {"weekday/am": 0.75, "weekday/pm": 0.25}
COND = ("alt", "0", "v", "false")

# Trace means, by scope/zone. Overall: run totals over both zones.
TRACE_MEANS: dict[tuple[str, str], dict[int, float | None]] = {
    ("overall", ""): {1: 0.15, 2: 0.0, 3: 0.05, 4: 0.1},
    ("zone", "z1"): {1: 0.3, 2: 0.0, 3: 0.1, 4: 0.1},
    ("zone", "z2"): {1: 0.0, 2: 0.0, 3: 0.0, 4: None},
}
# (scope, zone, stratum) -> (mean, n_units). am: mean over blocks A and B where
# A is itself the mean of traces 1 and 2; weighted = 0.75 * am + 0.25 * pm.
EFFECTS: dict[tuple[str, str, str], tuple[float | None, int]] = {
    ("overall", "", ""): (0.071875, 2),
    ("overall", "", "weekday/am"): (0.0625, 2),
    ("overall", "", "weekday/pm"): (0.1, 1),
    ("zone", "z1", ""): (0.11875, 2),
    ("zone", "z1", "weekday/am"): (0.125, 2),
    ("zone", "z1", "weekday/pm"): (0.1, 1),
    ("zone", "z2", ""): (None, 2),
    ("zone", "z2", "weekday/am"): (0.0, 2),
    ("zone", "z2", "weekday/pm"): (None, 1),
}
RUN_HEAD = ["trace", "seed", "policy", "age_ms", "variant", "outage", "offered", "on_time"]
TRACE_HEAD = ["scope", "zone_id", "stratum", "trace", "block_id", "policy", "age_ms", "variant"]
TRACE_HEAD += ["outage", "mean"]
EFFECT_HEAD = ["scope", "zone_id", "stratum", "policy", "age_ms", "variant", "outage", "mean"]
EFFECT_HEAD += ["n_units", "status", "lower", "upper", "p_value", "holm_p_value"]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("reanalyse_urban_study", SCRIPT)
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
    writer.writerows(["" if v is None else repr(v) if isinstance(v, float) else v for v in row]
                     for row in rows)  # fmt: skip
    return buffer.getvalue()


def cell_counts(trace: int, seed: int, policy: str, zone: str) -> tuple[int, int]:
    if zone == "z2":
        return (0, 0) if trace == 4 else (10, 5)
    return 10, ALT[trace][seed - 1] if policy == "alt" else 5


def members() -> dict[str, str]:
    runs, cells = [], []
    for trace in range(1, 5):
        for seed in (1, 2):
            for policy in ("base", "alt"):
                key = [trace, seed, policy, 0, "v", "false"]
                parts = [cell_counts(trace, seed, policy, zone) for zone in ("z1", "z2")]
                runs.append([*key, sum(p[0] for p in parts), sum(p[1] for p in parts)])
                for zone, (offered, on_time) in zip(("z1", "z2"), parts, strict=True):
                    for half in (0, 1):  # Two time bins; counts split across them.
                        cells.append([*key, offered // 2 + half * (offered % 2),
                                      on_time // 2 + half * (on_time % 2), zone, half])  # fmt: skip
    means = [
        [scope, zone, f"{CONTEXTS[t - 1][1]}/{CONTEXTS[t - 1][2]}", t, CONTEXTS[t - 1][3],
         *COND, value]
        for (scope, zone), values in TRACE_MEANS.items()
        for t, value in values.items()
    ]  # fmt: skip
    effects = [
        [scope, zone, stratum, *COND, mean, n,
         "zero_denominator" if mean is None else "too_few_blocks", None, None, None, None]
        for (scope, zone, stratum), (mean, n) in EFFECTS.items()
    ]  # fmt: skip
    settings = {
        "contexts": [
            {"recorded_date": d, "day_type": t, "period": p, "block_id": b}
            for d, t, p, b in CONTEXTS
        ],
        "weights": STRATA,
        "policies": ["base", "alt"],
        "bin_s": 60,
    }
    protocol = {"format": "traffictwin.urban.protocol.v1", "design": {"settings": settings}}
    return {
        "protocol.json": json.dumps(protocol, indent=2),
        "runs.csv": table(RUN_HEAD, runs),
        "cells.csv": table([*RUN_HEAD, "zone_id", "bin_start_us"], cells),
        "trace_means.csv": table(TRACE_HEAD, means),
        "effects.csv": table(EFFECT_HEAD, effects),
        "limitations.txt": "Simulated exploratory.\n",
    }


def pack(files: dict[str, str], extra: tuple[tuple[str, str], ...] = ()) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive, warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Duplicate member names are deliberate here.
        for name, text in [*files.items(), *extra]:
            archive.writestr(name, text)
    return target.getvalue()


def edit(files: dict[str, str], name: str, old: str, new: str) -> dict[str, str]:
    assert files[name].count(old) == 1, old
    return {**files, name: files[name].replace(old, new)}


def test_recomputes_unequal_groups_sparse_zones_and_weights() -> None:
    assert tool.reanalyse(pack(members())) == {"effects": 9, "trace_means": 12, "unavailable": 2}


def test_block_votes_once_however_many_traces_it_holds() -> None:
    files = members()
    pooled = (0.15 + 0.0 + 0.05) / 3  # Wrong: one vote per trace.
    wrong = edit(files, "effects.csv", "overall,,weekday/am,alt,0,v,false,0.0625,",
                 f"overall,,weekday/am,alt,0,v,false,{pooled!r},")  # fmt: skip
    with pytest.raises(tool.MismatchError, match=r"mean differs for \('overall', '', 'weekday/am'"):
        tool.reanalyse(pack(wrong))


def test_tolerates_rounding_but_not_real_differences() -> None:
    files = members()
    near = edit(files, "effects.csv", ",0.11875,", ",0.11875000000001,")
    assert tool.reanalyse(pack(near))["effects"] == 9
    far = edit(files, "effects.csv", ",0.11875,", ",0.1188,")
    with pytest.raises(tool.MismatchError, match="1 disagreement"):
        tool.reanalyse(pack(far))


def test_mutated_counts_change_the_estimates() -> None:
    files = members()
    # Trace 3, seed 1, alt: one more on-time task in the run and in one z1 bin.
    runs = edit(files, "runs.csv", "3,1,alt,0,v,false,20,11", "3,1,alt,0,v,false,20,12")
    both = edit(runs, "cells.csv", "3,1,alt,0,v,false,5,3,z1,1", "3,1,alt,0,v,false,5,4,z1,1")
    with pytest.raises(tool.MismatchError) as caught:
        tool.reanalyse(pack(both))
    text = str(caught.value)
    assert "trace_means.csv: mean differs for ('overall', '', 'weekday/am', 3, 'B'" in text
    assert "trace_means.csv: mean differs for ('zone', 'z1', 'weekday/am', 3, 'B'" in text
    assert "effects.csv: mean differs for ('zone', 'z1', '', 'alt'" in text
    assert "on_time" not in text and "20,12" not in text  # No raw rows echoed.
    with pytest.raises(ValueError, match="cells do not add up"):
        tool.reanalyse(pack(runs))


def test_mutated_published_means_and_n_units() -> None:
    files = members()
    trace = edit(files, "trace_means.csv", "zone,z1,weekday/am,1,A,alt,0,v,false,0.3",
                 "zone,z1,weekday/am,1,A,alt,0,v,false,0.31")  # fmt: skip
    with pytest.raises(tool.MismatchError, match="trace_means.csv: mean differs"):
        tool.reanalyse(pack(trace))
    units = edit(files, "effects.csv", "overall,,weekday/pm,alt,0,v,false,0.1,1,",
                 "overall,,weekday/pm,alt,0,v,false,0.1,2,")  # fmt: skip
    with pytest.raises(tool.MismatchError, match="n_units 2 should be 1"):
        tool.reanalyse(pack(units))


def test_missing_outcomes_must_stay_missing() -> None:
    files = members()
    zero = edit(files, "effects.csv", "zone,z2,weekday/pm,alt,0,v,false,,1,zero_denominator",
                "zone,z2,weekday/pm,alt,0,v,false,0.0,1,zero_denominator")  # fmt: skip
    with pytest.raises(tool.MismatchError, match="mean differs for \\('zone', 'z2', 'weekday/pm'"):
        tool.reanalyse(pack(zero))
    imputed = edit(files, "trace_means.csv", "zone,z2,weekday/pm,4,A,alt,0,v,false,\n",
                   "zone,z2,weekday/pm,4,A,alt,0,v,false,0.0\n")  # fmt: skip
    with pytest.raises(tool.MismatchError):
        tool.reanalyse(pack(imputed))
    status = edit(
        files, "effects.csv", "false,0.0,2,too_few_blocks", "false,0.0,2,zero_denominator"
    )
    with pytest.raises(tool.MismatchError, match="status zero_denominator disagrees"):
        tool.reanalyse(pack(status))


def test_every_expected_row_must_be_published_once() -> None:
    files = members()
    line = "zone,z1,weekday/pm,alt,0,v,false,0.1,1,too_few_blocks,,,,\n"
    dropped = edit(files, "effects.csv", line, "")
    with pytest.raises(tool.MismatchError, match="expected row .* is missing"):
        tool.reanalyse(pack(dropped))
    extra = {**files, "effects.csv": files["effects.csv"] + line.replace("z1", "z9")}
    with pytest.raises(tool.MismatchError, match="unexpected row \\('zone', 'z9'"):
        tool.reanalyse(pack(extra))
    twice = {**files, "effects.csv": files["effects.csv"] + line}
    with pytest.raises(ValueError, match="repeats a row"):
        tool.reanalyse(pack(twice))
    moved = edit(files, "trace_means.csv", "overall,,weekday/am,3,B,", "overall,,weekday/am,3,A,")
    with pytest.raises(tool.MismatchError, match="unexpected row"):
        tool.reanalyse(pack(moved))


def test_fails_closed_on_unreadable_archives() -> None:
    files = members()
    for raw, message in [
        (pack(files, (("runs.csv", files["runs.csv"]),)), "repeated member"),
        (pack({k: v for k, v in files.items() if k != "cells.csv"}), "lacks"),
        (b"not a zip", "not a readable ZIP"),
    ]:
        with pytest.raises(ValueError, match=message):
            tool.reanalyse(raw)


Z2_TRACE_4 = "4,2,alt,0,v,false,0,0,z2,0\n4,2,alt,0,v,false,0,0,z2,1\n"


@pytest.mark.parametrize(
    ("name", "old", "new", "message"),
    [
        ("protocol.json", '"bin_s": 60', '"bin_s": 60, "bin_s": 1', "unique-key"),
        ("protocol.json", '"bin_s": 60', '"bin_s": NaN', "unique-key"),
        ("protocol.json", "0.25", "0.35", "sum to 1"),
        ("protocol.json", '"block_id": "B"', '"block_id": "B/1"', "block_id"),
        ("runs.csv", "on_time\n", "on_time,trace\n", "unique column"),
        ("runs.csv", "4,2,alt,0,v,false,10,8", "4,2,alt,0,v,false,10,11", "on_time must be"),
        ("runs.csv", "4,2,alt,0,v,false", "5,2,alt,0,v,false", "trace must be"),
        ("runs.csv", "4,2,alt,0,v,false", "4,2,alt,0,v,no", "outage"),
        ("cells.csv", Z2_TRACE_4, "", "rows for every zone"),
        ("effects.csv", ",0.11875,", ",nan,", "mean must be"),
    ],
)
def test_fails_closed_on_malformed_tables(name: str, old: str, new: str, message: str) -> None:
    with pytest.raises(ValueError, match=message) as caught:
        tool.reanalyse(pack(edit(members(), name, old, new)))
    assert not isinstance(caught.value, tool.MismatchError)


def test_incomplete_run_grid_is_refused() -> None:
    files = edit(members(), "runs.csv", "4,2,alt,0,v,false,10,8\n", "")
    files = edit(files, "cells.csv", "4,2,alt,0,v,false,5,4,z1,0\n4,2,alt,0,v,false,5,4,z1,1\n", "")
    with pytest.raises(ValueError, match="complete trace, seed, policy and condition grid"):
        tool.reanalyse(pack(edit(files, "cells.csv", Z2_TRACE_4, "")))


def test_command_line_reports_pass_and_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good, bad = tmp_path / "good.zip", tmp_path / "bad.zip"
    good.write_bytes(pack(members()))
    bad.write_bytes(pack(edit(members(), "effects.csv", ",0.11875,", ",0.2,")))
    assert tool.main([str(good)]) == 0
    assert capsys.readouterr().out.startswith("PASS: 9 effect rows and 12 trace means")
    assert tool.main([str(bad)]) == 1
    assert capsys.readouterr().err.startswith("MISMATCH: 1 disagreement")
    assert tool.main([]) == 2
    assert "traffictwin study verify" in capsys.readouterr().err


def test_independent_estimate_normalises_rounding_in_declared_weights() -> None:
    traces = [("weekday/am", "d1"), ("weekday/pm", "d1")]
    counts = {
        (trace, 1, policy, 0, "independent", False): (1, int(policy == "alt"))
        for trace in (1, 2)
        for policy in ("base", "alt")
    }
    weights = {"weekday/am": 0.3333333335, "weekday/pm": 0.666666667}
    _, effects = load().recompute(traces, weights, "base", counts, {"z1": counts})
    assert effects[("overall", "", "", "alt", 0, "independent", False)] == (1.0, 1)
