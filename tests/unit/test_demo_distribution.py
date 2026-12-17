"""Regression tests for examples that travel with the installed product."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

import pytest

from traffictwin.demo.workspace import initialise_workspace
from traffictwin.ingestion.bundle import validate_bundle
from traffictwin.metrics.statistics import percentile_linear
from traffictwin.release.deployment import _site_document, stage_synthetic_demo_site
from traffictwin.rendering.task_timeline import trace_card
from traffictwin.resources import EXAMPLES
from traffictwin.synthetic.queue_allocation import score_allocation
from traffictwin.synthetic.queue_capacity import PACES, sweep_capacity
from traffictwin.synthetic.queue_lab import CASES, QueueSettings, compare_plans, explain_change
from traffictwin.task_timeline import TaskTimeline
from traffictwin.ui.source_links import REPOSITORY_URL


def test_packaged_examples_preserve_original_sources() -> None:
    fixtures = Path(__file__).parents[1] / "fixtures"
    for source, packaged in [
        ("sumo/square_public", "sumo"),
        ("manifest_inference/value_patterns", "csv"),
        ("resource_strategy/synthetic_study_v1.json", "synthetic_study_v1.json"),
    ]:
        original = fixtures / source
        copy = EXAMPLES / packaged
        if original.is_file():
            assert original.read_bytes() == copy.read_bytes()
        else:
            assert {p.name: p.read_bytes() for p in original.iterdir() if p.is_file()} == {
                p.name: p.read_bytes() for p in copy.iterdir() if p.is_file()
            }


def test_offline_view_stays_local_and_cannot_close_the_data_tag() -> None:
    html = _site_document([{"name": "</script><script>alert(1)</script>"}])
    assert "<script>alert" not in html
    assert "src=" not in html and "fetch(" not in html and "innerHTML" not in html
    assert "__TRAFFICTWIN_" not in html
    assert html.count('href="https:') == 1
    assert f'<a href="{REPOSITORY_URL}" rel="noreferrer">' in html
    assert "traffictwin start --prepare-only" in html
    assert "cd .traffictwin-demo/bundles" in html
    assert "\\u003c/script\\u003e" in html


def test_shared_demo_links_identify_real_samples_in_the_download() -> None:
    root = Path(__file__).parents[2]
    owner, repo = urlsplit(REPOSITORY_URL).path.strip("/").split("/")
    public = f"https://{owner.lower()}.github.io/{repo}/"
    entry = "TrafficTwin-demo/index.html"
    with ZipFile(root / "examples/TrafficTwin-demo.zip") as archive:
        html = archive.read(entry).decode()
    assert f'const demoAddress = "{public}"' in html
    assert "location.href" not in html and "location.search" not in html
    payload = json.loads(html.split('id="payload">', 1)[1].split("</script>", 1)[0])
    variants = {run["scenario_id"]: run for run in payload["scenarios"][1:]}
    docs = (
        "README.md",
        "deploy/README.md",
        "examples/README.md",
        "docs/demo_quickstart.md",
        "docs/demo_script.md",
        "docs/deployment.md",
        "docs/full_product_guide.md",
        "docs/user_guide.md",
        "docs/queue_planner.md",
    )
    guides = {path: (root / path).read_text(encoding="utf-8") for path in docs}
    for path, guide in guides.items():
        assert f"`{entry}`" in guide, path
    views = {
        fragment
        for guide in guides.values()
        for fragment in re.findall(re.escape(public) + r"#([^)]+)", guide)
    }
    assert "replay/stressed_demand/load/150/veh-002" in views
    assert "compare/infrastructure_bottleneck/queue/210/veh-001" in views
    assert "compare/partial_evidence/queue" in views
    assert "task/stressed_demand/queue/task-stressed_demand-0027" in views
    assert "plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90" in views
    for view in views:
        section, scenario, key, *sample = view.split("/")
        assert section in {"compare", "replay", "task", "plan"}
        run = variants[scenario]
        signal = {"load": "RSU load", "speed": "Traffic speed", "queue": "Queue"}[key]
        if section in {"task", "plan"}:
            assert len(sample) == (1 if section == "task" else 5)
            (task,) = [t for t in run["tasks"] if t["id"] == sample[0]]
            if view == "task/stressed_demand/queue/task-stressed_demand-0027":
                assert task["time"] == 145.174 and task["vehicle"] == "veh-007"
                assert task["card"]["outcome"] == "Incomplete"
            if section == "plan":
                planner = run["planner"]
                (i,) = [j for j, o in enumerate(planner["offers"]) if o["task"] == task["id"]]
                assert all(re.fullmatch(r"0|[1-9][0-9]{0,2}", s) for s in sample[1:])
                plan, case, credits, target = map(int, sample[1:])
                assert 1 <= plan < len(planner["plans"]) and case in CASES
                assert 0 <= credits <= max(20, max(p["cost"] for p in planner["plans"]))
                assert 1 <= target <= 100
                if view == "plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90":
                    a, b = (planner["plans"][p]["cases"][case]["events"][i] for p in (0, plan))
                    assert task["card"]["outcome"] == "On time"
                    assert a["status"] == "Late" and b["status"] == "On time"
                    assert a["stages_us"] == [60_000, 487_478, 291_667, 10_000]
                    assert b["stages_us"] == [60_000, 66_298, 145_834, 10_000]
            continue
        if not run["frames"]:
            assert section == "compare" and not sample and not run["traces"][signal]
            continue
        timestamp, vehicle = sample
        (frame,) = [f for f in run["frames"] if f"{f['time']:g}" == timestamp]
        assert any(v["id"] == vehicle for v in frame["vehicles"])
        assert frame["time"] in dict(run["traces"][signal])
        if view == "replay/stressed_demand/load/150/veh-002":
            assert (frame["arrivals"], frame["completions"]) == (11, 3)
            assert frame["incidents"]


def test_static_demo_uses_exact_inputs_and_keeps_previous_site_on_failure(tmp_path: Path) -> None:
    workspace = tmp_path / "private project"
    initialise_workspace(workspace, starter=True)
    target = tmp_path / "demo"
    original = stage_synthetic_demo_site(workspace, target)
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    index = before["index.html"].decode()
    payload = json.loads(index.split('id="payload">', 1)[1].split("</script>", 1)[0])
    baseline, stress, *_, partial = payload["scenarios"]
    assert stress["deltas"]["task.completion.rate"] == pytest.approx(12 / 54 - 31 / 33)
    assert baseline["traces"]["RSU load"][0] == [0.0, 45.6]
    assert [frame["time"] for frame in stress["frames"]] == list(range(0, 301, 30))
    incident = stress["frames"][5]
    assert incident["arrivals"] == 11 and incident["completions"] == 3
    assert incident["incidents"] == ["synthetic_congestion_pulse (synthetic-corridor-a)"]
    assert not stress["frames"][3]["incidents"] and not stress["frames"][7]["incidents"]
    assert len(incident["vehicles"]) == 20
    assert incident["vehicles"][0] == {
        "id": "veh-001",
        "x": 132.5,
        "y": 3.5,
        "lane": "lane-2",
        "speed": 7.879,
    }
    assert baseline["frames"][5]["arrivals"] == baseline["frames"][5]["completions"] == 7
    assert not partial["frames"]
    for run in payload["scenarios"]:
        validated = validate_bundle(workspace / "bundles" / run["scenario_id"])
        history = TaskTimeline(validated)
        assert run["fingerprint"] == history.fingerprint
        assert len(run["tasks"]) == len(history.tasks)
        for i, embedded in enumerate(run["tasks"]):
            trace = history.trace(i)
            assert embedded == {
                "id": trace.task_id,
                "vehicle": trace.vehicle_id,
                "time": trace.arrival_s,
                "card": json.loads(json.dumps(asdict(trace_card(trace)))),
            }
        details = run["investigation"]
        assert details["targets"] == {
            task.task_id: unit
            for i, task in enumerate(history.tasks)
            if (unit := history.trace(i).rsu_id) is not None
        }
        timed = sorted(
            (task.latency_ms, task.task_id)
            for task in history.tasks
            if task.latency_ms is not None and task.latency_ms >= 0
        )
        assert [(row["ms"], row["task"]) for row in details["timed"]] == timed
        for p in (95, 99):
            rank = details["percentiles"][str(p)]
            assert rank["value"] == percentile_linear([ms for ms, _ in timed], p / 100)
            weight = rank["upper_percent"] / 100
            assert rank["value"] == pytest.approx(
                timed[rank["lower"]][0] * (1 - weight) + timed[rank["upper"]][0] * weight
            )
        queues: dict[str, list[tuple[float, float]]] = {}
        for sample in validated.canonical.infrastructure:
            if sample.queue_length is not None:
                queues.setdefault(sample.rsu_id, []).append(
                    (sample.timestamp_s, sample.queue_length)
                )
        assert [peak["rsu"] for peak in details["peaks"]] == sorted(queues)
        for peak in details["peaks"]:
            samples = queues[peak["rsu"]]
            assert peak["maximum"] == max(value for _, value in samples)
            assert peak["times"] == sorted(t for t, value in samples if value == peak["maximum"])
        planner = run["planner"]
        if run is partial:
            assert planner is None and not details["allocations"] and not details["peaks"]
            continue
        report = compare_plans(history, QueueSettings())
        allocations = details["allocations"]
        assert len({tuple(row["allocation"].items()) for row in allocations}) == 3 ** len(
            {job.target for job in report.workload}
        )
        for plan in allocations:
            score = score_allocation(report.workload, 0, report.settings, plan["allocation"])
            assert plan["cost"] == score.cost and plan["cases"] == list(score.successes)
            assert plan["minimum"] == min(score.successes)
        assert planner["settings"] == report.settings.model_dump()
        if len({o.arrival_s for o in report.workload}) < 2:
            assert planner["paces"] == []
        else:
            assert [p["pace"] for p in planner["paces"]] == list(PACES)
            sweep = sweep_capacity(report, 2)
            for sample, point in zip(planner["paces"], sweep.points, strict=True):
                assert sample["on_time"][0] == list(point.reference_on_time)
                assert sample["on_time"][2] == list(point.selected_on_time)
                if point.pace == report.settings.pace:
                    assert sample["on_time"] == [list(plan.successes) for plan in report.plans]
        assert planner["offers"] == [asdict(job) for job in report.workload]
        assert planner["excluded"] == len(history.tasks) - len(report.workload)
        for which, (row, result) in enumerate(zip(planner["plans"], report.plans, strict=True)):
            assert row["cost"] == result.cost and row["title"] == result.plan.title
            assert row["minimum"] == min(result.successes)
            assert len(row["cases"]) == len(CASES)
            for case, view in enumerate(row["cases"]):
                pair = report.match(which, case)
                assert view == {
                    "on_time": result.successes[case],
                    "gained": len(pair.gained),
                    "lost": len(pair.lost),
                    "rejected": pair.rejected,
                    "events": [
                        {
                            "path": e.path,
                            "status": e.status,
                            "stages_us": list(e.stages()),
                            "explanation": explain_change(pair.reference[j], e),
                        }
                        for j, e in enumerate(pair.alternative)
                    ],
                }
    assert partial["traces"]["RSU load"] == []
    assert "infra.queue_length.max" not in partial["deltas"]
    assert "private project" not in index
    for artifact in original.artifacts:
        assert hashlib.sha256(before[artifact.path]).hexdigest() == artifact.sha256
        assert str(tmp_path).encode() not in before[artifact.path]
        if artifact.path != "index.html":
            assert f'href="{artifact.path}"' in index

    metrics = workspace / "exports" / "baseline_metrics.json"
    saved = metrics.read_bytes()
    metrics.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Stale or modified"):
        stage_synthetic_demo_site(workspace, target, overwrite=True)
    metrics.write_bytes(saved)
    assert before == {p.name: p.read_bytes() for p in target.iterdir()}

    unrelated = target / "note.txt"
    unrelated.write_text("keep this", encoding="utf-8")
    with pytest.raises(PermissionError, match="unexpected file"):
        stage_synthetic_demo_site(workspace, target, overwrite=True)
    assert unrelated.read_text(encoding="utf-8") == "keep this"
    source = workspace / "bundles" / "stressed_demand" / "seed.yaml"
    source.write_text("private", encoding="utf-8")
    with pytest.raises(ValueError, match="built-in synthetic example"):
        stage_synthetic_demo_site(workspace, target, overwrite=True)
    assert before["index.html"] == (target / "index.html").read_bytes()
