"""Opt-in suggestions inside the custom per-RSU allocation."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest


def _page() -> None:
    import streamlit as st

    from traffictwin.synthetic.queue_lab import Offer, QueueSettings, _compare
    from traffictwin.ui.components.queue_allocation import render_allocation

    def offer(name: str, target: str, at: float, deadline: float = 19) -> Offer:
        return Offer(name, "v1", target, at, deadline, 10000, 1000)

    jobs = (
        offer("r0", "a", 0),
        offer("r1", "b", 0),
        offer("r2", "c", 0),
        offer("r3", "a", 0.001),
        offer("r4", "b", 0.002, 25),
        offer("r5", "c", 0.002),
    )
    cfg = QueueSettings(
        pace=1,
        server_mcycles_s=1,
        vehicle_mcycles_s=2,
        uplink_mbps=1,
        return_ms=1,
        waiting_spaces=1,
        budget=st.session_state.get("budget", 15),
        target_percent=st.session_state.get("target", 50),
    )
    report = _compare(jobs, cfg, 0, "run", "fp", 0)
    st.session_state["facts"] = (report.workload, report.plans)
    render_allocation(report, case=0)


def _inputs(app: AppTest) -> list[int]:
    inputs: list[int] = []
    for i in range(3):
        value = app.number_input(key=f"ql_alloc_{i}").value
        assert isinstance(value, int)
        inputs.append(value)
    return inputs


def test_suggestions_are_opt_in_apply_and_clear() -> None:
    app = AppTest.from_function(_page, default_timeout=20).run()
    assert not app.exception and not app.button
    app.toggle(key="ql_alloc_open").set_value(True).run()
    assert _inputs(app) == [0, 0, 0]
    assert not any((b.key or "").startswith("ql_opt_apply") for b in app.button)
    facts = app.session_state["facts"]

    app.button(key="ql_opt_run").click().run()
    assert not app.exception
    found = app.session_state["ql_opt_result"]
    assert found.status == "meets_target" and found.complete
    assert any("Cheapest plans reaching 50%" in s.value for s in app.success)
    assert any("Exhaustive" in c.value and found.search_id in c.value for c in app.caption)
    rows = [b for b in app.button if (b.key or "").startswith("ql_opt_apply")]
    assert 1 <= len(rows) <= 5 and len(app.dataframe) == 1

    best = found.best.as_mapping()
    app.button(key="ql_opt_apply_1").click().run()
    assert not app.exception
    assert _inputs(app) == [best["a"], best["b"], best["c"]]
    assert app.button(key="ql_opt_apply_1").disabled
    assert app.button(key="ql_opt_apply_1").label == "Applied"
    assert app.session_state["facts"] == facts and app.session_state["ql_opt_result"] == found

    app.number_input(key="ql_alloc_2").set_value(2).run()
    assert not app.button(key="ql_opt_apply_1").disabled

    app.button(key="ql_opt_clear").click().run()
    assert "ql_opt_result" not in app.session_state
    assert not any((b.key or "").startswith("ql_opt_apply") for b in app.button)
    assert _inputs(app)[2] == 2


def test_settings_change_discards_stale_suggestions_and_reports_shortfall() -> None:
    app = AppTest.from_function(_page, default_timeout=20)
    app.session_state["target"] = 100
    app.session_state["budget"] = 5
    app.run()
    app.toggle(key="ql_alloc_open").set_value(True).run()
    app.button(key="ql_opt_run").click().run()
    assert any("No affordable plan reaches 100%" in w.value for w in app.warning)
    old = app.session_state["ql_opt_result"].search_id

    app.session_state["budget"] = 0
    app.run()
    assert "ql_opt_result" not in app.session_state
    assert any("earlier suggestions were cleared" in c.value for c in app.caption)
    app.button(key="ql_opt_run").click().run()
    fresh = app.session_state["ql_opt_result"]
    assert fresh.search_id != old and fresh.budget == 0
    assert [s.id for s in fresh.suggestions] == ["alloc-000"]
    app.button(key="ql_opt_apply_1").click().run()
    assert _inputs(app) == [0, 0, 0] and not app.exception
