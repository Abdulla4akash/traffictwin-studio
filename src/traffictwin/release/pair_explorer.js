"use strict";
// Presentation only. Every value was computed by TrafficTwin before export; this
// script selects, formats and draws it. Data is inserted with textContent only.
(() => {
  const data = JSON.parse(document.getElementById("pair-data").textContent);
  const ROLES = ["baseline", "variation"];
  const TITLES = {baseline: "Baseline", variation: "Variation"};
  const SVG = "http://www.w3.org/2000/svg";
  const byId = (id) => document.getElementById(id);
  const state = {
    signal: data.selection.signal,
    time: null,
    vehicle: "",
    task: {baseline: null, variation: null},
  };

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }
  function svg(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, String(v));
    return node;
  }
  function missing(text) { return el("span", text || "Unavailable", "missing"); }
  function fmt(value, unit) {
    if (value === null || value === undefined) return null;
    if (typeof value === "number") {
      const text = Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(6)));
      return unit ? text + " " + unit : text;
    }
    if (typeof value === "boolean") return value ? "yes" : "no";
    return String(value);
  }
  function cell(row, value, unit, cls) {
    const td = el("td", null, cls);
    const text = fmt(value, unit);
    td.append(text === null ? missing() : text);
    row.append(td);
  }
  function table(target, headers, rows) {
    const head = el("thead");
    const tr = el("tr");
    for (const h of headers) { const th = el("th", h); th.scope = "col"; tr.append(th); }
    head.append(tr);
    const body = el("tbody");
    rows.forEach((r) => body.append(r));
    target.replaceChildren(head, body);
  }

  // Header, labels and warnings
  byId("title").textContent = "What-If comparison · " + data.pair.pair_id;
  byId("labels").replaceChildren(...data.pair.evidence_labels.map((x) => el("span", x)));
  const notes = [...data.warnings, ...data.selection.notes];
  if (notes.length) {
    const list = el("ul");
    notes.forEach((n) => list.append(el("li", n)));
    byId("warnings").replaceChildren(list);
    byId("warnings").hidden = false;
  }

  byId("changes-link").textContent = "Changed settings (" + data.changed.length + ")";

  // Keep the same four measurements and units as the installed workbench.
  const headline = [
    ["task.completion.rate", "Task completion", 100, "%", " pp"],
    ["task.latency.p95_ms", "P95 task latency", 1, " ms", " ms"],
    ["trip.duration.p95_s", "P95 trip time", 1, " s", " s"],
    ["infra.queue_length.max", "Peak queue", 1, " tasks", " tasks"]
  ];
  const summary = headline.map(([key, label, scale, unit, deltaUnit]) => {
    const m = data.metrics.find((entry) => entry.key === key);
    const row = el("tr");
    const title = el("th", label);
    title.scope = "row";
    row.append(title);
    for (const col of ["baseline", "variation", "delta"]) {
      const value = m?.[col];
      const td = el("td", null, "num");
      if (typeof value === "number" && Number.isFinite(value)) {
        const n = Number((value * scale).toFixed(col === "delta" && scale === 100 ? 2 : 1));
        let suffix = col === "delta" ? deltaUnit : unit;
        if (suffix === " tasks" && Math.abs(n) === 1) suffix = " task";
        td.textContent = (col === "delta" && n > 0 ? "+" : "") + n + suffix;
      } else td.append(missing());
      row.append(td);
    }
    return row;
  });
  table(byId("headline"), ["Metric", "Baseline", "Variation", "Change"], summary);

  // Changed settings
  table(byId("changes-table"), ["Setting", "Baseline", "Variation"], data.changed.map((c) => {
    const tr = el("tr");
    const th = el("th", c.label || c.field);
    th.scope = "row";
    if (c.label) th.append(el("div", c.field, "caption mono"));
    tr.append(th);
    cell(tr, c.baseline, c.unit);
    cell(tr, c.variation, c.unit);
    return tr;
  }));

  // Measures
  const metricRows = [...data.metrics, ...data.unavailable_metrics].map((m) => {
    const tr = el("tr");
    const th = el("th", m.key, "mono");
    th.scope = "row";
    tr.append(th);
    cell(tr, m.baseline, m.unit, "num");
    cell(tr, m.variation, m.unit, "num");
    cell(tr, m.delta === null ? null : (m.delta > 0 ? "+" : "") + fmt(m.delta, m.unit), null, "num");
    const status = el("td", m.status);
    if (m.reasons.length) status.append(el("div", m.reasons.join(", "), "caption"));
    tr.append(status);
    return tr;
  });
  table(byId("metrics-table"), ["Measure", "Baseline", "Variation", "Change", "Status"], metricRows);

  const measureQuery = byId("measure-query");
  function filterMeasures() {
    const q = measureQuery.value.trim().toLowerCase();
    let visible = 0;
    for (const row of metricRows) {
      row.hidden = !row.textContent.toLowerCase().includes(q);
      if (!row.hidden) visible++;
    }
    byId("measure-count").textContent = visible + " of " + metricRows.length + " measures";
  }
  measureQuery.addEventListener("input", filterMeasures);
  filterMeasures();

  // Time axis: union of recorded position frames in both runs.
  const frameTimes = data.bounds.frame_times;
  const slider = byId("time");
  slider.max = String(Math.max(frameTimes.length - 1, 0));
  slider.disabled = frameTimes.length === 0;
  const startIndex = data.selection.time === null ? 0 : frameTimes.indexOf(data.selection.time);
  slider.value = String(Math.max(startIndex, 0));
  state.time = frameTimes.length ? frameTimes[Number(slider.value)] : null;

  // Signal chart
  const signalSelect = byId("signal");
  for (const [name, label] of Object.entries(data.signals)) {
    const opt = el("option", label);
    opt.value = name;
    signalSelect.append(opt);
  }
  signalSelect.value = state.signal;

  function drawChart() {
    const chart = byId("chart");
    const W = 720, H = 240, L = 48, R = 12, T = 12, B = 28;
    const series = ROLES.map((r) => data.runs[r].traces[state.signal] || []);
    const values = series.flat().map((p) => p[1]).filter((v) => v !== null);
    const times = series.flat().map((p) => p[0]);
    const nodes = [];
    const desc = [];
    if (!times.length || !values.length) {
      nodes.push(svg("text", {x: W / 2, y: H / 2, "text-anchor": "middle", class: "tick"}));
      nodes[0].textContent = "No recorded samples for this signal in either run.";
      chart.replaceChildren(...nodes);
      byId("chart-desc").textContent = data.signals[state.signal] + ": no recorded samples.";
      return;
    }
    const t0 = Math.min(...times), t1 = Math.max(...times);
    let v0 = Math.min(0, ...values), v1 = Math.max(...values);
    if (v1 === v0) v1 = v0 + 1;
    const x = (t) => L + (t1 === t0 ? 0 : (t - t0) / (t1 - t0)) * (W - L - R);
    const y = (v) => H - B - ((v - v0) / (v1 - v0)) * (H - T - B);
    nodes.push(svg("line", {x1: L, y1: H - B, x2: W - R, y2: H - B, class: "axis"}));
    nodes.push(svg("line", {x1: L, y1: T, x2: L, y2: H - B, class: "axis"}));
    for (const [v, yy] of [[v0, H - B], [v1, T + 8]]) {
      const t = svg("text", {x: L - 4, y: yy, "text-anchor": "end", class: "tick"});
      t.textContent = fmt(v);
      nodes.push(t);
    }
    for (const [tv, anchor] of [[t0, "start"], [t1, "end"]]) {
      const t = svg("text", {x: x(tv), y: H - 8, "text-anchor": anchor, class: "tick"});
      t.textContent = fmt(tv, "s");
      nodes.push(t);
    }
    ROLES.forEach((role, i) => {
      // Missing samples break the line; nothing is filled in.
      let d = "", pen = false, gaps = 0;
      for (const [t, v] of series[i]) {
        if (v === null) { pen = false; gaps += 1; continue; }
        d += (pen ? "L" : "M") + x(t).toFixed(1) + " " + y(v).toFixed(1);
        pen = true;
      }
      if (d) nodes.push(svg("path", {d, class: role === "baseline" ? "line-base" : "line-var"}));
      desc.push(TITLES[role] + ": " + series[i].length + " samples" + (gaps ? ", " + gaps + " missing" : ""));
    });
    if (state.time !== null && state.time >= t0 && state.time <= t1) {
      nodes.push(svg("line", {x1: x(state.time), y1: T, x2: x(state.time), y2: H - B, class: "line-cursor"}));
    }
    chart.replaceChildren(...nodes);
    byId("chart-desc").textContent = data.signals[state.signal] + ". " + desc.join("; ") + ".";
  }
  signalSelect.addEventListener("change", () => { state.signal = signalSelect.value; drawChart(); });

  // Vehicles present in either run
  const vehicles = new Set();
  ROLES.forEach((r) => data.runs[r].frames.forEach((f) => f.vehicles.forEach((v) => vehicles.add(v.id))));
  ROLES.forEach((r) => data.runs[r].tasks.forEach((t) => vehicles.add(t.vehicle)));
  const vehicleSelect = byId("vehicle");
  const any = el("option", "All vehicles");
  any.value = "";
  vehicleSelect.append(any);
  [...vehicles].sort().forEach((id) => { const o = el("option", id); o.value = id; vehicleSelect.append(o); });

  function frameAt(role) {
    // Latest recorded frame at or before the selected time; never interpolated.
    let found = null;
    for (const f of data.runs[role].frames) { if (f.time <= state.time) found = f; else break; }
    return found;
  }

  function drawFrames() {
    byId("time-out").textContent = state.time === null ? "No recorded positions" : fmt(state.time, "s");
    slider.setAttribute("aria-valuetext", state.time === null ? "No recorded positions" : fmt(state.time, "s"));
    const bx = data.bounds.x, by = data.bounds.y;
    for (const role of ROLES) {
      const box = byId("frame-" + role);
      const head = el("h3", TITLES[role] + " · " + data.runs[role].run_id);
      const f = state.time === null ? null : frameAt(role);
      if (!f || !bx || !by) {
        box.replaceChildren(head, missing("No recorded position at or before this time."));
        continue;
      }
      const W = 340, H = 180, P = 10;
      const sx = (v) => P + (bx[1] === bx[0] ? 0.5 : (v - bx[0]) / (bx[1] - bx[0])) * (W - 2 * P);
      const sy = (v) => H - P - (by[1] === by[0] ? 0.5 : (v - by[0]) / (by[1] - by[0])) * (H - 2 * P);
      const plot = svg("svg", {viewBox: `0 0 ${W} ${H}`, role: "img"});
      let selected = null;
      for (const v of f.vehicles) {
        const isSel = v.id === state.vehicle;
        const dot = svg("circle", {cx: sx(v.x).toFixed(1), cy: sy(v.y).toFixed(1), r: isSel ? 5 : 3,
          class: "dot " + (isSel ? "sel" : role === "baseline" ? "base" : "var")});
        const tip = svg("title");
        tip.textContent = v.id + " · x " + fmt(v.x) + ", y " + fmt(v.y) + (v.speed === null ? "" : " · " + fmt(v.speed, "m/s"));
        dot.append(tip);
        plot.append(dot);
        if (isSel) selected = v;
      }
      plot.setAttribute("aria-label", TITLES[role] + ": " + f.vehicles.length + " recorded positions at " + fmt(f.time, "s"));
      const info = el("p", "Recorded at " + fmt(f.time, "s") + " · " + f.vehicles.length + " vehicles", "caption");
      const extra = el("p", null, "caption");
      extra.textContent = "Arrivals (60 s window) " + (fmt(f.arrivals) ?? "unavailable") +
        " · completions " + (fmt(f.completions) ?? "unavailable") +
        (f.incidents.length ? " · incidents: " + f.incidents.join("; ") : " · no active incident");
      const vline = el("p", null, "caption");
      if (state.vehicle) {
        vline.textContent = selected
          ? state.vehicle + ": x " + fmt(selected.x) + ", y " + fmt(selected.y) + " · " +
            (fmt(selected.speed, "m/s") ?? "speed unavailable") + (selected.lane ? " · " + selected.lane : "")
          : state.vehicle + ": no recorded position in this frame";
      }
      box.replaceChildren(head, plot, info, extra, vline);
    }
  }

  // Both clocks advance by recorded samples, without filling gaps.
  const play = byId("pair-play");
  const previous = byId("pair-prev");
  const next = byId("pair-next");
  const incident = byId("pair-incident");
  const firstIncident = frameTimes.findIndex((time) => ROLES.some((role) =>
    data.runs[role].frames.some((f) => f.time === time && f.incidents.length)));
  let timer = null;
  function pause() {
    if (timer !== null) window.clearInterval(timer);
    timer = null;
    play.textContent = "Play both";
  }
  function showTime(index) {
    slider.value = String(Math.min(Math.max(0, index), Math.max(0, frameTimes.length - 1)));
    state.time = frameTimes[Number(slider.value)] ?? null;
    previous.disabled = Number(slider.value) <= 0;
    next.disabled = Number(slider.value) >= frameTimes.length - 1;
    play.disabled = frameTimes.length < 2;
    incident.disabled = firstIncident < 0;
    if (next.disabled) pause();
    drawFrames();
    drawChart();
  }
  previous.addEventListener("click", () => { pause(); showTime(Number(slider.value) - 1); });
  next.addEventListener("click", () => { pause(); showTime(Number(slider.value) + 1); });
  incident.addEventListener("click", () => { pause(); showTime(firstIncident); });
  play.addEventListener("click", () => {
    if (timer !== null) { pause(); return; }
    if (next.disabled) showTime(0);
    timer = window.setInterval(() => showTime(Number(slider.value) + 1), 850);
    play.textContent = "Pause";
  });
  document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });

  const outcome = byId("pair-outcome");
  const taskQuery = byId("pair-query");
  const categories = new Set(ROLES.flatMap((role) => data.runs[role].tasks.map((t) => t.outcome)));
  for (const category of categories) outcome.append(el("option", category));
  function drawTasks() {
    for (const role of ROLES) {
      const box = byId("tasks-" + role);
      const run = data.runs[role];
      const query = taskQuery.value.trim().toLowerCase();
      const list = run.tasks.filter((t) => (!state.vehicle || t.vehicle === state.vehicle)
        && (!outcome.value || t.outcome === outcome.value)
        && (!query || [t.id, t.vehicle].some((s) => s.toLowerCase().includes(query))));
      const head = el("h3", TITLES[role] + " · " + list.length + " of " + run.tasks.length + " tasks");
      const ol = el("ol");
      list.forEach((t) => {
        const b = el("button", fmt(t.time, "s") + " · " + t.vehicle + " · " + t.outcome);
        b.title = t.id;
        b.setAttribute("aria-label", b.textContent + " · " + t.id);
        b.type = "button";
        b.setAttribute("aria-pressed", String(state.task[role] === t.id));
        b.addEventListener("click", () => {
          const position = ol.scrollTop;
          state.task[role] = t.id;
          drawTasks();
          box.querySelector("ol").scrollTop = position;
          box.querySelector('button[aria-pressed="true"]').focus({preventScroll:true});
        });
        const li = el("li");
        li.append(b);
        ol.append(li);
      });
      const parts = [head, list.length ? ol : missing("No tasks for this selection.")];
      const chosen = list.find((t) => t.id === state.task[role]);
      if (chosen) {
        const c = chosen.card;
        parts.push(el("h3", c.title + " · " + c.outcome));
        const arrivalFrame = run.frames.find((f) => f.time >= chosen.time);
        if (arrivalFrame) {
          const jump = el("button", "Replay both at " + fmt(arrivalFrame.time, "s"));
          jump.type = "button";
          jump.addEventListener("click", () => {
            pause();
            state.vehicle = vehicleSelect.value = chosen.vehicle;
            showTime(frameTimes.indexOf(arrivalFrame.time));
            drawTasks();
            byId("replay").scrollIntoView({block:"start"});
            slider.focus({preventScroll:true});
          });
          parts.push(jump, el("p", "First recorded frame at or after arrival at " + fmt(chosen.time, "s") + ".", "caption"));
        }
        const rows = c.entries.map((e) => {
          const tr = el("tr");
          [e.time, e.label, e.detail].forEach((v) => tr.append(el("td", v)));
          return tr;
        });
        const t = el("table");
        table(t, ["Time", "Event", "Detail"], rows);
        parts.push(t, el("p", c.note, "caption"));
      }
      box.replaceChildren(...parts);
    }
  }

  function drawPlans() {
    byId("plan-scope").textContent = data.planner.model + " · " + data.planner.scope;
    for (const role of ROLES) {
      const box = byId("plans-" + role);
      const p = data.runs[role].planner;
      const head = el("h3", TITLES[role]);
      if (!p) { box.replaceChildren(head, missing(data.runs[role].planner_note || "Queue planning is unavailable for this run.")); continue; }
      const n = p.offers;
      const caseCount = p.plans.length ? p.plans[0].cases.length : 0;
      const headers = ["Plan", "Cost (credits)"];
      for (let i = 0; i < caseCount; i += 1) headers.push("Case " + i + " on time");
      const rows = p.plans.map((plan) => {
        const tr = el("tr");
        tr.append(el("th", plan.title));
        cell(tr, plan.cost, null, "num");
        plan.cases.forEach((c) => cell(tr, c.on_time + " / " + n, null, "num"));
        return tr;
      });
      const t = el("table");
      table(t, headers, rows);
      const settings = Object.entries(p.settings).map(([k, v]) => k + " " + v).join(" · ");
      box.replaceChildren(head, el("div", null, "scroll"), el("p", n + " modelled requests · " + p.excluded + " excluded · default settings: " + settings, "caption"));
      box.children[1].append(t);
    }
  }

  // Identity and limits
  const ids = byId("identity-list");
  const pairs = [
    ["Source", data.pair.source],
    ["Pair", data.pair.pair_id],
    ["Experiment", data.pair.experiment_id],
    ["Request SHA-256", data.pair.request_fingerprint],
    ["Validation", data.pair.validation_standing],
  ];
  for (const role of ROLES) {
    const r = data.runs[role];
    pairs.push([TITLES[role] + " run", r.run_id + " · " + r.algorithm + " · seed " + r.random_seed]);
    pairs.push([TITLES[role] + " bundle SHA-256", r.fingerprint]);
  }
  pairs.push(["Export data SHA-256", data.integrity ? data.integrity.payload_sha256 : null]);
  for (const [k, v] of pairs) { ids.append(el("dt", k)); const dd = el("dd"); dd.append(v === null || v === undefined ? missing() : String(v)); ids.append(dd); }
  byId("limits").replaceChildren(el("li", data.pair.statement), ...data.limits.map((x) => el("li", x)));

  // Captured context
  if (data.selection.task) {
    for (const role of data.selection.task_roles) state.task[role] = data.selection.task;
  }
  slider.addEventListener("input", () => {
    pause();
    showTime(Number(slider.value));
  });
  vehicleSelect.addEventListener("change", () => { state.vehicle = vehicleSelect.value; drawFrames(); drawTasks(); });
  outcome.addEventListener("change", drawTasks);
  taskQuery.addEventListener("input", drawTasks);
  byId("clear-tasks").addEventListener("click", () => {
    outcome.value = taskQuery.value = state.vehicle = vehicleSelect.value = "";
    drawFrames();
    drawTasks();
  });
  showTime(Number(slider.value));
  drawTasks();
  drawPlans();
})();
