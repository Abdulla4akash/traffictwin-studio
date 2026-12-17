# TrafficTwin Doctor

`traffictwin doctor` is a read-only operational diagnosis for the TrafficTwin runtime and any
workspace, registry, or canonical cache targets you explicitly select. It reports missing optional
components and unsupported capabilities without pretending that they are core installation
failures.

## Quick Start

Doctor is part of the full application. In a checkout, use `uv sync --locked` or install
`python -m pip install ".[studio]"` in your environment. To inspect available scenarios
with the core alone, run `traffictwin bench scenarios`.

Inspect the active runtime with the following command.

```bash
traffictwin doctor
```

Inspect a standalone workspace and its declared registry:

```bash
traffictwin doctor --workspace .traffictwin-demo
```

Inspect a registry directly:

```bash
traffictwin doctor --registry .traffictwin-demo/registry.sqlite
```

Inspect the cache identity for one raw bundle. Both options are required together:

```bash
traffictwin doctor \
  --bundle tests/fixtures/bundles/baseline_valid \
  --cache-root .traffictwin-cache
```

Use JSON for automation:

```bash
traffictwin doctor --workspace .traffictwin-demo --format json
```

Inspect the versioned contract without running a diagnosis:

```bash
traffictwin doctor --contract --format json
```

## Status Semantics

| Check state | Meaning |
|---|---|
| `pass` | The observed evidence satisfies that exact check. |
| `warning` | Inspection succeeded, but the selected workflow needs operator attention. |
| `blocked` | The selected workflow cannot safely proceed under the observed state. |
| `unavailable` | Optional component/evidence was absent; it is not treated as zero or pass. |

The report's overall state uses only checks required by the invocation:

- `healthy`: all requested required checks passed;
- `degraded`: no requested required check is blocked, but at least one has a warning;
- `blocked`: a requested required check is blocked or unavailable.

The CLI exits `0` for `healthy` and `degraded`, and `1` for `blocked`. Missing optional
commands remain visible without blocking generic bundle import.

## What It Checks

### Runtime and dependencies

- Python is at least 3.11.
- The full application has its core and Studio dependencies.
- The optional learning, local SUMO and development libraries are listed separately.
- The optional `sumo`, `tectonic` and Graphviz `dot` commands can be located.

Command discovery uses path lookup only. Doctor never executes those commands. Finding `sumo`
does not enable or imply a TrafficTwin SUMO launcher.

### Optional integrations and capabilities

Doctor reports separate capability manifests for `generic_csv` (ordinary TrafficTwin bundles)
and `sumo_results_v1` (completed SUMO results). Each lists supported, unsupported and unknown
capabilities. Neither import path launches a simulator. The [controlled SUMO preset](integration/sumo_controlled_execution.md)
has its own preflight.

### Workspace

With `--workspace`, doctor checks the bounded standalone marker, schema, required directories,
declared scenario paths, and registry path. Declared paths must remain under the workspace. It does
not regenerate the demo, create directories, validate every bundle, or render reports.

### Registry

Registry diagnosis uses the OPS-01 immutable read-only SQLite inspection path. It reports current,
upgradeable, legacy, empty, future, corrupt, and integrity-failure states without applying a
migration. When `--workspace` and `--registry` identify the same file, the file is inspected once
and both sources are recorded.

### Permissions

Doctor reports current read/traverse and write access for selected local targets. It never tests
write access by creating or editing a file. `os.access` is a point-in-time advisory check: ACLs,
sandbox policy, ownership changes, locks, disk space, and later access can still differ.

### Canonical cache

`--bundle` plus `--cache-root` re-fingerprints the raw bundle and uses the OPS-02 read-only verifier.
The report carries the exact cache state and key. A missing cache root remains absent; a stale,
incompatible, or corrupt entry remains untouched for explicit operator investigation.

## Reading Common Results

- `dependency.optional.numpy = unavailable`: install the `rl` extra for the
  [Gymnasium wrapper](open_core.md#train-with-reinforcement-learning). Ordinary imports still work.
- `registry...integrity = blocked`: work on a copy and follow the migration/recovery guide. Doctor
  intentionally does not repair it.
- `cache.integrity = warning` with `miss`: run normal cold validation or `bundle cache-validate` if
  you intentionally want to publish a cache entry.
- `cache.integrity = warning` with `stale`, `incompatible`, or `corrupt`: inspect the exact reported
  entry. Doctor never deletes or overwrites it.
- `permission...write = warning`: read-only inspection can work, but workflows that intentionally
  write to that target may fail.
- `capability.direct-launch = blocked`: expected import-first product boundary, not evidence of a
  damaged installation.

## Non-Mutation Guarantee and Limits

OPS-03 v1 has no repair mode. It does not install dependencies, initialise or migrate registries,
create workspaces, warm/repair caches, change permissions, launch simulators, run compilers,
execute browsers, or make network calls.

Operational reports include local versions and selected paths. Review them before public sharing.
They do not establish scientific validity, external integration correctness, data permission, or
future access.

The machine-readable contract is generated at
[doctor contract](reference/generated/doctor_contract.json), and the governing decision is
[ADR-046](decisions/ADR-046-read-only-environment-doctor.md).
