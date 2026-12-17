# TrafficTwin Deployment Targets

For an install-free preview, [try TrafficTwin on GitHub Pages](https://abdulla4akash.github.io/traffictwin-studio/) or [download the offline explorer](../examples/TrafficTwin-demo.zip?raw=true), extract it and open `TrafficTwin-demo/index.html`. The [deployment guide](../docs/deployment.md) explains how to prepare and check the files.

## Netlify Static Demonstration

The root `netlify.toml` builds a public-safe site from repository-generated **synthetic fixtures
only**. The build initialises a temporary standalone workspace and stages precomputed metrics,
diagnostic statuses, and deterministic HTML reports under `public/`.

It does not include live data, raw bundles, SQLite state, or a Python runtime.
The scenario selector is client-side inspection of precomputed values; it does not calculate
metrics in the browser.

Build locally from an environment with the full application (a uv checkout, or `.[studio]`):

```bash
traffictwin start .netlify-demo --prepare-only
traffictwin release stage-demo-site .netlify-demo --output public
netlify dev --dir public
```

## Streamlit Container

The root `Dockerfile` packages the full standalone synthetic Streamlit application. It installs
the package with the `studio` extra, because a plain install contains only the simulation core
and `traffictwin bench`. It creates the eight-scenario workspace at first launch under a
non-root user. It exposes port `8501`.

```bash
docker build -t traffictwin:0.7.0 .
docker run --rm -p 127.0.0.1:8501:8501 traffictwin:0.7.0
```

Use [the local app](http://127.0.0.1:8501) and download reports before stopping the container. It includes completed synthetic SUMO outputs. The container does not include a SUMO runtime.

## Sharing results

Check redistribution rights before sharing imported data or reports derived from it.

The software is licensed under [Apache-2.0](../LICENSE). Do not describe either target as production-ready.
