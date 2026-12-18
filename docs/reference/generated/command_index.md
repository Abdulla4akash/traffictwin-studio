# TrafficTwin command index

[Installation](../../demo_quickstart.md) · [Worked commands](../../cli_reference.md) · [Complete help in JSON](cli_help.json)

Use `traffictwin start` to open the app. For options and required arguments, append `-h` to any entry. For example, try `traffictwin report compare -h`.

[archive](#archive) · [baseline](#baseline) · [bench](#bench) · [bundle](#bundle) · [capsule](#capsule) · [city](#city) · [demo](#demo) · [diagnose](#diagnose) · [evidence](#evidence) · [evidence-admission](#evidence-admission) · [experiment](#experiment) · [integration](#integration) · [manifest](#manifest) · [metric-contract](#metric-contract) · [metrics](#metrics) · [mobility](#mobility) · [participant-evaluation](#participant-evaluation) · [provenance](#provenance) · [registry](#registry) · [release](#release) · [replay](#replay) · [report](#report) · [siting](#siting) · [study](#study) · [synthetic](#synthetic) · [workspace](#workspace)

## Top-level commands

| Command | Purpose |
| --- | --- |
| `traffictwin start` | Explore synthetic examples or replay completed benchmark runs. |
| `traffictwin validate-seed` | Validate a scenario seed YAML file. |
| `traffictwin normalise-seed` | Validate and export a deterministic YAML representation. |
| `traffictwin capabilities` | Show the default export/import-only capability manifest. |
| `traffictwin doctor` | Diagnose runtime and selected local targets without changing them. |
| `traffictwin compare` | Compare two bundles or two registered metric collections. |
| [`traffictwin registry`](#registry) | Metadata registry commands. |
| [`traffictwin bundle`](#bundle) | Run-bundle commands. |
| [`traffictwin metrics`](#metrics) | Deterministic metric commands. |
| [`traffictwin evidence`](#evidence) | Evidence-pack commands. |
| [`traffictwin experiment`](#experiment) | Experiment planning, protocol, and aggregation commands. |
| [`traffictwin diagnose`](#diagnose) | Deterministic diagnostic commands. |
| [`traffictwin provenance`](#provenance) | Read-only provenance trace commands. |
| [`traffictwin synthetic`](#synthetic) | Standalone synthetic fixture commands. |
| [`traffictwin demo`](#demo) | Standalone demo workspace commands. |
| [`traffictwin report`](#report) | Deterministic research-report export. |
| [`traffictwin archive`](#archive) | Permission-aware deterministic RO-Crate archival export. |
| [`traffictwin capsule`](#capsule) | Deterministic analysis-level study capsule builder and verifier. |
| [`traffictwin release`](#release) | Release and deployment-readiness commands. |
| [`traffictwin integration`](#integration) | Evidence-gated external data tools. |
| [`traffictwin participant-evaluation`](#participant-evaluation) | Analyse explicitly labelled synthetic mock participant results. |
| [`traffictwin manifest`](#manifest) | Deterministic, confirmation-gated CSV manifest inference. |
| [`traffictwin city`](#city) | Inspect or fetch public SUMO example inputs. |
| [`traffictwin siting`](#siting) | Compare two to four roadside unit site plans on private window traces (simulated, exploratory). |
| [`traffictwin mobility`](#mobility) | Import local mobility traces privately and check them against detector counts. |
| [`traffictwin study`](#study) | Freeze, run, export and verify urban trace studies (simulated, exploratory). |
| [`traffictwin bench`](#bench) | Compare scheduling policies on the open simulation core (simulated, exploratory). |
| [`traffictwin baseline`](#baseline) | Manage baseline candidates, approvals, and promotion workflow. |
| [`traffictwin evidence-admission`](#evidence-admission) | Evidence admission inbox — human review queue for preregistration attachment |
| [`traffictwin metric-contract`](#metric-contract) | Validate, merge, and fingerprint closed metric contracts |
| [`traffictwin replay`](#replay) | Verify and replay allowlisted deterministic analyses with fingerprint receipts. |
| [`traffictwin workspace`](#workspace) | Local real-workspace activation wizard |

## archive

| Command | Purpose |
| --- | --- |
| `traffictwin archive contract` | Show the versioned OPS-04 archival method and safety contract. |
| `traffictwin archive create` | Create a verified, deterministic attached RO-Crate ZIP from one accepted bundle. |
| `traffictwin archive verify` | Verify an OPS-04 archive offline without extraction or mutation. |

## baseline

| Command | Purpose |
| --- | --- |
| `traffictwin baseline validate` | Validate a registry JSON file. |
| `traffictwin baseline init` | Initialize a new empty registry file. |
| `traffictwin baseline register` | Register a candidate baseline. |
| `traffictwin baseline approve` | Approve a candidate for promotion. |
| `traffictwin baseline promote` | Promote an approved candidate to active baseline. |
| `traffictwin baseline supersede` | Supersede active baseline in a scope. |
| `traffictwin baseline restore` | Restore a previously superseded candidate as a new promotion. |
| `traffictwin baseline show` | Show registry summary. |
| `traffictwin baseline export` | Export registry as JSON or CSV. |

## bench

| Command | Purpose |
| --- | --- |
| `traffictwin bench prepare-sumo` | Run local SUMO and print suggested bench run arguments. |
| `traffictwin bench scenarios` | List the built-in scenarios. |
| `traffictwin bench policies` | List the baseline policies for each of the three slots. |
| `traffictwin bench run` | Run policy sets on matched seeds and write a paired comparison. |
| `traffictwin bench sweep` | Freeze and run a study in one step: placement rules across state ages and traces. |
| `traffictwin bench plan` | Freeze a study protocol before running it (simulated, exploratory). |
| `traffictwin bench plan freeze` | Check plan settings and inputs, then write a frozen protocol for bench run --protocol. |

## bundle

| Command | Purpose |
| --- | --- |
| `traffictwin bundle validate` | Validate a directory or ZIP run bundle. |
| `traffictwin bundle inspect` | Inspect a bundle without registry mutation. |
| `traffictwin bundle cache-contract` | Show the content-addressed, fail-closed OPS-02 cache boundary. |
| `traffictwin bundle cache-status` | Re-fingerprint raw evidence and inspect its expected cache entry without writes. |
| `traffictwin bundle cache-validate` | Validate cold or reuse a fully verified canonical Parquet cache entry. |
| `traffictwin bundle import` | Validate and register an accepted bundle. |
| `traffictwin bundle batch-validate` | Validate a deterministic bundle path/glob set without registry mutation. |
| `traffictwin bundle batch-import` | Validate and independently import a deterministic bundle path/glob set. |
| `traffictwin bundle stream-validate` | Validate through bounded canonical chunks without retaining all records. |
| `traffictwin bundle stream-import` | Stream-validate and register metadata through ordinary import semantics. |
| `traffictwin bundle report` | Write a machine-readable validation report. |

## capsule

| Command | Purpose |
| --- | --- |
| `traffictwin capsule contract` | Show the versioned Study Capsule contract. |
| `traffictwin capsule create` | Build a verified deterministic Study Capsule ZIP from a request JSON file. |
| `traffictwin capsule verify` | Verify a Study Capsule ZIP offline without extraction or mutation. |

## city

| Command | Purpose |
| --- | --- |
| `traffictwin city list` | Show pinned selections and repository licences offline. |
| `traffictwin city fetch` | Download verified files and a scenario card without running SUMO. |

## demo

| Command | Purpose |
| --- | --- |
| `traffictwin demo initialise` | Create a reproducible standalone demo workspace. |
| `traffictwin demo reset` | Reset a marked standalone demo workspace. |
| `traffictwin demo status` | Inspect a standalone demo workspace. |
| `traffictwin demo launch` | Initialise if needed and launch the Streamlit demo UI. |

## diagnose

| Command | Purpose |
| --- | --- |
| `traffictwin diagnose bundle` | Evaluate deterministic diagnostics for a bundle. |
| `traffictwin diagnose evidence` | Evaluate deterministic diagnostics for a saved EvidencePack JSON file. |
| `traffictwin diagnose rule-contract` | Show the closed trusted-local declarative-rule grammar boundary. |
| `traffictwin diagnose cross-rule-contract` | Show the closed deterministic DIA-07 relationship policy. |
| `traffictwin diagnose cross-rule` | Evaluate rules and emit the additive typed DIA-07 relationship report. |
| `traffictwin diagnose rule-validate` | Validate and fingerprint one trusted local declarative YAML rule. |
| `traffictwin diagnose rule-evaluate` | Compile one trusted local YAML rule and evaluate an EvidencePack or bundle. |
| `traffictwin diagnose fairness` | Evaluate only R7 over one explicit operational outcome-disparity dimension. |
| `traffictwin diagnose energy` | Evaluate only R8 over exact completed-task energy evidence. |
| `traffictwin diagnose nearest-flip` | Find one exact verified R5/R7/R8 single-boundary configuration flip. |
| `traffictwin diagnose temporal` | Build temporal EvidencePack evidence and evaluate deterministic R6. |
| `traffictwin diagnose report` | Emit a complete machine-readable DiagnosticReport for a bundle or EvidencePack JSON. |
| `traffictwin diagnose evaluate` | Evaluate declared or expanded severity/seed synthetic diagnostic fixtures. |
| `traffictwin diagnose render` | Render only already-computed deterministic diagnostic findings into prose. |

## evidence

| Command | Purpose |
| --- | --- |
| `traffictwin evidence build` | Build a versioned evidence-pack JSON document. |

## evidence-admission

| Command | Purpose |
| --- | --- |
| `traffictwin evidence-admission list` | List cases currently in the in-memory inbox (empty until populated). |
| `traffictwin evidence-admission show` | Show one case with its findings and ledger status (thin service output). |
| `traffictwin evidence-admission create-demo` | Create a demo pending case in the in-memory inbox (manual only). |
| `traffictwin evidence-admission decide` | Append one human decision to the hash-chained ledger (refuses invalid). |
| `traffictwin evidence-admission export` | Export admitted EvidenceAttachment for one admitted case (fail closed). |
| `traffictwin evidence-admission ledger` | Emit deterministic ledger JSON for one case (no private paths). |
| `traffictwin evidence-admission summary-csv` | Emit deterministic review-summary CSV for all cases in this process. |
| `traffictwin evidence-admission receipt` | Emit portable receipt for one ledger decision (no credential data). |

## experiment

| Command | Purpose |
| --- | --- |
| `traffictwin experiment summarise` | Summarise stored metric collections for one experiment. |
| `traffictwin experiment study-contract` | Publish the bounded STA-01 paired statistical method contract. |
| `traffictwin experiment equivalence-contract` | Publish the bounded STA-03 paired TOST method contract. |
| `traffictwin experiment regression-contract` | Publish the bounded STA-04 regression-gate method contract. |
| `traffictwin experiment power-contract` | Publish the bounded STA-05 paired power-planning method contract. |
| `traffictwin experiment n-way-contract` | Publish the bounded STA-02 N-way ranking method contract. |
| `traffictwin experiment statistical-study` | Evaluate one predeclared common-seed paired statistical study. |
| `traffictwin experiment n-way-ranking` | Rank compatible policies within each scenario family over common seeds. |
| `traffictwin experiment equivalence-study` | Evaluate one predeclared common-seed paired TOST equivalence study. |
| `traffictwin experiment power-analysis` | Estimate required common-seed pairs under a declared planning model. |
| `traffictwin experiment regression-golden` | Generate a reviewable golden contract from one completed typed artifact. |
| `traffictwin experiment regression-gate` | Evaluate one CI-ready pass/fail/unavailable regression gate. |
| `traffictwin experiment protocol` | Export a registered experiment as a deterministic YAML or CSV protocol. |
| `traffictwin experiment parameter-sweep-contract` | Print the bounded EXP-01 method and safety contract. |
| `traffictwin experiment parameter-sweep` | Expand a bounded sweep and materialise only its declared safe mode. |
| `traffictwin experiment mutation-contract` | Print the bounded EXP-02 method and safety contract. |
| `traffictwin experiment mutate-scenario` | Create one validated copied mutation of a synthetic/evaluation bundle. |
| `traffictwin experiment match-bundle` | Validate and match a completed bundle to a registered protocol slot. |
| `traffictwin experiment evidence` | Build a reusable experiment-level EvidencePack from stored metrics. |
| `traffictwin experiment winner-map` | Build a descriptive per-seed policy winner map. |
| `traffictwin experiment portfolio` | Evaluate the transparent synthetic portfolio prototype against a winner map. |
| `traffictwin experiment portfolio-study` | Evaluate a fixed transparent selector on an explicit held-out seed set. |
| `traffictwin experiment track-init` | Initialise manual tracking for every slot in a registered protocol. |
| `traffictwin experiment track-list` | List manually tracked protocol slots. |
| `traffictwin experiment track-update` | Apply one explicit manual slot-status transition. |

## integration

| Command | Purpose |
| --- | --- |
| `traffictwin integration sumo` | Read completed SUMO outputs or run the controlled synthetic example. |
| `traffictwin integration sumo contract` | Show the explicit SUMO XML mapping and unsupported capabilities. |
| `traffictwin integration sumo validate` | Validate and canonicalise immutable tripinfo and summary XML outputs. |
| `traffictwin integration sumo metrics` | Compute deterministic canonical trip metrics from accepted SUMO outputs. |
| `traffictwin integration sumo import` | Register accepted SUMO results and their deterministic canonical metrics. |
| `traffictwin integration sumo execute-and-import` | Preflight, execute, validate, and import one closed SUMO preset in the foreground. |
| `traffictwin integration sumo import-result` | Re-validate one published controlled SUMO result and import it idempotently. |
| `traffictwin integration external` | General read-only external-source discovery and contract tools. |
| `traffictwin integration external contract` | Show OPS-05 interface policy and the versioned reference-adapter contracts. |
| `traffictwin integration external discover` | Shallow-discover registered external sources without parsing or mutation. |
| `traffictwin integration external inspect` | Validate one selected source through the portable read-only OPS-05 interface. |
| `traffictwin integration manchester` | Bounded Manchester evidence and baseline-network tools. |
| `traffictwin integration manchester network` | Operator-invoked Greater Manchester baseline-network commands (MAN-09, planned). |
| `traffictwin integration manchester network scope` | Show the approved ADR-059 baseline scope and required-area inclusion. |
| `traffictwin integration manchester network acquire` | Acquire the pinned OSM extract into the workspace, or import a local one. |
| `traffictwin integration manchester network build` | Build one baseline-network candidate with the frozen netconvert recipe. |
| `traffictwin integration manchester network list` | List accepted baseline-network candidates in one workspace. |
| `traffictwin integration manchester network verify` | Re-verify one candidate's recorded raw and semantic digests. |
| `traffictwin integration manchester network connectivity` | Review one accepted network's motor-eligible connectivity and routability. |
| `traffictwin integration manchester network status` | Report honest baseline-network status, including what stays unavailable. |
| `traffictwin integration manchester network decode` | Decode a PBF extract to OSM XML with the frozen osmium recipe. |
| `traffictwin integration manchester network verify-decode` | Revalidate a promoted decoded OSM artifact and its receipt, fully offline. |
| `traffictwin integration manchester profile` | Read-only DfT temporal-profile candidate commands (MAN-09, planned). |
| `traffictwin integration manchester profile policy` | Print the declared temporal-profile policy without reading any evidence. |
| `traffictwin integration manchester profile build` | Build the temporal-profile candidate from one accepted raw-counts snapshot. |
| `traffictwin integration manchester profile inspect` | Reopen a stored profile and report its status without rebuilding it. |
| `traffictwin integration manchester workflow` | Read-only status across the Manchester research workflow (MAN-09, planned). |
| `traffictwin integration manchester workflow status` | Show where the Manchester research workflow stands and what blocks it. |
| `traffictwin integration manchester workflow decisions` | List the decisions only the repository owner can make. |
| `traffictwin integration manchester observation` | Operator-invoked DfT observation acquisition and inspection (MAN-02). |
| `traffictwin integration manchester observation snapshots` | List accepted DfT snapshots in a workspace. |
| `traffictwin integration manchester observation acquire` | Acquire one audited DfT dataset for Manchester local authority 85. |
| `traffictwin integration manchester match` | Read-only observation-to-network map-match views (MAN-09, planned). |
| `traffictwin integration manchester match policy` | Show the owner-approved candidate map-matching policy. |
| `traffictwin integration manchester match candidates` | Generate map-match candidates for every real count point. |
| `traffictwin integration manchester match review` | Show the manual-review queue. |
| `traffictwin integration manchester match ambiguity` | Measure how ambiguous matching is at each sensitivity radius. |
| `traffictwin integration manchester demand` | Count-constrained candidate demand views (MAN-09, planned). |
| `traffictwin integration manchester demand build` | Bind raw-count directions to network edges and summarise the demand input. |
| `traffictwin integration manchester run` | Operator-invoked controlled SUMO execution (MAN-09, planned). |
| `traffictwin integration manchester run preflight` | Report whether a controlled SUMO run can proceed, without running one. |
| `traffictwin integration manchester provider` | Fail-closed TfGM/NTIS provider-contract intake; never a source request. |
| `traffictwin integration manchester provider template` | Print a non-enabling all-unknown provider-response intake template. |
| `traffictwin integration manchester provider status` | Validate one private contract and print only its safe readiness projection. |
| `traffictwin integration manchester evidence` | Read-only lineage and permission-safe evidence export (MAN-09, planned). |
| `traffictwin integration manchester evidence lineage` | Show the chain of fingerprints binding the workflow's artifacts. |
| `traffictwin integration manchester evidence export` | Export a permission-safe evidence bundle. |

## manifest

| Command | Purpose |
| --- | --- |
| `traffictwin manifest infer` | Create a non-executable mapping draft from bounded CSV evidence. |
| `traffictwin manifest contract` | Show the deterministic inference catalogue, bounds, and unsupported behavior. |
| `traffictwin manifest confirm` | Explicitly accept/edit a draft and emit a confirmed mapping artifact. |
| `traffictwin manifest files` | Render confirmed file declarations for inspection or manual manifest editing. |
| `traffictwin manifest apply` | Apply confirmed mappings to a complete bundle-manifest metadata template. |

## metric-contract

| Command | Purpose |
| --- | --- |
| `traffictwin metric-contract validate` | Validate a registry JSON file and report findings. |
| `traffictwin metric-contract show` | Show registry contracts deterministically. |
| `traffictwin metric-contract merge` | Merge multiple registries deterministically. |
| `traffictwin metric-contract fingerprint` | Print deterministic fingerprint for a registry. |
| `traffictwin metric-contract export-csv` | Export registry contracts to deterministic CSV. |
| `traffictwin metric-contract built-in` | Show authoritative built-in metric contracts. |

## metrics

| Command | Purpose |
| --- | --- |
| `traffictwin metrics compute` | Compute deterministic metrics for a validated bundle. |
| `traffictwin metrics plugin-api` | Describe the trusted local custom-metric registration boundary. |
| `traffictwin metrics report` | Emit complete machine-readable metric JSON for a bundle. |
| `traffictwin metrics windows` | Compute declared metrics over aligned half-open fixed windows. |

## mobility

| Command | Purpose |
| --- | --- |
| `traffictwin mobility import` | Import a local mobility file into a private trace and an aggregate QA summary. |
| `traffictwin mobility check` | Compare a private trace with local detector counts and write aggregate results. |
| `traffictwin mobility window` | Cut a local mobility file into private traces, one per declared local time window. |

## participant-evaluation

| Command | Purpose |
| --- | --- |
| `traffictwin participant-evaluation analyse-mock` | Analyse only a dataset carrying the required synthetic_mock label. |

## provenance

| Command | Purpose |
| --- | --- |
| `traffictwin provenance metric` | Trace one metric result back to definitions, canonical records, and source rows. |
| `traffictwin provenance window-metric` | Trace one fixed-window metric to its accepted in-window source rows. |
| `traffictwin provenance contributors` | Export every canonical candidate row and its metric-inclusion state. |
| `traffictwin provenance difference-contract` | Publish the bounded PRO-01 difference-lineage contract. |
| `traffictwin provenance graph-contract` | Publish the deterministic bounded PRO-02 graph export contract. |
| `traffictwin provenance completeness-contract` | Publish the explicit PRO-03 report-claim denominator and score contract. |
| `traffictwin provenance completeness` | Inventory and score the typed claims in one run-like report. |
| `traffictwin provenance comparison-completeness` | Inventory and score every typed claim in one comparison report. |
| `traffictwin provenance difference-contributors` | Export compatible variation-minus-baseline contributor lineage. |
| `traffictwin provenance window-contributors` | Export every accepted candidate row for one fixed-window metric. |
| `traffictwin provenance rule` | Trace one diagnostic rule result back to cited metric evidence. |
| `traffictwin provenance run` | Trace the run, manifest, validation, metric, and diagnostic context. |
| `traffictwin provenance source` | Inspect one read-only declared tabular source row inside a bundle. |
| `traffictwin provenance export` | Export a provenance trace as JSON, Markdown, bounded DOT, or bounded GraphML. |

## registry

| Command | Purpose |
| --- | --- |
| `traffictwin registry init` | Initialise a SQLite metadata registry. |
| `traffictwin registry inspect` | Inspect a SQLite metadata registry. |
| `traffictwin registry migration-contract` | Show the ordered transactional OPS-01 migration boundary. |
| `traffictwin registry migration-status` | Inspect schema version and pending migrations without changing the registry. |
| `traffictwin registry migrate` | Atomically migrate an existing supported registry to a target version. |
| `traffictwin registry search-contract` | Show the deterministic read-only REP-05 search boundary. |
| `traffictwin registry search` | Search local registry records and bounded report text without writing an index. |
| `traffictwin registry annotation-contract` | Show the append-only REP-02 analyst-annotation boundary. |
| `traffictwin registry annotation-add` | Append one analyst-authored note or decision to a typed artifact reference. |
| `traffictwin registry annotation-list` | Read a bounded ordered page from the append-only annotation history. |

## release

| Command | Purpose |
| --- | --- |
| `traffictwin release status` | Show release, licence, and supported deployment modes. |
| `traffictwin release stage-demo-site` | Stage a Netlify-compatible synthetic-only static demonstration. |
| `traffictwin release v07-workspace-init` | Create a new, separately marked v0.7 workspace (REL-01 foundation). |
| `traffictwin release v07-durable-preview` | Preview a new durable v0.7 workspace without changing the target. |
| `traffictwin release v07-durable-create` | Create a new durable workspace after exact preview confirmation. |
| `traffictwin release v07-real-preflight` | Inspect the fixed local port-8502 run profile without source calls. |
| `traffictwin release v07-real-launch` | Run the confirmed fixed loopback Streamlit profile in the foreground. |
| `traffictwin release v07-operational-history-status` | Verify the private aggregate journal without source calls or mutation. |
| `traffictwin release v07-operational-day-preview` | Preview one deterministic UTC day with caller-declared cadence denominators. |
| `traffictwin release v07-workspace-inspect` | Read-only structural diagnosis of one v0.7 workspace marker and registry. |
| `traffictwin release v06-copy-preview` | Read-only preview of a byte-exact, non-active v0.6 registry copy. |
| `traffictwin release v06-copy` | Publish a byte-exact v0.6 registry copy under compatibility/v0.6. |
| `traffictwin release v06-attest` | Record the operator clean-checkout attestation for one registry. |
| `traffictwin release v06-migrate-preview` | Read-only plan for one attested same-schema activation. |
| `traffictwin release v06-migrate` | Back up the active v0.7 registry, then activate the attested source. |
| `traffictwin release v06-rollback` | Restore the backed-up registry while the migration receipt matches. |

## replay

| Command | Purpose |
| --- | --- |
| `traffictwin replay verify` | Verify internal capsule integrity (checksums, manifest fingerprint). |
| `traffictwin replay plan` | Build replay plan from a verified capsule or standalone artifacts. |
| `traffictwin replay run` | Execute only explicitly selected replayable entries and emit receipt. |
| `traffictwin replay compare` | Show expected vs actual fingerprint comparisons from a receipt. |
| `traffictwin replay show-receipt` | Display a receipt (JSON or canonical payload). |
| `traffictwin replay contract` | Show the allowlisted replay contract and evidence boundary. |

## report

| Command | Purpose |
| --- | --- |
| `traffictwin report run` | Export a deterministic single-run report. |
| `traffictwin report compare` | Export a deterministic baseline-versus-variation report. |
| `traffictwin report diagnostics` | Export a deterministic diagnostic report summary. |
| `traffictwin report full` | Export a deterministic full report as Markdown or standalone HTML. |
| `traffictwin report diff-contract` | Show the deterministic REP-03 structured report comparison boundary. |
| `traffictwin report executive-contract` | Show the deterministic REP-04 one-page summary boundary. |
| `traffictwin report executive` | Render a bounded supervisor summary from an existing structured report JSON. |
| `traffictwin report diff` | Compare two saved structured report JSON payloads without diffing prose. |
| `traffictwin report latex-contract` | Show the deterministic REP-01 table and figure boundary. |
| `traffictwin report latex-metrics` | Export metric results as an escaped LaTeX table and optional static figure. |
| `traffictwin report latex-comparison` | Export an existing pairwise metric comparison as LaTeX and an optional figure. |
| `traffictwin report latex-study` | Export a strict saved STA-01 study as LaTeX and an optional static figure. |
| `traffictwin report latex-rules` | Export deterministic bundle diagnostics as LaTeX and an optional status figure. |

## siting

| Command | Purpose |
| --- | --- |
| `traffictwin siting example` | Write the synthetic siting example inputs without running a simulation. |
| `traffictwin siting freeze` | Check settings, traces and site plans, then write a frozen siting protocol folder. |
| `traffictwin siting run` | Run a frozen siting protocol on its traces and write the aggregate report. |
| `traffictwin siting export` | Package a siting report as a verifiable .zip file of aggregate results. |
| `traffictwin siting verify` | Check a siting package against its recorded digests. |
| `traffictwin siting audit` | Verify a site comparison and screen small counts in each plan before sharing. |

## study

| Command | Purpose |
| --- | --- |
| `traffictwin study example` | Write the synthetic corridor example without running a simulation. |
| `traffictwin study freeze` | Check settings and inputs, then write a frozen urban study protocol. |
| `traffictwin study run` | Run a frozen urban study protocol on its traces and write the report. |
| `traffictwin study export` | Package a study report as a verifiable .zip file of aggregate results. |
| `traffictwin study verify` | Check a study package's contents against its recorded digests. |
| `traffictwin study audit` | Verify a study package, then write its audit and disclosure review. |

## synthetic

| Command | Purpose |
| --- | --- |
| `traffictwin synthetic presets` | List standalone synthetic scenario presets. |
| `traffictwin synthetic measurement-contract` | Publish the closed EXP-03 measurement-noise and dropout contract. |
| `traffictwin synthetic generate-config` | Generate one synthetic bundle from a complete strict YAML configuration. |
| `traffictwin synthetic generate-preset` | Generate one deterministic synthetic run bundle. |
| `traffictwin synthetic experiment-generate-preset` | Generate a deterministic multi-seed synthetic experiment. |
| `traffictwin synthetic verify` | Verify synthetic bundle labels and validation status. |
| `traffictwin synthetic case-study-pack` | Build baseline, incident, and infrastructure synthetic case-study artifacts. |

## workspace

| Command | Purpose |
| --- | --- |
| `traffictwin workspace preflight` | Dry-run preflight checks without mutation or network. |
| `traffictwin workspace plan` | Preview deterministic activation plan with confirmation digest. |
| `traffictwin workspace activate` | Activate workspace — requires exact preview digest; no network before confirmation. |
| `traffictwin workspace status` | Show workspace status without mutation. |
| `traffictwin workspace deactivate` | Deactivate workspace — preserves data by default; marker removal is confirmation-gated. |

Generated from the public CLI by `scripts/generate_reference_docs.py`.
