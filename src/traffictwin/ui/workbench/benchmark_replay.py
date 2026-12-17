"""Read-only Studio replay for an explicitly selected benchmark directory."""

import os
from pathlib import Path

import streamlit as st

from traffictwin.ui.pages.operations import render
from traffictwin.ui.state import ensure_session_state

if __name__ == "__main__":
    st.set_page_config(page_title="TrafficTwin Studio · Benchmark replay", layout="wide")
    ensure_session_state(st.session_state)
    render(benchmark_root=Path(os.environ["TRAFFICTWIN_BENCHMARK_ROOT"]))
