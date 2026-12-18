# TrafficTwin Current Release Architecture

Studio uses the current head of `main`. The [August release record](quality/final_release_status_20260815.md) documents the historical baseline. The December independence change separates the application from the research archive.

### Scheduling benchmarks

**Benchmarks** validates scenario overrides, policy sets and workload limits before calling `traffictwin.env.run_benchmark`. The CLI exposes the same engine under `traffictwin bench`. Every policy sees the same workload within each seed. The UI presents lifecycle counts, denominators, paired contrasts and a reproducible report. JSON replays use the recorded settings and compare the recomputed report. These simulations do not reproduce the archived experiments.

**What-If Studio** generates synthetic run pairs. **What-If Composer** uses an illustrative synthetic service curve and drafts unsigned scenarios. **Campaigns** and **RSU Monitor** read validated CSV. External adapter discovery supports completed SUMO outputs. The ordinary bundle importer separately accepts manifest-declared CSV, gzip CSV and Parquet.

### Local urban studies

[Local urban studies](urban_studies.md) use `traffictwin.urban.api` from the Studio
panel and the `mobility` and `study` CLI groups. The private importer splits
trajectories at gaps. The protocol binds their digests, the observation clock,
sites, task mix and partition before execution. The placement engine streams
each run to the aggregator. Paired inference uses blocks and declared strata.
The package writer accepts aggregate schemas only. Detector comparison operates
separately on mobility and measured counts. All placement results remain
simulated and exploratory.

[Site comparisons](siting_studies.md) add an optional v2 protocol over the
same single-plan studies. The window importer produces private v1 traces.
The siting service shares the matched workload across plans, checks support
before running and observes each run for aggregate site service. The
`siting` commands and the Studio view share the same engine and package
verification. The [standalone script](../examples/reanalyse_siting.py)
rebuilds point estimates from exported cells without importing TrafficTwin.
The v1 verifier remains separate.

### Preservation

The tag `archive/with-producer-material-2026-12-17` identifies the original research tree at `7203061c1b91f716371d0fbf181629e465b6331c`. Consult that revision for the historical notices and immutable archive verifier. The maintained [release receipt](quality/hold/e3_release_receipt.json) and [traceability record](quality/hold/e3_product_traceability.json) retain the execution hold. The product verifier checks these records and the distribution boundary.

## 1. Architectural position

TrafficTwin is a Python research-software platform with tested service/library layers, a thin Streamlit product interface, CLI surfaces, deterministic provenance/validation/reporting, Manchester evidence/context integrations, scenario/comparison tooling, and local scheduling benchmarks.

The platform is evidence-first and fail-closed. User-interface availability does not itself establish scientific, provider, human, or operational authority.

## 2. High-level data/control flow

```mermaid
flowchart TD
    A[Real / imported / synthetic / authored inputs] --> B[Typed source and scenario contracts]
    B --> C[Ingestion / adapters / validation]
    C --> D[Canonical domain and evidence models]
    D --> E[Metrics / experiments / comparisons / VEC services]
    E --> F[Evidence standing / compatibility / admission]
    F --> G[Diagnostics / studies / provenance / replay / capsules]
    G --> H[Thin Streamlit + CLI]
    G --> I[Deterministic reports / receipts / exports]
    J[Human/scientific/provider authority] -. gates .-> B
    J -. gates .-> F
    J -. gates .-> I
```

## 3. Core architectural boundaries

### 3.1 Evidence/source boundary

Adapters and source-specific integrations interpret source formats and semantics. Downstream services consume typed/canonical artifacts rather than guessing source meaning. Source standing, freshness, rights, compatibility, and unavailable states remain explicit.

### 3.2 Scientific calculation boundary

Metrics, lifecycle accounting, comparisons, diagnostics, and statistical artifacts are deterministic code outputs. UI/controller/LLM layers may orchestrate or render those outputs but must not invent measurements or scientific findings.

### 3.3 UI boundary

Streamlit pages remain presentation/orchestration surfaces over tested library/services. They must not silently recalculate scientific values or widen evidence standing.

### 3.4 Provenance/release boundary

Fingerprints, exact Git identities, receipts, admission state, review identity, and deterministic exports form the audit chain. Release composition cannot retroactively make absent evidence available.

## 4. Manchester context architecture

Manchester-related evidence remains source-separated:

- static geography/infrastructure;
- accepted historical Manchester observations where available;
- BODS bus-only live/recent context when configured;
- National Highways strategic-road context when configured;
- imported/accepted evidence;
- authored/synthetic scenario context;
- provider-dependent unavailable feeds.

There is no architecture-level claim of continuous general-road city-wide live telemetry.

## 5. Historical dynamic-resource contract

```mermaid
flowchart LR
    T[Offered task] --> M[Vehicle actor mode: Local / V2I / V2V]
    M --> I[Ingress resolution]
    I --> A{Admission: waiting-room capacity}
    A -->|rejected| R[Rejected + reason]
    A -->|admitted| P[Infrastructure execution-RSU placement]
    P --> F[Optional forwarding]
    F --> Q[Execution queue]
    Q --> S[Compute/service work]
    S --> C[compute_completed]
    C --> U[Return]
    U --> D[Deadline assessment]
```

Architectural invariants:

- actor mode choice is not exact RSU choice;
- ingress RSU and execution RSU are distinct concepts;
- admission is a waiting-room/queue gate;
- placement is infrastructure-side target selection;
- scaling is service/compute resource adjustment;
- queue capacity and compute capacity are not interchangeable;
- forwarding, compute completion, return, and deadline success remain separately accounted;
- simulated resource scaling is not a real Kubernetes deployment.

The preferred neutral implementation phrase for deterministic target management is **deterministic infrastructure-side RSU load management**.

## 6. Research/evidence availability architecture

The archived E3 design has no research results. The current immutable policy is:

```text
LANE_09 = BLOCKED_BY_RESEARCHER_EXECUTION_HOLD
E3_SCIENTIFIC_EXECUTION_NOT_AUTHORIZED
evidence_state = NOT_EXECUTED
result_availability = NO_E3_RESEARCH_RESULTS_AVAILABLE
research_workloads_launched = 0
```

Validators, UI, receipts, and exports must preserve that state. No fallback path may fabricate E3 evidence.

## 7. Integrated release identity

Key reviewed/frozen lineage:

```text
Expansion V1              85a6d98464ba5065f578632fd97456b91fa6ab0e
Dynamic approved content  4d35a80407268877323fc073e3027a37fc42f63d
Binding remediation       c96b407bc9cb3915e2e3908a20b9a122b5e61f11
Dynamic freeze             32f8b05be58ca8be00d48566003f8d12d45a3f79
Mypy/pin remediation       cebe0c05d959af99cac3a9f98f3dbc30ab948966
Final Dynamic freeze       d9e9944e4258578c4743a524c9de6ddce1bd7dde
August baseline            337f1624e5ffe188393554b1110a35ababcce8e1
```

Historical reviewed branches/receipts remain evidence; new work starts from current `main` unless explicitly stated otherwise.

## 8. Engineering-agent architecture

```mermaid
flowchart LR
    O[Human owner] --> C[Controller / integrator]
    C --> B[Builder / remediator]
    B --> G[Deterministic gates]
    G --> R[Fresh independent exact-SHA reviewer]
    R -->|APPROVE| C
    R -->|REQUEST CHANGES| B
    C --> X[Promotion / integration]
    X --> Z[Bounded final integration audit]
    Z --> M[main]
```

Roles:

- owner controls scope/science/release authority;
- controller coordinates dependency state and composition;
- builder changes source but cannot self-approve;
- reviewer is read-only and bound to the exact pushed SHA;
- Git/tests/static checks/validators/receipts provide deterministic trust evidence.

Process exit status is not review approval. Any source change creates a new review identity.

## 9. Final integration audit boundary

The final audit is intentionally bounded. It may block a concrete new/reintroduced final-composition defect in functionality, safety, truth/provenance, security, deterministic build/reproduction, or cross-feature integration. It must not become an open-ended restyling/refactoring exercise or reopen accepted lane-local design without a composition-specific defect.

## 10. Future orchestration runtime

The current trust architecture is independent of the shell/session runtime. A future durable graph/state-machine controller (for example a LangGraph-style runtime) may manage DAG state, retries, persistence, and parallel readiness. Such a migration must retain Git exact-SHA authority, independent review, deterministic gates, idempotent side effects, and human owner control. It is future engineering work, not part of the current released product claim.
