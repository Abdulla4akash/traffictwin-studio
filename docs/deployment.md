# Sharing and deployment

Share the [live demo](https://abdulla4akash.github.io/traffictwin-studio/) to let readers explore six synthetic scenarios and five reports. Use the local app or container to create scenarios and import your own files.

To move from the demo to the full app, choose **Run locally** and copy the launch command. Follow the [installation guide](demo_quickstart.md) for pip, Windows PowerShell or a source checkout.

## GitHub Pages

GitHub Pages serves the root of the `gh-pages` branch over HTTPS. It contains the extracted [example archive](../examples/TrafficTwin-demo.zip) and `.nojekyll`. The [published manifest](https://abdulla4akash.github.io/traffictwin-studio/site-manifest.json) lists the data sources and file checksums. The explorer runs in the browser. It has no upload form, server-side app or connection to your workspace.

Changes to `main` leave the public demo untouched. To verify a refresh, rebuild the archive using the commands below and compare the published files with the extracted contents. Keep workspaces, registries and original input files out of the publishing branch.

## Share a specific view

Choose **Share view** beside **Run traces** or **Share replay** next to the replay title. Playback pauses while you copy the link. If clipboard access is unavailable, copy the selected address manually. For example, [this incident link](https://abdulla4akash.github.io/traffictwin-studio/#replay/stressed_demand/load/150/veh-002) opens the stressed run at 150 seconds and follows `veh-002`.

Choose **Share task** for [a task record](https://abdulla4akash.github.io/traffictwin-studio/#task/stressed_demand/queue/task-stressed_demand-0027) or **Share plan** for [a queue comparison](https://abdulla4akash.github.io/traffictwin-studio/#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90). The planner uses precomputed schedules, with a budget and target that filter the choices. The [model guide](queue_planner.md) describes the workload cases.

All four buttons create links to the public synthetic demo, even when used offline or on a separate deployment. The fragment contains the section, variation and measurement. A replay can add a recorded time and vehicle. A task link adds its ID. A plan adds the task ID, plan index, workload case, budget and target. The link omits the current address, local paths and query parameters. A recipient needs a network connection to open the public link. For a fully offline demonstration, share the ZIP.

## Offline explorer

[Download the demo ZIP](../examples/TrafficTwin-demo.zip?raw=true), extract the folder and open `TrafficTwin-demo/index.html`. Keep the reports beside the page. No server, account or network connection is required.

![The offline explorer with a stressed-demand comparison, sampled chart, time control and readings for both runs.](images/offline-demo.png)

The explorer contains one baseline and five synthetic variations. Select a signal and move the time control to compare a pair of samples. Choose **Replay** to follow a vehicle through its recorded positions. **Play** advances one saved frame at a time. Task arrivals and completions refer to the displayed time window. The headline metrics, rule statuses and reports describe the entire run. The five HTML reports also open with JavaScript disabled.

Generate your own local copy of the site from a checkout with [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv run --locked traffictwin start .netlify-demo --prepare-only
uv run --locked traffictwin release stage-demo-site .netlify-demo --output public
uv run --locked python scripts/build_example_archive.py --check
```

Open `public/index.html`. Staging checks the example data before writing the site. Use a fresh output path to keep an earlier build. The last command independently rebuilds the distribution in a temporary directory and checks the bytes against `examples/TrafficTwin-demo.zip`.

## Netlify Static Demonstration

The [Netlify configuration](../netlify.toml) stages the same example site into `public/`. The generated `site-manifest.json` includes scenario IDs, package and licence status, source flags and file hashes. It declares `synthetic: true`, `live_data: false` and `external_integration: false`. Staging is a local operation. Publishing needs a separate deployment.

## Streamlit Container

The root `Dockerfile` builds the complete standalone Streamlit application with an initialised
synthetic workspace. It installs the package with the `studio` extra and stops the build if
Streamlit or the full command line is missing:

```bash
docker build -t traffictwin:0.7.0 .
docker run --rm -p 127.0.0.1:8501:8501 traffictwin:0.7.0
```

Open [127.0.0.1:8501](http://127.0.0.1:8501). The app runs as a non-root user and the image includes a Streamlit health check. The disposable container contains the starter, packaged CSV and completed synthetic SUMO files. It needs no simulator binary or credential. Download reports before stopping it. Files saved inside the container are removed with `--rm`.

Keep this local workbench on loopback. It can read files and write outputs inside its environment. Do not expose it as an unauthenticated public service.

Check redistribution rights before sharing imported data. The project’s Apache-2.0 licence covers its own work.

## Core and Studio installs

A plain `pip install` of the package installs the simulation core only: `traffictwin.env`, `traffictwin bench` and the run bundles it writes. It does not install Streamlit or the other interface and reporting packages. On a core install, `traffictwin --help` lists `bench`, and any other command prints the command that adds the full application instead of failing.

| Install | Provides |
| --- | --- |
| `pip install <source>` | Simulation core, `traffictwin bench`, run bundles |
| `pip install "<source>[studio]"` | The full application: Studio, `traffictwin start` and every other command |
| `pip install "<source>[rl]"` | Adds Gymnasium, NumPy and PettingZoo for learning environments |
| `uv sync` in a checkout | The full application, through the default `studio` dependency group |
| `uv sync --no-default-groups` | The core only, to check what a plain install provides |

Here `<source>` is a wheel file, a checkout directory or a `git+https` URL. With uvx, name the extra in `--from`, for example `uvx --from "traffictwin[studio] @ git+https://github.com/Abdulla4akash/traffictwin-studio.git" traffictwin start`. Every deployment above that runs Streamlit or `traffictwin start` needs the full application.

To check a core install, put the wheel alone in a new environment and run `python scripts/check_core_install.py` with that environment's interpreter.

## Security Boundary

- Static deployment contains no SQLite database or raw bundle files.
- The static site uses escaped embedded JSON and finite numeric serialization.
- Netlify headers disable framing, MIME sniffing, camera, microphone, and geolocation.
- The container runs only the packaged Streamlit entry point.
- Neither deployment executes imported bundle contents.

## Related Documents

- [Standalone demo](standalone_demo.md)
- [Security and privacy](security_and_privacy.md)
- [Release guide](release_guide.md)
- [Limitations and future work](limitations_and_future_work.md)
