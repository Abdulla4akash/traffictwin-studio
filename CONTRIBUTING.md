# Contributing to TrafficTwin Studio

Start with a reproducible example. A useful bug report includes the command or page, expected and actual behaviour, Python and TrafficTwin versions, and the smallest synthetic input that reproduces it. Keep provider keys, real workspaces, personal paths and unpublished research out of issues and patches.

## Set up a checkout

A source ZIP is enough to run the app. Use a full clone for development. The release checks inspect Git history, including two commits preserved on `reference/e3-dynamic-resource-v2`. Leave that branch intact and base changes on current `main`.

```bash
git clone https://github.com/Abdulla4akash/traffictwin-studio.git
cd traffictwin-studio
git switch -c my-change
```

[Install uv](https://docs.astral.sh/uv/getting-started/installation/) and run the following commands from the repository root.

```bash
uv sync --locked --python 3.12 --extra dev
uv run --locked traffictwin start --prepare-only
uv run --locked python examples/first_comparison.py
```

The development environment includes Studio, the `rl` extra and packages for the integration tests. A plain install provides only the simulation core and `traffictwin bench`; the `studio` extra adds the app. Keep the generated `.traffictwin-demo/` directory local.

## Make a change

- Keep calculations in the library. Both the CLI and Streamlit should use the same validation, metrics, comparison and provenance logic.
- Carry the evidence source, units, denominators and missing-value states through every display and export. Add a regression test that would have failed before the fix.
- Keep demo changes synthetic. A missing optional integration should leave the core workflow usable. Preserve third-party notices and the exact bytes of archived inputs.
- For interface changes, check the first visit, a return visit, narrow screens, light and dark modes and keyboard operation. Use readable labels and keep specialist controls discoverable.
- Seven read-only views use public files from `docs/`. A wheel includes only the files listed in [build_reference_records.py](scripts/build_reference_records.py) for those views. To change the list, check each file's provenance and permission first. Run `uv run --locked python scripts/build_reference_records.py`, then update the SHA-256 in [studio.py](src/traffictwin/resources/studio.py). Tests compare every member with its source.
- For changed commands, refresh the [command index](docs/reference/generated/command_index.md) and `docs/reference/generated` with `uv run --locked python scripts/generate_reference_docs.py`. For offline explorer changes, regenerate the ZIP with `uv run --locked python scripts/build_example_archive.py` and inspect it.

## Check the result

Run the relevant tests as you work. For changes to installation or the first comparison, start here.

```bash
uv run --locked python -m pytest tests/integration/test_workspace_start.py tests/unit/test_demo_distribution.py
uv run --locked python scripts/build_example_archive.py --check
```

Maintainers use CSF for integration checks. The [portable workflow](.github/workflows/ci.yml) is disabled on GitHub.
The CSF runner uses the six [test groups](scripts/ci_shard.py) and subdivides large groups by file.
With two allocated CPUs, [pytest-xdist](https://pytest-xdist.readthedocs.io/en/stable/distribution.html)
keeps each file on one worker. A single-CPU job runs serially. Every test must be accounted for exactly
once per Python version by the [inventory check](scripts/ci_inventory.py).

| Trusted revision submitted to the maintainer runner | Checks |
| --- | --- |
| Named development branch | Python 3.11 with no coverage tracing |
| `main`, same-repository pull request or exact integration commit | Python 3.11 and 3.12 with combined coverage per interpreter, package checks and container smoke test |

Submit a batch once. A newer descendant on the same named branch or pull request supersedes a running
predecessor after the scheduler accepts its replacement. Explicitly pinned commits remain independent.
The report includes the 40 slowest tests per interpreter, the dependency inventory and the
[synthetic replay checks](docs/benchmark_validation.md). CSF access is unnecessary for local development.

Run the main checks locally from the repository root.

```bash
uv lock --check
uv run --locked python scripts/verify_distribution.py
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked mypy
uv run --locked python scripts/dependency_licenses.py --output artifacts/licences.json
uv run --locked python scripts/benchmark_checks.py --check --report artifacts/validation.json
uv run --locked python -m pytest --durations=40 --cov=traffictwin --cov-report=term-missing
uv run --locked python -m build
```

The [installed-app check](scripts/check_installed_app.py) runs with the Python interpreter of a clean virtual environment containing the built wheel and its `studio` extra. It starts from a temporary working directory to catch missing package files. Use `--all-pages` to test every direct link. For a local Unix shell, use the following commands after building the package.

```bash
TEST_ENV="$(mktemp -d)"
uv venv --python 3.12 "$TEST_ENV"
WHEEL=(dist/traffictwin-*.whl)
uv pip install --python "$TEST_ENV/bin/python" "${WHEEL[0]}[studio]"
"$TEST_ENV/bin/python" scripts/check_installed_app.py --all-pages
```

The [core check](scripts/check_core_install.py) uses a second clean environment with the wheel alone.

```bash
CORE_ENV="$(mktemp -d)"
uv venv --python 3.12 "$CORE_ENV"
uv pip install --python "$CORE_ENV/bin/python" "${WHEEL[0]}"
"$CORE_ENV/bin/python" scripts/check_core_install.py
```

## Submit for review

Describe the user-visible change, the exact revision you tested, the checks you ran and any remaining limitations. Do not report a skipped test as passed. Keep experimental claims separate from software checks. Follow the [repository instructions](AGENTS.md) for independent review and the current research execution boundaries.

[Architecture](docs/architecture_current_release.md) · [Developer guide](docs/developer_guide.md) · [Distribution checks](scripts/verify_distribution.py) · [Documentation](docs/index.md)
