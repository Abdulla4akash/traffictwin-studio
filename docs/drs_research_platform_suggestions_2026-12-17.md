# Suggestions: make TrafficTwin a platform for dynamic resource scheduling research

**Status: proposal for independent review, 17 December 2026. Nothing in this document is approved, scheduled or executed. It changes no code, no evidence state and no research hold.**

Written against `main` at `7add19fe`. Prepared by Claude (Fable 5.2) from a read-only investigation of this repository and of public sources. Reviewer: check section 2 first. The plan in section 6 is only as good as those findings. Section 8 was added after the owner chose a licence.

**Correction, same day.** The first version of this document said that the repository has no simulator of its own and that the external evaluator's source is not here. That was wrong. The first search covered `src/`, `gpu/` and `scripts/` but not `docs/`. A working research evaluator, and copies of the external environment and evaluator source, are tracked under `docs/`. Sections 1, 2, 4, 6, 7 and 11 are corrected below. The recommendation for D2 changed as a result.

**Update, later the same day: what has since been merged.** On the owner's instruction, two parts of this proposal were built, independently reviewed at an exact commit and merged into `main` (`8ce26e28`). The rest of this document is unchanged and still a proposal.

| Part of this proposal | State on `main` | Where |
| --- | --- | --- |
| Section 7, D1 and section 8: licence | Done. Apache-2.0 with `NOTICE` and `THIRD_PARTY_NOTICES.md` | PR #1, approved at `150ec33d` |
| Section 6, stages 1 to 3, smallest useful form: a first-party simulation core, three policy slots, eleven baselines, `traffictwin bench` with matched seeds, a Gymnasium environment, run bundles that Studio opens | Done as `traffictwin.env`. Checked against M/M/1, M/D/1, M/M/2 and M/M/1/K theory and task by task against the Studio queue model | PR #2, approved at `b092c740`; guide in `docs/open_core.md` on `main` |
| Stage 0 remainder: PyPI release, DOI | Not done. Owner credentials are needed | |
| Stage 4: calibrated city scenarios; stage 5 beyond queueing theory; stage 6 Studio pages for bench reports; stage 7 paper | Not done | |
| D2: a written licence from the producer for `vec_jax.py` and the evaluator | Not asked. The core is first-party and does not use that code | |
| Multi-agent (PettingZoo) vehicle environment, vehicle-to-vehicle offloading, radio contention, energy | Not done | |

The merged core is route A of D2. Its output is labelled `SIMULATED_EXPLORATORY`. No E3 research workload was launched and no hold state changed. Hosted CI was disabled manually on GitHub during this work, so the checks were run locally: the unit shard passed (6,195 tests); the integration and UI shards showed 17 failures that are also present on `main` before these changes; the acceptance shards were not run.

## 1. The answer in short

The owner's goal is that other researchers use TrafficTwin to do dynamic resource scheduling and management (DRS) research for intelligent transport. DRS here means deciding where a vehicle's computing task runs, and how roadside computing capacity is placed, shared and scaled, while the traffic moves.

1. **This is feasible, and it does not require competing with SUMO.** SUMO moves vehicles. It has no tasks, roadside units, queues or deadlines. TrafficTwin should take mobility from SUMO and own the layer above it.
2. **Today the installable TrafficTwin is the analysis half of that layer.** A working DRS evaluator does exist in the repository, with placement, scaling, state delay and backhaul options. It is stored as research evidence under `docs/`, it is built on the external producer's code, it is not part of the package, and no licence covers it (section 2).
3. **The field has no standard tool.** Several small simulators exist. None is widely adopted (section 3). The tools that did become standard in neighbouring fields share five traits: a small core, a standard interface, a permissive licence, shipped baselines and a paper to cite.
4. **Recommendation:** add a small open simulation core with a standard policy interface, baselines and a benchmark command. Keep Studio as the inspection and statistics layer that every run opens in. Section 6 gives the stages and a "done when" check for each.
5. **One decision gates the rest:** ask the external producer to license the environment and evaluator files so that the existing evaluator can become the core (recommended first step), or write a first-party core from scratch (section 7, D2).
6. **Licence decided.** On 17 December 2026 the owner chose Apache-2.0. It is not applied yet. Section 8 lists what it can cover and every file that must change.

## 2. What was checked in this repository

| Finding | Evidence |
| --- | --- |
| The installable package has no stepwise environment for vehicular edge computing. No module in `src/` offers `reset` and `step` over tasks and roadside units, and nothing depends on Gymnasium or PettingZoo. | Source search of `src/`, `gpu/` and `scripts/`. The only `step` methods are replay clocks and the bounded SUMO transport. `pyproject.toml` has no such dependency. |
| A working research evaluator is tracked under `docs/`. It replays a mobility trace with a trained actor and offers infrastructure modes (`--rsu-lb` with join-shortest-queue, power of two choices, deadline-aware, per-task and round-robin variants), scaling (`--k8s-scale` static and reactive), state delay and backhaul delay. | [evaluator_v3.py](evaluation/e3a_csf3_2026-09-11/experimental/evaluator_v3.py), [p2c.py](evaluation/e3a_csf3_2026-09-11/experimental/p2c.py), [its README](evaluation/e3a_csf3_2026-09-11/experimental/README.md). About 214 Python files sit under `docs/`. |
| That evaluator is built on the external producer's code. Copies of the producer's JAX environment and evaluator are tracked beside it. The environment models TR 37.885 path loss, Rician fading, Shannon capacity and a compute-time formula. | [vec_jax.py](evaluation/vec_followup_2026-09-07/frozen_evaluator/jaxmarl/env/vec_jax.py) (1,719 lines, ten tracked copies) and [eval_sumo_stage1_mc.py](evaluation/vec_followup_2026-09-07/frozen_evaluator/eval/eval_sumo_stage1_mc.py) |
| Running that evaluator needs a mobility trace and an actor checkpoint. Neither is in the repository. | `--trace` and `--actor` are required arguments of `evaluator_v3.py`. |
| The simulator behind the research results is the external `vec_env` evaluator. TrafficTwin runs it through a safe wrapper with closed inputs: two audited actors, a reviewed or preprocessed trace, a closed fleet preset, and two one-click presets. | [Evaluator runner](integration/vec_evaluator_runner.md), [one-click execution](integration/vec_one_click_execution.md) |
| The external code is used under a recorded permission with citation. That is not a software licence, and complete repositories and checkpoints are excluded from publication. An outside researcher can read the tracked copies but has no right to reuse them. | [Publication policy](integration/randy_publication_policy.md) |
| The built-in generator does not simulate. It draws decisions, latencies and incomplete tasks from seeded formulas. The documentation says so. | `_decision`, `_latency_ms` and `_forced_incomplete` in [generator.py](../src/traffictwin/synthetic/generator.py); [synthetic data model](synthetic_data_model.md) |
| The queue planner is a real but offline model. It replays a fixed list of requests whose target unit is an input. Each unit is one non-preemptive first-in-first-out server with a bounded waiting room and a fixed uplink rate. No policy acts during the run. | `_run` in [queue_lab.py](../src/traffictwin/synthetic/queue_lab.py) |
| The interval model added on 17 December reuses that private `_run` function from another module. It allows at most three roadside units and 2,000 requests, and excludes radio contention, forwarding and background work. | [sumo_interval.py](../src/traffictwin/synthetic/sumo_interval.py) |
| Live coupling to SUMO through TraCI exists. It accepts only the pinned synthetic-square scenario, returns aggregates only, and by design does not represent roadside computing capacity. | [Local SUMO transport design](platform/local_sumo_live_twin_transport_design.md) |
| SUMO results can be imported and trajectories can be replayed. Turning an arbitrary trajectory file into an evaluator trace needs a local clone of the external repository. | [SUMO output adapter](integration/sumo_output_adapter.md), [FCD preprocessing](integration/vec_fcd_preprocessing.md) |
| The placement and scaling strategies (`ingress_dla`, `per_task_dla`, `p2c_dla`; fixed, static, reactive, proactive) are specified in `src/` and executable only in the experimental evaluator under `docs/`. The proactive scaler was not found there. | [e3_strategy_semantics.py](../src/traffictwin/experiments/e3_strategy_semantics.py), [E3 product document](e3_dynamic_resource_v2_product.md), `--k8s-scale` choices in `evaluator_v3.py` |
| The project has no licence. | [README](../README.md) ("currently unspecified"); the GitHub API reports no licence |
| The package is not on PyPI. The names `traffictwin` and `traffictwin-studio` both returned "not found" on 17 December 2026. | PyPI JSON endpoint |
| The base install requires Streamlit, pydeck, ReportLab, PyArrow and pyproj. | `pyproject.toml` |
| The codebase is large for one maintainer: 721 Python files and about 280,000 lines in `src/`, 612 Markdown files in `docs/`, and about 80 page modules in the interface. | File counts at `7add19fe` |

The same reading confirmed strengths that the competing tools in section 3 do not have:

- a typed task lifecycle that keeps offered, admitted, rejected, forwarded, compute-completed, returned and deadline-success as separate counts;
- an open [run bundle format](run_bundle_spec.md) with units, checksums and provenance;
- a deterministic metric engine with [custom metric plugins](custom_metric_plugins.md);
- matched-seed statistics: [paired studies](statistical_studies.md), [ranking](n_way_ranking.md), [equivalence tests](equivalence_testing.md) and [power planning](power_analysis.md);
- replay and trace-back from a headline number to one task and its source rows;
- a rule that tasks are never treated as independent replicates.

## 3. What already exists elsewhere

Observed on 17 December 2026 from public repositories, their README files and paper abstracts. Star counts are a weak sign of use. They are given only to show scale.

| Tool | What it is | Public state |
| --- | --- | --- |
| [VE-Sim](https://github.com/agnmmd/ve-sim) | SimPy plus SUMO through TraCI, a Gymnasium environment for task scheduling and a DQN agent. Presented as a poster at IEEE VNC 2025. | 5 stars, no licence detected, about 20 source files |
| [VFC-Offloading-RL](https://github.com/Procedurally-Generated-Human/VFC-Offloading-RL) | Reinforcement-learning environment for offloading in vehicular fog computing. Its paper calls it the first open-source environment of its kind. | 27 stars, no licence detected |
| [AirFogSim](https://github.com/ZhiweiWei-NAMI/AirFogSim) | Python platform for vehicular fog computing with drones. | 12 stars, Apache-2.0 |
| [DriveNetSim](https://github.com/afzalbadshah/DriveNetSim) | Vehicular edge simulator for mobility-aware offloading and handover. | 3 stars, no licence detected |
| VEC-Sim (Wu et al., *Computer Networks*, 2025) | Platform for service caching and offloading policies. | Paper only. No public repository was found. |
| VecSim (NTU Singapore) | OMNeT++ based simulator for real-time vehicular edge applications. | Demonstration paper. Code availability was not found. |
| [Veins-Gym](https://github.com/tkn-tub/veins-gym) | Gym interface for the Veins network simulator. It targets communication, not computing. | 63 stars, GPL-2.0, last push June 2022 |
| [EdgeCloudSim](https://github.com/CagataySonmez/EdgeCloudSim), [iFogSim](https://github.com/Cloudslab/iFogSim), [EdgeSimPy](https://github.com/EdgeSimPy/EdgeSimPy) | General edge and fog simulators. Vehicle mobility from SUMO is not their focus. | 490, 200 and 111 stars |
| [Veins](https://github.com/sommer/veins), [Simu5G](https://github.com/Unipisa/Simu5G) | Packet-level network simulation coupled to SUMO. Accurate radio, slow to run, hard to train policies against. | 331 and 242 stars |

Tools that became the default in neighbouring fields:

| Tool | Field | Public state |
| --- | --- | --- |
| [sumo-rl](https://github.com/LucasAlegre/sumo-rl) | Traffic signal control on SUMO, with Gymnasium and PettingZoo interfaces | 1,107 stars, MIT |
| [Flow](https://github.com/flow-project/flow) and [CityFlow](https://github.com/cityflow-project/CityFlow) | Reinforcement learning for traffic control | 1,191 stars (MIT) and 1,037 stars (Apache-2.0) |
| [JaxMARL](https://github.com/FLAIROx/JaxMARL) | Multi-agent environments and baselines on GPU. NeurIPS 2024 Datasets and Benchmarks. | 889 stars, Apache-2.0 |

What this shows:

- No tool that is specific to vehicular edge computing has passed about 30 stars. The place is open, and the bar is reachable.
- The general edge simulators lack real vehicle mobility and a learning interface. The network simulators have both but cost too much time per run.
- The winners did one thing in a small package, exposed a standard interface, used a permissive licence, shipped baselines, and published a paper.
- None of the vehicular tools offers what TrafficTwin already has: lifecycle accounting, matched-seed statistics and trace-back. That is the difference to build on.

## 4. What stops an outside researcher today, ranked

1. **They cannot legally reuse it.** There is no licence.
2. **They cannot simulate with it.** The working evaluator is research evidence under `docs/`. It is not installable, it has no licence, and it needs a trace and an actor that the repository does not contain. The packaged models are a formula generator and an offline queue replay.
3. **They cannot plug in their algorithm.** There is no policy interface. Policies are named synthetic profiles or pinned actors.
4. **They have nothing to compare against.** No baseline runs as first-party code with published, regenerable numbers.
5. **They cannot bring their own city.** Arbitrary networks need the external repository.
6. **They have no reason to trust the model.** Nothing is validated against theory or a published result, and the documentation states that.
7. **They cannot find the tool inside the project.** A newcomer meets 612 documents, internal review vocabulary and gates that refuse by default. Those gates protect the dissertation evidence. They also tell a visitor that nothing is allowed.
8. **They cannot cite it.** There is no paper and no archived release with a DOI.

Items 1 to 4 decide adoption. Items 5 to 8 decide whether adoption lasts.

## 5. Recommended shape

```mermaid
flowchart LR
    S["SUMO run or recorded trajectory file"] --> M["Mobility trace"]
    M --> E["traffictwin.env: tasks, links, queues, capacity"]
    P1["Vehicle policy: local, V2I or V2V"] --> E
    P2["Infrastructure controller: placement, forwarding, scaling"] --> E
    E --> B["Run bundle"]
    B --> X["Metrics, matched-seed statistics, provenance"]
    X --> U["Studio: compare, replay, trace back"]
```

Design choices behind the diagram:

- **Mobility is an input.** In DRS research the computing decisions do not change how vehicles drive. A recorded trajectory is therefore a valid and fast input. Live coupling to a running SUMO matters only when a decision changes driving, such as rerouting. It is not on the critical path.
- **Two policy slots.** The repository already separates the vehicle's mode choice from the infrastructure's unit selection. Keep that separation as two interfaces. The infrastructure controller is the DRS slot and the less crowded research area: most tools in section 3 study the vehicle's offloading choice only.
- **One output.** Every run writes a normal run bundle. Studio, the metric engine and the statistics then work with no extra code. This is the feature the other tools cannot copy quickly.
- **Two lanes for evidence.** An open exploratory lane accepts any scenario and any policy and labels its output as simulated and exploratory. The existing admission gates stay for anything called admitted evidence. Rigor becomes something a user opts into, not a wall at the door.
- **A small core.** `traffictwin.env` must import nothing from the interface, the integrations or the reporting packages. A test should enforce that. A researcher should be able to read the core in an afternoon.

The test of success is the **15-minute test**: a researcher who has never seen the project installs it, runs a baseline on a bundled scenario, replaces the controller with their own function, obtains a matched-seed comparison with an interval, and opens the result in Studio, all within 15 minutes and without help.

An illustrative sketch of that session. The names are not a design.

```python
import traffictwin.env as tt

def my_controller(observation):          # per-unit queue, backlog, active capacity
    return tt.place_on_least_busy(observation)

result = tt.bench(
    scenario="grid-small",
    controllers={"least_busy": tt.baselines.least_busy, "mine": my_controller},
    seeds=range(10),                     # matched seeds, never tasks as replicates
)
result.save("my-first-benchmark")        # run bundles plus a result card
```

## 6. Plan in stages

Stages are in dependency order. No time estimates are given because none were measured.

### Stage 0. Make it legal and installable

- Apply Apache-2.0 as the owner decided (D1), following the work order in section 8.
- Publish to PyPI.
- Split the install so that the core and environment do not require Streamlit. Offer the interface as `traffictwin[studio]`.
- Archive a release with a DOI and put it in `CITATION.cff`.

Done when: `pip install traffictwin` works on a clean Python 3.11 and 3.12; `import traffictwin.env` succeeds with no interface package installed; the licence is in the repository, the package metadata and the README.

### Stage 1. A simulation core in the package

If the producer licenses the environment and evaluator files (D2), build this stage by moving the existing evaluator and placement code from `docs/` into the package and generalising it. If not, write it again from the documented model without copying. The requirements below are the same on both routes.

- An actor can be a plain function, so that a run does not need a trained checkpoint.

- Inputs: mobility trace, roadside unit layout, workload specification, capacity specification, seeds.
- A `reset` and `step` loop over the existing lifecycle states. No closed presets and no fixed limit on units or requests.
- Separate random streams for task arrivals, task sizes, links and policy noise, so that two policies face the same demand under the same seed.
- Integer event times, as the queue planner already uses.
- Start from the queue planner's semantics and make that model public instead of calling a private function across modules.

Done when:
- conservation holds in property tests over random scenarios (offered equals admitted plus rejected, and so on down the lifecycle);
- the same seed and version give a byte-identical run bundle;
- with a single server per unit, targets fixed in the input and no controller, the core reproduces the current queue planner results exactly on the demo workloads;
- one simulated hour with 10 roadside units completes, and the measured time is recorded as the first performance baseline.

### Stage 2. A standard policy interface

- Infrastructure controller as a Gymnasium environment. This is the simplest entry point for DRS work.
- Vehicles as a PettingZoo parallel environment.
- A plain Python callable for rule-based policies.
- Observation age as a parameter, so that stale state is a first-class experimental factor. The E3 design already defines it.
- Gymnasium and PettingZoo as optional extras.

Done when: the environments pass `gymnasium.utils.env_checker.check_env` and `pettingzoo.test.parallel_api_test`; an unmodified third-party library trains on the controller environment in a short example; a rule-based controller fits in about ten lines.

### Stage 3. Baselines and a benchmark command

- Infrastructure baselines: strongest-link ingress, per-task least busy, power of two choices; fixed, static over-provisioned, reactive and proactive scaling.
- Vehicle baselines: always local, always V2I, random, greedy by estimated deadline.
- Learned baselines as examples outside the core install.
- `traffictwin bench`: matched seeds, paired interval, ranking, optional equivalence test and power planning, using the statistics that already exist. It refuses to treat tasks as replicates. It writes a result card with seeds, versions and hashes.

Done when: a two-policy benchmark over at least five seeds on a bundled scenario regenerates byte-identically in CI; the baseline table in the documentation is generated by that command and not typed by hand.

Benchmark runs are new research workloads. They need the owner's explicit authorisation (D3). The existing E3 hold is not touched by this proposal.

### Stage 4. Scenarios people can use

- Build a scenario from the user's own SUMO network and routes, or from a recorded trajectory file, with no external clone.
- A helper to place roadside units.
- A small bundled synthetic grid.
- Public city scenarios fetched on demand with a scenario card that records source, licence and hash. [LuST](https://github.com/lcodeca/LuSTScenario) is MIT. [MoST](https://github.com/lcodeca/MoSTScenario) and [InTAS](https://github.com/silaslobo/InTAS) are GPL-3.0 and must not be bundled in the package. [DLR sumo-scenarios](https://github.com/DLR-TS/sumo-scenarios) is EPL-2.0.

Done when: a user who has only SUMO installed goes from their own network to a benchmark result without editing TrafficTwin code.

### Stage 5. Validation

- **Against theory.** With Poisson arrivals, the core reproduces the mean waiting time of M/M/1, M/D/1 and M/M/c queues within a stated tolerance.
- **Against the model's own documentation.** Every equation for link rate, service time and energy appears in one model document with its source. Start with a simple distance-based link model and label it as such. Make the link model replaceable.
- **Against another implementation (optional, owner-gated).** Compare with the external evaluator on a pinned trace and publish only what the publication policy allows.
- **Against the literature.** Reproduce the main curve of one published offloading paper that uses an openly specified model, and record every difference.

Done when: CI generates a validation report, and the [limitations document](limitations_and_future_work.md) is updated to say what is and is not validated.

### Stage 6. Studio as the inspection layer

- Any environment run opens in Studio with no conversion step.
- The task timeline shows the controller's decision and the state it observed at that moment, including its age.
- Output from the exploratory lane carries a visible label.

Done when: after a benchmark, `traffictwin start` lists the runs, and a missed deadline can be followed back to the decision record that caused it.

### Stage 7. Paper, documentation and first users

- A documentation site of about ten pages: install, first benchmark, write a controller, bring a scenario, model, validation, statistics, Studio, reference, contributing.
- A tutorial notebook.
- A software paper. The Journal of Open Source Software requires an OSI licence and an AI-usage disclosure section. Vehicular venues are also suitable: IEEE VNC published both VE-Sim and Veins-Gym, and SUMO has a user conference.
- Move dissertation, correspondence, handoff and review material out of the default documentation tree into an archive (D4).

Done when: one person from outside the project passes the 15-minute test unaided, and the first outside issue or pull request has been answered.

### Later

- A vectorised backend (for example JAX) that is tested step by step against the reference core. The reference core stays the definition of correct behaviour.
- Live co-simulation with arbitrary SUMO scenarios, for research where decisions change driving.
- One adapter that turns another simulator's output into a run bundle, so that Studio is useful to people who keep their own simulator. VE-Sim is a candidate. Its output format was not checked.

**Smallest release an outsider can use:** stages 0 to 3, the synthetic grid from stage 4, and the theory checks from stage 5.

## 7. Decisions for the owner

| | Decision | Recommendation and reason |
| --- | --- | --- |
| D1 | Licence | **Decided by the owner on 17 December 2026: Apache-2.0.** It is permissive, includes a patent grant, and matches JaxMARL and CityFlow. The inventory is in section 8. Still open: the owner confirms that no university or third-party terms restrict the choice, and decides the exclusions in section 8.2. This is not legal advice. |
| D2 | Where the core comes from | Ask the producer first (route B). A working evaluator with placement, scaling and state delay already exists on top of his environment, so one written licence grant for those files turns stage 1 from new work into packaging. Offer co-authorship of the software paper. If he declines, or the university holds the rights, write a first-party core (route A) from the documented model. Keep the interface independent of the backend on either route. |
| D3 | Benchmark runs | Authorise them explicitly as new, separately labelled research workloads on open scenarios, or defer stage 3's published numbers. |
| D4 | Public face | Decide which internal documents leave the default tree. |
| D5 | Package layout | Confirm the PyPI name and the core/studio split. The split changes what a plain install provides. |

## 8. Applying Apache-2.0: scope and work order

The owner chose Apache-2.0 on 17 December 2026. This section is the result of a read-only inventory at `7add19fe`. Nothing has been changed. The licence is not in force until a reviewed commit adds it.

### 8.0 The owner's intent

Stated on 17 December 2026: people may use the software free of charge for now, and should cite the author.

- Apache-2.0 gives the free use.
- No open-source licence can make academic citation a legal condition. Citation is requested through `CITATION.cff`, a sentence in the README and the About page, and a `NOTICE` file. Apache-2.0 requires every redistribution to keep the `NOTICE` text, so the request travels with each copy.
- "For now" has a limit. A version released under Apache-2.0 stays under it permanently. The owner can choose different terms for later versions, as long as outside contributions are accepted only under terms that allow it.

A complete licence change was prepared and tested on a local branch (`licence/apache-2.0-20261217`). It is not published. It waits for the owner's confirmation of the point above.

### 8.1 What the licence can cover

The owner's own work: the source in `src/`, `scripts/`, `gpu/` and `tests/`, the hand-written synthetic scenarios and fixtures, the web assets in `src/traffictwin/release/`, and the product documentation. No third-party copyright notice was found in the packaged JavaScript, CSS or HTML.

### 8.2 What it cannot cover without a separate decision

These files are tracked in the repository. A notice file must list them as exceptions, or they must move out.

| Material | Where | Terms that apply |
| --- | --- | --- |
| SUMO-generated results from the official `tools/game/square` scenario | `src/traffictwin/resources/examples/sumo/tripinfo.xml` and `summary.xml`; `tests/fixtures/sumo/square_public/` | EPL-2.0 with the GPL-2.0-or-later secondary option. The files keep their generated notices. See the [fixture note](../src/traffictwin/resources/examples/sumo/README.md). |
| Office for National Statistics boundaries | `src/traffictwin/integration/manchester/boundary_data/*.geojson` | Open Government Licence v3.0. The two attribution lines in `boundary_reference.py` must stay. |
| Department for Transport, TfGM and National Highways samples | `tests/fixtures/manchester/dft`, `tfgm`, `webtris` | Recorded as Open Government Licence v3.0 in the source modules. |
| Source code copied or adapted from the external repository, and evidence derived from the external evaluator | `docs/evaluation/`, `docs/research/`, `docs/dissertation/` (including `vec_jax.py`, `eval_sumo_stage1_mc.py` and the research evaluators built on them), `src/traffictwin/resources/research/`, `src/traffictwin/resources/studio_records.zip`, `docs/integration/evidence/`, `docs/reference/generated/vec_end_to_end_research_artifact.zip` | Kept under the producer's permission with citation. The [publication policy](integration/randy_publication_policy.md) states that this permission is not a licence. The owner cannot relicense it alone. The first two locations ship inside the wheel. |
| Dissertation, presentations and correspondence | `docs/dissertation/`, `docs/dissertation_appendices/`, `docs/presentations/`, `docs/correspondence/` and related top-level files | Academic and personal work. Recommended: exclude from the grant (all rights reserved) and move out of the default tree under D4. An exclusion can be widened later. A grant cannot be taken back. |

The hand-written synthetic square scenario, the synthetic FCD fixture and the synthetic bus message are the project's own work and need no exception.

Dependencies are not redistributed in the wheel. Their declared licences are permissive, except `sumolib` (EPL-2.0), which is an optional extra. This was read from memory of each project's licence, not audited. Add an automated dependency licence report to CI.

### 8.3 Files to add

- `LICENSE`: the Apache-2.0 text, verbatim from apache.org.
- `NOTICE`: project name, the copyright line in the form the owner confirms, and the required attributions.
- A third-party notices file with the table in 8.2. Include it in the wheel.

### 8.4 Files that state the licence today

Every one of these says that the licence is unspecified. They must change in the same commit so that the product tells one truth.

| File | Note |
| --- | --- |
| `pyproject.toml` | Add `license = "Apache-2.0"` and `license-files`. The SPDX form needs a newer setuptools than the current floor of 68. Check the setuptools changelog and raise the floor. |
| `CITATION.cff` | Add `license: Apache-2.0`. |
| `README.md`, `deploy/README.md` | One sentence each. Both are link-tested guides. |
| `src/traffictwin/release/metadata.py` | `licence_status` default. It feeds the offline site manifest, so `examples/TrafficTwin-demo.zip` must be rebuilt and checked. The public demo on `gh-pages` then differs from `main` until it is republished. |
| `src/traffictwin/ui/pages/about.py` | About page text. The page also shows `licence_status` from the release metadata, and `tests/ui/test_product_polish.py` asserts the old value. |
| `src/traffictwin/integration/tos/supervisor.py` | `licence_status` default and one sentence in the generated pack. |
| `src/traffictwin/integration/sumo_execution/service.py` | Two statements that generated results are not redistributable. They also appear in `docs/reference/generated/sumo_execution_contract.json`. Check whether any pinned fingerprint includes this text before editing. Decide the new wording: the software becomes Apache-2.0, while SUMO output keeps SUMO's own notice. |
| `src/traffictwin/research_object.py`, `docs/research_objects.md` | The default statement for exported research objects. Check the deterministic export tests. |
| `scripts/audit_vec_source_snapshot.py`, `docs/reference/generated/vec_source_snapshot_audit.json` | This sentence describes the external repository, not this one. Leave it. |
| `docs/reference/generated/pydantic_schemas.json` | Regenerate with `scripts/generate_reference_docs.py`. |
| `docs/release_guide.md`, `docs/full_product_guide.md` (two places), `docs/deployment.md`, `docs/assumption-register.md` | Current guides and the living assumption register. |
| `CHANGELOG.md` | Add a new entry. Leave the old entry at line 634 and all files under `docs/history/`, `docs/quality/` and `docs/reviews/` unchanged. They are historical records. |

### 8.5 Done when

- A search for "not yet specified" and "unspecified" near "licence" finds only historical records and the two external-repository sentences.
- The built wheel contains `LICENSE`, `NOTICE` and the third-party notices, and its metadata reports Apache-2.0.
- `scripts/build_example_archive.py --check` passes after the rebuild.
- A new test fails if the About page, the package metadata and `CITATION.cff` disagree about the licence.
- The complete gates pass on the exact commit, and an independent reviewer approves that commit.

## 9. What not to build

- A vehicle movement model. SUMO does this.
- Packet-level radio. Veins and Simu5G do this. Offer simple, cited link models and accept measured link traces as input.
- More Studio pages before the core exists. The features added on 17 December improve inspection, and the interval model is a useful seed for stage 1. They do not remove any of the eight blockers in section 4.
- More wrappers around the external evaluator.
- Cloud or cluster orchestration.

## 10. Risks

- **Scope.** One maintainer already carries about 280,000 lines. The core must stay small and independent, or it will not be maintained.
- **Credibility.** A new simulator with no validation is one more custom simulator. Stage 5 is what separates this from the tools in section 3. Do not skip it to ship sooner.
- **Two cultures in one repository.** Fail-closed admission and open exploration pull in different directions. The two-lane design only works if the labels are enforced in code.
- **Determinism across backends.** A second backend can drift from the first. Keep one reference and test the other against it.
- **Perception.** Much of this code was written with AI assistance. Venues such as JOSS now ask for disclosure and evidence of human review. Plan for that review.

## 11. Not verified

- No test was run and the application was not started. Findings come from reading source and documentation, and from the CI status of `7add19fe`.
- The tracked copies of the external environment and evaluator were found late and only skimmed: headers, argument lists and file sizes. Their behaviour was not checked. Which files under `docs/` are the project's own work and which derive from the producer's code was not established file by file.
- Competing tools were assessed from README files, abstracts and repository metadata. They were not installed. "No repository found" for VEC-Sim and VecSim does not prove that none exists.
- No performance was measured.
- Licence and intellectual-property questions were not checked with anyone qualified. University terms for dissertation work were not read.
- The licence inventory in section 8 came from text searches and file listings. A file that states the licence in unusual words could have been missed.
- The JOSS requirements were read from a summary of its policy page. Read the current page before a submission.

## 12. Sources

- Memedi et al., [VE-Sim poster, IEEE VNC 2025](https://www.tkn.tu-berlin.de/bib/memedi2025simulator/)
- Wu et al., [VEC-Sim](https://arxiv.org/abs/2410.06934), *Computer Networks* 257, 2025
- [Deep Reinforcement Learning for Delay-Optimized Task Offloading in Vehicular Fog Computing](https://arxiv.org/abs/2410.03472)
- Schettler et al., [Veins-Gym](https://www.tkn.tu-berlin.de/software/veins-gym/), IEEE VNC 2020
- Rutherford et al., [JaxMARL](https://arxiv.org/abs/2311.10090), NeurIPS 2024 Datasets and Benchmarks
- [A Survey on Open-Source Edge Computing Simulators and Emulators](https://arxiv.org/abs/2505.09995)
- [JOSS policies](https://joss.readthedocs.io/en/latest/policies.html)
- Repository metadata from the GitHub API and the PyPI JSON endpoint, 17 December 2026
