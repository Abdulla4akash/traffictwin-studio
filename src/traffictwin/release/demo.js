"use strict";
// The explorer uses fixed synthetic values and precomputed scenario schedules.
const byId = id => document.getElementById(id);
const {scenarios: [baseline, ...variations], signals} = JSON.parse(byId("payload").textContent);
const metrics = [
  ["task.completion.rate", "Task completion"],
  ["task.latency.p95_ms", "P95 task latency"],
  ["trip.duration.p95_s", "P95 trip time"],
  ["infra.queue_length.max", "Peak queue"]
];
const inputs = {
  "demand.multiplier": "Demand multiplier",
  "workload.birth_rate_multiplier": "Task arrival multiplier",
  "infrastructure.rsu_capacity_mode": "RSU capacity mode",
  "traffic.event_demand_multiplier": "Event demand multiplier",
  "traffic.event_type": "Event type",
  "traffic.duration_min": "Event duration (min)",
  "traffic.location": "Event location",
  "traffic.demand_profile": "Traffic profile",
  "preset_id": "Preset"
};
const descriptions = {
  stressed_demand: "More tasks arrive while roadside capacity is reduced.",
  under_offloading: "This example shifts the balance between computing in vehicles and offloading.",
  infrastructure_bottleneck: "Compare queue lengths when roadside processing capacity is limited.",
  mixed_fault: "Several pressures overlap. Compare the roadside queues and task completion.",
  partial_evidence: "This run lacks infrastructure, traffic and trip records. Missing measurements stay unavailable."
};
let current = variations[0];
const measures = new Map([["load", "RSU load"], ["speed", "Traffic speed"], ["queue", "Queue"]]);
const signalNames = [...measures.values()];
let signal = signalNames[0];
let times = [];

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function row(id, field, ...cells) {
  const tr = element("tr");
  const label = element("th", field);
  label.scope = "row";
  tr.append(label, ...cells.map(value => element("td", value)));
  byId(id).append(tr);
}
const metric = (scenario, key) => scenario.metrics.find(item => item.key === key);
function number(value, digits = 1) {
  if (value === 0) return "0";
  // Keep small measured changes distinguishable from an exact zero.
  if (Math.abs(value) < 0.5 * 10 ** -digits) return String(Number(value.toPrecision(3)));
  return value.toLocaleString("en-GB", {maximumFractionDigits: digits});
}
function format(item, delta = false) {
  const value = delta ? current.deltas[item?.key] : item?.value;
  if (!Number.isFinite(value)) return "Unavailable";
  const prefix = delta && value > 0 ? "+" : "";
  const ratio = ["fraction", "ratio"].includes(item.unit);
  if (ratio) return prefix + number(100 * value, delta ? 2 : 1) + (delta ? " pp" : "%");
  const unit = item.unit === "tasks" && Math.abs(value) === 1 ? "task" : item.unit;
  return prefix + number(value) + (!unit || unit === "count" ? "" : " " + unit);
}
function count(run) {
  const done = metric(run, "task.completed.count")?.value;
  const total = metric(run, "task.generated.count")?.value;
  return Number.isFinite(done) && Number.isFinite(total) ? done + " of " + total : "";
}
function showMetrics() {
  byId("metrics").replaceChildren();
  for (const [key, label] of metrics) {
    const item = metric(current, key);
    const value = format(item);
    const block = element("section", undefined, "stat");
    const ratio = key === "task.completion.rate";
    const reading = element("strong", value, value === "Unavailable" ? "unavailable" : "");
    const mode = ratio ? "tasks" : key === "task.latency.p95_ms" ? "latency" :
      key === "infra.queue_length.max" ? "peak" : null;
    if (mode && current.tasks.length && value !== "Unavailable") {
      const inspect = element("button", value);
      inspect.type = "button";
      inspect.setAttribute("aria-label", ratio ? "Inspect tasks behind " + value + " completion" :
        "Inspect " + label + " · " + value);
      inspect.setAttribute("aria-controls", "task-breakdown");
      inspect.addEventListener("click", () => openBreakdown(mode));
      reading.replaceChildren(inspect);
    }
    const before = element("p", "Baseline ");
    before.append(element("b", format(metric(baseline, key))));
    if (ratio) before.append(element("span", count(baseline), "count"));
    const change = format(item, true);
    const detail = change === "Unavailable" ? "No comparable value" : change;
    block.append(element("h3", label), reading,
      element("span", (ratio ? count(current) + " · " : "") + detail), before);
    byId("metrics").append(block);
  }
  byId("task-breakdown").hidden = true;
  byId("inspect-tasks").setAttribute("aria-expanded", "false");
  const incomplete = current.tasks.filter(t => t.card.outcome === "Incomplete").length;
  byId("inspect-tasks").textContent = incomplete ? "Inspect " + incomplete + " incomplete tasks" : "Inspect tasks";
  byId("inspect-tasks").disabled = !current.tasks.length;
  byId("warning").textContent = current.warnings.join(" ");
  byId("warning").hidden = current.warnings.length === 0;
  byId("data").replaceChildren();
  for (const item of baseline.metrics) {
    const other = metric(current, item.key);
    row("data", item.key, format(item), format(other), format(other, true));
  }
}

const inputValue = value => value == null ? "Not set" :
  (Number.isFinite(value) ? number(value, 5) : String(value).replaceAll("_", " "));
function showInputs() {
  byId("intro").textContent = descriptions[current.scenario_id];
  byId("inputs").replaceChildren();
  byId("all-changes").replaceChildren();
  for (const entry of current.changes) {
    row("all-changes", entry.path, inputValue(entry.baseline), inputValue(entry.variation));
  }
  const priority = Object.keys(inputs);
  const selected = priority.map(key => current.changes.find(e => e.path === key)).filter(Boolean);
  for (const item of selected.slice(0, 3)) {
    const group = element("div");
    group.append(element("dt", inputs[item.path]),
      element("dd", inputValue(item.baseline) + " → " + inputValue(item.variation)));
    byId("inputs").append(group);
  }
  byId("see-all").textContent = "Inspect all changes (" + current.changes.length + ") ↓";
  byId("sources").replaceChildren();
  for (const [key, label] of [
    ["run_id", "Run ID"], ["algorithm", "Profile"], ["random_seed", "Random seed"],
    ["validation", "Validation"], ["triggered_rules", "Rules triggered"],
    ["insufficient_rules", "Insufficient evidence"], ["fingerprint", "Bundle fingerprint"]
  ]) {
    const show = v => Array.isArray(v) ? (v.join(", ") || "None") : (v ?? "Unavailable");
    row("sources", label, show(baseline[key]), show(current[key]));
  }
}
function svg(tag, attrs, content) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  if (content !== undefined) node.textContent = content;
  return node;
}
// Evenly spaced axis values on a 1, 2, 2.5 or 5 step. The range always includes
// zero so equal vertical distances mean equal differences from zero.
function axisTicks(low, high, count = 4) {
  const span = Math.max(high - low, 1e-9);
  const raw = span / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(f => f * power).find(s => s >= raw - 1e-12);
  const first = Math.floor(low / step + 1e-9) * step;
  const ticks = [];
  for (let v = first; v < high + step - 1e-9; v += step) ticks.push(Number(v.toPrecision(12)));
  if (ticks.at(-1) < high) ticks.push(Number((ticks.at(-1) + step).toPrecision(12)));
  return ticks;
}
const units = {"RSU load": ["%", " pp"], "Traffic speed": [" m/s", " m/s"], "Queue": [" tasks", " tasks"]};
const axisUnit = {"RSU load": "%", "Traffic speed": "m/s", "Queue": "tasks"};
function reading(value) {
  if (!Number.isFinite(value)) return "No recorded sample";
  const unit = units[signal][0];
  return number(value, 2) + (unit === " tasks" && Math.abs(value) === 1 ? " task" : unit);
}
function difference(value) {
  if (Math.abs(value) < 1e-9) return "no difference";
  const unit = units[signal][1];
  return (value > 0 ? "+" : "−") + number(Math.abs(value), 2) +
    (unit === " tasks" && Math.abs(value) === 1 ? " task" : unit);
}
const finite = points => (points ?? []).some(([, value]) => Number.isFinite(value));
const sampleCount = points => (points ?? []).filter(([, value]) => Number.isFinite(value)).length;

// The chart draws only recorded samples. Lines join consecutive recorded
// samples of one run and break wherever a run has no sample. Pointer, touch and
// keyboard choices all snap to a recorded timestamp.
let plot = null;
const pad = {left: 44, right: 16, top: 18, bottom: 172};
function showChart() {
  const box = byId("chart");
  const runs = [["Baseline", baseline], [current.name, current]];
  const series = runs.map(([, run]) => run.traces[signal] ?? []);
  const absent = runs.filter((_, i) => !finite(series[i])).map(([name]) => name);
  const missing = absent.length > 0;
  byId("trace-body").hidden = missing;
  byId("missing").hidden = !missing;
  byId("series-name").textContent = current.name;
  for (const button of byId("signals").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.textContent === signal));
  }
  if (missing) {
    times = [];
    plot = null;
    box.replaceChildren();
    byId("axis").textContent = signals[signal] + " · elapsed time (s)";
    showFrame();
    byId("missing").textContent = "This comparison needs " + signal.toLowerCase() +
      " readings for both runs. " + (absent.length === 2 ? "Neither run has" :
        (absent[0] === "Baseline" ? "The baseline has no" : "The variation has no")) +
      " samples for this trace. Missing readings are not shown as zero.";
    return;
  }

  times = [...new Set(series.flat().filter(([, v]) => Number.isFinite(v)).map(([time]) => time))]
    .sort((a, b) => a - b);
  const slider = byId("sample");
  slider.max = times.length - 1;
  if (Number(slider.value) > times.length - 1) slider.value = times.length - 1;
  byId("axis").textContent = signals[signal] + " · elapsed time (s) · recorded samples: " +
    runs.map(([name], i) => name + " " + sampleCount(series[i])).join(", ");
  const width = box.clientWidth;
  plot = null;
  if (width) {
    const values = series.flat().map(([, v]) => v).filter(Number.isFinite);
    const top = Math.max(1, ...values);
    // Utilisation keeps its full 0–100% scale so variations stay comparable.
    const ticks = signal === "RSU load" && top <= 100 && Math.min(...values) >= 0 ?
      [0, 25, 50, 75, 100] : axisTicks(Math.min(0, ...values), top);
    const [low, high] = [ticks[0], ticks.at(-1)];
    const right = width - pad.right;
    const x = time => pad.left + (right - pad.left) * (time - times[0]) / (times.at(-1) - times[0] || 1);
    const y = value => pad.bottom - (pad.bottom - pad.top) * (value - low) / (high - low || 1);
    const chart = svg("svg", {role:"img", style:"touch-action:pan-y",
      "aria-label": signals[signal] + " for the baseline (dashed line, squares) and " + current.name +
        " (solid line, circles) at " + times.length + " recorded times. Use the slider below to step through samples."});
    for (const v of ticks) {
      chart.append(svg("line", {x1:pad.left, x2:right, y1:y(v), y2:y(v), class:"gridline",
        "stroke-width": v === 0 ? 1.25 : 1}));
      chart.append(svg("text", {x:pad.left - 8, y:y(v) + 4, "text-anchor":"end"}, number(v, 2)));
    }
    chart.append(svg("text", {x:pad.left - 8, y:8, "text-anchor":"end"}, axisUnit[signal]));
    const labels = svg("g", {"aria-hidden":"true"});
    const room = Math.max(1, Math.floor((right - pad.left) / 46));
    const stride = Math.max(1, Math.ceil(times.length / room));
    // Labels are placed by showSample from their glyph bounds, so the
    // anchor below is only the default before collision checks run.
    const tickLabels = times.map((time, i) => {
      const last = i === times.length - 1;
      const label = svg("text", {x:x(time), y:192, "text-anchor": last && times.length > 1 ? "end" : "middle"},
        number(time) + (last ? " s" : ""));
      if (last && times.length > 1) label.setAttribute("x", x(time) + 4);
      labels.append(label);
      return label;
    });
    chart.append(labels);
    const hover = svg("line", {y1:pad.top - 6, y2:pad.bottom, stroke:"currentColor",
      style:"stroke:var(--soft);stroke-dasharray:1 3", visibility:"hidden"});
    const guide = svg("line", {y1:pad.top - 6, y2:pad.bottom, class:"guide",
      style:"stroke:var(--ink);stroke-dasharray:none;opacity:.55"});
    // A transparent strip under the series catches pointer input between
    // samples and leaves each marker's own tooltip reachable.
    chart.append(svg("rect", {x:pad.left - 12, y:0, width:right - pad.left + 24, height:pad.bottom + 28,
      fill:"transparent"}), hover, guide);
    const marks = [];
    series.forEach((points, i) => {
      const colour = i ? "var(--var)" : "var(--base)";
      const recorded = new Map(points.filter(([, v]) => Number.isFinite(v)));
      let path = "";
      let drawing = false;
      for (const time of times) {
        const value = recorded.get(time);
        if (value === undefined) { drawing = false; continue; }
        path += (drawing ? "L" : "M") + x(time).toFixed(2) + " " + y(value).toFixed(2);
        drawing = true;
      }
      chart.append(svg("path", {d:path, fill:"none", stroke:colour, "stroke-width":i ? 2.25 : 2,
        "stroke-linejoin":"round", "stroke-dasharray":i ? "none" : "6 4"}));
      const name = runs[i][0];
      const byTime = new Map();
      for (const [t, v] of recorded) {
        const mark = i ? svg("circle", {cx:x(t), cy:y(v), r:3.25, fill:colour})
          : svg("rect", {x:x(t) - 3, y:y(v) - 3, width:6, height:6, fill:"var(--panel)",
            stroke:colour, "stroke-width":1.75});
        if (i) mark.setAttribute("stroke", "var(--panel)");
        mark.append(svg("title", {}, name + " · " + number(t) + " s · " + reading(v)));
        chart.append(mark);
        byTime.set(t, mark);
      }
      marks.push(byTime);
    });
    box.replaceChildren(chart);
    plot = {chart, x, y, guide, hover, marks, tickLabels, stride, width};
  }
  showSample();
}

// Conservative advance widths for the 12px chart font; Chrome's system-ui
// digits measure about 7.3px. Real measurements win when they are wider.
function labelWidth(label) {
  let estimate = 0;
  for (const ch of label.textContent) estimate += /[.,: ]/.test(ch) ? 3.8 : 7.6;
  if (/font-weight/.test(label.getAttribute("style") ?? "")) estimate *= 1.1;
  let measured = 0;
  try { measured = label.getComputedTextLength?.() || 0; } catch { measured = 0; }
  return Math.max(estimate, measured);
}

// Choose which time labels to show: the selected one always, then the two
// endpoints, then the evenly strided ones, skipping any whose glyph box
// (after anchoring and clamping inside the chart) would touch a shown one.
function placeLabels(items, index, stride, width) {
  const gap = 6;
  const boxes = items.map(({label, at, end}) => {
    const w = labelWidth(label);
    let anchor = end ? "end" : "middle";
    let left = end ? at + 4 - w : at - w / 2;
    if (!end && left < 0) { anchor = "start"; left = at; }
    else if (!end && left + w > width) { anchor = "end"; left = at - w; }
    label.setAttribute("x", end ? at + 4 : at);
    label.setAttribute("text-anchor", anchor);
    return [left, left + w];
  });
  const order = [index, 0, items.length - 1];
  for (let i = 0; i < items.length; i += stride) order.push(i);
  const shown = new Set();
  for (const i of order) {
    if (shown.has(i) || i < 0 || i >= items.length) continue;
    const [a, b] = boxes[i];
    if ([...shown].every(j => b + gap <= boxes[j][0] || boxes[j][1] + gap <= a)) shown.add(i);
  }
  return shown;
}

// Highlight the chosen sample, describe both runs at that timestamp, and move
// the replay to a vehicle frame with exactly the same time when one exists.
function showSample() {
  if (!times.length) return;
  const slider = byId("sample");
  const index = Math.min(Math.max(0, Number(slider.value)), times.length - 1);
  const chosen = times[index];
  const runs = [["Baseline", baseline], [current.name, current]];
  const values = runs.map(([, run]) => {
    const hit = (run.traces[signal] ?? []).find(([t, v]) => t === chosen && Number.isFinite(v));
    return hit ? hit[1] : undefined;
  });
  const both = values.every(Number.isFinite);
  const change = both ? difference(values[1] - values[0]) : "";
  const position = "sample " + (index + 1) + " of " + times.length;
  const output = byId("reading");
  output.replaceChildren(element("b", number(chosen) + " s · " + position));
  runs.forEach(([name], i) => output.append(element("span", name + " " + reading(values[i]) +
    (i && both ? " (" + change + " vs baseline)" : ""))));
  slider.setAttribute("aria-valuetext", number(chosen) + " seconds, " + position + ". " +
    runs.map(([name], i) => name + " " + reading(values[i])).join(". ") + (both ? ". " + change : "") + ".");
  if (plot) {
    const {x, guide, marks, tickLabels, stride, width} = plot;
    guide.setAttribute("x1", x(chosen));
    guide.setAttribute("x2", x(chosen));
    tickLabels.forEach((label, i) => {
      if (i === index) label.setAttribute("style", "fill:var(--ink);font-weight:650");
      else label.removeAttribute("style");
    });
    const shown = placeLabels(tickLabels.map((label, i) => ({label, at:x(times[i]),
      end:i === times.length - 1 && times.length > 1})), index, stride, width);
    tickLabels.forEach((label, i) => label.setAttribute("visibility", shown.has(i) ? "visible" : "hidden"));
    marks.forEach((byTime, i) => {
      for (const [t, mark] of byTime) {
        const on = t === chosen;
        if (i) mark.setAttribute("r", on ? 5.5 : 3.25);
        else {
          const half = on ? 5 : 3;
          mark.setAttribute("x", x(t) - half);
          mark.setAttribute("y", Number(mark.getAttribute("y")) + Number(mark.getAttribute("height")) / 2 - half);
          mark.setAttribute("width", 2 * half);
          mark.setAttribute("height", 2 * half);
        }
      }
    });
  }
  const frame = current.frames.findIndex(f => f.time === chosen);
  if (frame >= 0) frameSlider.value = frame;
  showFrame();
}

function nearestSample(event) {
  if (!plot || !times.length) return -1;
  const rect = plot.chart.getBoundingClientRect();
  const width = byId("chart").clientWidth || rect.width;
  const px = (event.clientX - rect.left) * (rect.width ? width / rect.width : 1);
  let best = 0;
  times.forEach((time, i) => {
    if (Math.abs(plot.x(time) - px) < Math.abs(plot.x(times[best]) - px)) best = i;
  });
  return best;
}
function chooseSample(index) {
  if (index < 0) return;
  const slider = byId("sample");
  if (Number(slider.value) === index) return;
  slider.value = index;
  showSample();
}
function previewSample(index) {
  if (!plot) return;
  const visible = index >= 0 && index !== Number(byId("sample").value);
  plot.hover.setAttribute("visibility", visible ? "visible" : "hidden");
  if (visible) {
    plot.hover.setAttribute("x1", plot.x(times[index]));
    plot.hover.setAttribute("x2", plot.x(times[index]));
  }
}

// The explorer and the workbench share recorded positions and precomputed event counts.
// Keep the chart in sync by matching timestamps, never by estimating a missing position.
let timer = null;
let bounds;
let pairedBounds;
let paired = false;
let peakIndex = -1;

function positionBounds(records) {
  return ["x", "y"].map(axis => {
    const values = records.map(v => v[axis]);
    return [Math.min(...values), Math.max(...values)];
  });
}

function setPaired(enabled) {
  paired = enabled && !!current.frames.length && !!baseline.frames.length;
  byId("replay-both").setAttribute("aria-pressed", String(paired));
  byId("replay-grid").classList.toggle("paired", paired);
  byId("base-recording").hidden = byId("pair-controls").hidden = byId("variation-title").hidden = !paired;
}
let firstIncident;
const frameSlider = byId("frame");
const frameIndex = () => Number(frameSlider.value);
function pause() {
  clearInterval(timer);
  timer = null;
  byId("play").textContent = frameIndex() === current.frames.length - 1 ? "Restart" : "Play";
}

function setFrame(index) {
  frameSlider.value = index;
  const point = current.frames[frameIndex()];
  const sample = times.indexOf(point.time);
  if (sample >= 0) {
    byId("sample").value = sample;
    showSample();
  } else {
    showFrame();
  }
}

function prepareReplay() {
  pause();
  const frames = current.frames;
  setPaired(false);
  taskPin = null;
  frameSlider.value = 0;
  taskFilter.replaceChildren(new Option("All outcomes", ""),
    ...[...new Set(current.tasks.map(t => t.card.outcome))].map(value => new Option(value, value)));
  prepareTasks();
  byId("replay").hidden = false;
  byId("run-name").textContent = current.name;
  byId("missing-replay").hidden = frames.length > 0;
  byId("share-replay").hidden = !frames.length;
  byId("player").hidden = !frames.length;
  if (!frames.length) {
    drawTask(taskList[0]);
    return;
  }
  frameSlider.max = frames.length - 1;
  const vehicles = frames.flatMap(f => f.vehicles);
  const selected = byId("vehicle");
  const keep = selected.value;
  const ids = [...new Set(vehicles.map(v => v.id))].sort();
  selected.replaceChildren(...ids.map(id => new Option(id, id)));
  if (ids.includes(keep)) selected.value = keep;
  const baseVehicles = baseline.frames.flatMap(f => f.vehicles);
  const baseIds = [...new Set(baseVehicles.map(v => v.id))].sort();
  byId("baseline-vehicle").replaceChildren(...baseIds.map(id => new Option(id, id)));
  byId("replay-both").hidden = !baseIds.length;
  byId("variation-title").textContent = current.name;
  bounds = positionBounds(vehicles);
  pairedBounds = positionBounds([...vehicles, ...baseVehicles]);
  // The queue trace is scoped to rsu-1. Pick the first exact frame at its maximum.
  const queue = (current.traces.Queue ?? []).filter(([, q]) => Number.isFinite(q));
  const peak = Math.max(...queue.map(([, q]) => q));
  const firstPeak = queue.find(([, q]) => q === peak);
  peakIndex = frames.findIndex(f => f.time === firstPeak?.[0]);
  byId("peak-queue").hidden = peakIndex < 0;
  firstIncident = frames.findIndex(f => f.incidents.length);
  byId("incident").hidden = firstIncident < 0;
  byId("end-time").textContent = number(frames.at(-1).time) + " s";
  byId("play").disabled = frames.length < 2;
}

function showFrame() {
  if (!current.frames.length) return;
  const i = frameIndex();
  const frame = current.frames[i];
  const selected = byId("vehicle").value;
  if (taskPin && (taskPin.time !== frame.time || taskPin.task.vehicle !== selected)) taskPin = null;
  drawTask(taskPin?.task ?? taskList.findLast(t => t.vehicle === selected && t.time <= frame.time));
  byId("previous").disabled = i === 0;
  byId("next").disabled = i === current.frames.length - 1;
  if (byId("next").disabled || timer === null) pause();
  byId("at-time").textContent = number(frame.time) + " s";
  const frames = current.frames.length;
  frameSlider.setAttribute("aria-valuetext", number(frame.time) + " seconds, frame " + (i + 1) +
    " of " + frames + (frame.incidents.length ? ", incident active" : ""));
  byId("incident-name").textContent = (frame.incidents.length ?
    "Active incident · " + frame.incidents.join(", ").replaceAll("_", " ") :
    number(frame.vehicles.length) + " recorded vehicle positions") + " · frame " + (i + 1) + " of " + frames;
  byId("incident-name").classList.toggle("active", frame.incidents.length > 0);
  const baselineFrame = baseline.frames.find(f => f.time === frame.time);
  byId("window-time").textContent = "Task events · " + number(Math.max(0, frame.time - 60)) + "–" + number(frame.time) + " s";
  byId("event-counts").replaceChildren();
  for (const [name, f] of [["Baseline", baselineFrame], [current.name, frame]]) {
    row("event-counts", name, f?.arrivals ?? "—", f?.completions ?? "—");
  }
  drawPositions(current, frame, byId("vehicle"));
  if (paired) {
    byId("baseline-incident").textContent = !baselineFrame ? "No recorded frame at " + number(frame.time) + " s" :
      (baselineFrame.incidents.length ? "Active incident · " + baselineFrame.incidents.join(", ").replaceAll("_", " ") :
        baselineFrame.vehicles.length + " recorded vehicle positions") + " · " + number(frame.time) + " s";
    if (baselineFrame) {
      drawPositions(baseline, baselineFrame, byId("baseline-vehicle"));
    } else {
      byId("baseline-plane").replaceChildren();
      byId("baseline-detail").textContent = "No position is inferred between samples.";
    }
  }
}

function drawPositions(run, frame, selector) {
  const isBase = run === baseline;
  const i = run.frames.indexOf(frame);
  const frames = run.frames.length;
  const selected = selector.value;
  const vehicle = frame.vehicles.find(v => v.id === selected);
  const speed = Number.isFinite(vehicle?.speed) ? number(vehicle.speed, 3) + " m/s" : "Speed unavailable";
  const seen = run.frames.filter(f => f.vehicles.some(v => v.id === selected)).length;
  const coverage = "recorded in " + seen + " of " + frames + " frames";
  byId(isBase ? "baseline-detail" : "vehicle-detail").textContent = vehicle ?
    [selected + " at " + number(frame.time) + " s", "x " + number(vehicle.x, 3), "y " + number(vehicle.y, 3),
      speed, vehicle.lane ?? "Lane unavailable", coverage].join("  ·  ") :
    selected + " has no recorded position at " + number(frame.time) + " s · " + coverage + ".";
  const box = byId(isBase ? "baseline-plane" : "plane");
  const w = box.clientWidth;
  if (!w) return;
  const [[left, right], [bottom, top]] = paired ? pairedBounds : bounds;
  const x = value => 52 + (w - 72) * (value - left) / (right - left || 1);
  const y = value => 156 - 140 * (value - bottom) / (top - bottom || 1);
  const scene = svg("svg", {role:"img", "aria-label":run.name + " · " + frame.vehicles.length +
    " recorded positions at " + number(frame.time) + " seconds" + (vehicle ? ". " + selected +
      " is highlighted with its other recorded positions as hollow dots" : "") +
    ". Use Follow vehicle for individual readings."});
  // Neutral marks use the panel's text colour so they read on light or dark panels.
  const grid = {stroke:"currentColor", opacity:.22, "stroke-width":1};
  const divisions = w < 340 ? 2 : 4;
  for (let tick = 0; tick <= divisions; tick++) {
    const v = left + tick * (right - left) / divisions;
    scene.append(svg("line", {x1:x(v), x2:x(v), y1:10, y2:162, ...grid}));
    scene.append(svg("text", {x:x(v), y:182, "text-anchor":"middle"}, number(v, 2)));
  }
  for (const v of top === bottom ? [bottom] : [bottom, (bottom + top) / 2, top]) {
    scene.append(svg("line", {x1:44, x2:w - 12, y1:y(v), y2:y(v), ...grid}));
    scene.append(svg("text", {x:40, y:y(v) + 4, "text-anchor":"end"}, number(v, 2)));
  }
  scene.append(svg("text", {x:w - 12, y:196, "text-anchor":"end"}, "x (synthetic units)"));
  scene.append(svg("text", {x:40, y:196, "text-anchor":"end"}, "y"));
  // The followed vehicle's other recorded positions are separate hollow dots.
  // Nothing is drawn between samples, so no route or in-between position is implied.
  for (const [n, other] of run.frames.entries()) {
    const point = n === i ? null : other.vehicles.find(v => v.id === selected);
    if (point) scene.append(svg("circle", {cx:x(point.x), cy:y(point.y), r:2.5, fill:"none",
      stroke:"var(--accent)", "stroke-width":1.25, opacity:.7}));
  }
  for (const v of frame.vehicles) {
    if (v.id === selected) continue;
    const marker = svg("circle", {cx:x(v.x), cy:y(v.y), r:4, fill:"currentColor", opacity:.62});
    marker.append(svg("title", {}, "Follow " + v.id + " · x " + number(v.x, 3) + " · y " + number(v.y, 3)));
    scene.append(marker);
  }
  if (vehicle) {
    const marker = svg("g", {transform:"translate(" + x(vehicle.x) + " " + y(vehicle.y) + ")"});
    marker.append(svg("title", {}, selected + " · " + number(frame.time) + " s · x " +
      number(vehicle.x, 3) + " · y " + number(vehicle.y, 3)));
    marker.append(svg("circle", {r:9.5, fill:"none", stroke:"currentColor", "stroke-width":1.5}));
    marker.append(svg("circle", {r:5.5, fill:"var(--accent)", stroke:"currentColor", "stroke-width":1}));
    scene.append(marker);
  }
  // Neighbouring tap targets can touch on narrow screens. Pick the closest centre.
  scene.addEventListener("click", event => {
    const rect = scene.getBoundingClientRect();
    const scale = rect.width ? w / rect.width : 1;
    let closest;
    let limit = 18;
    for (const v of frame.vehicles) {
      const distance = Math.hypot((event.clientX - rect.left) * scale - x(v.x), event.clientY - rect.top - y(v.y));
      if (distance < limit) { closest = v; limit = distance; }
    }
    if (closest) {
      pause();
      selector.value = closest.id;
      showFrame();
    }
  });
  box.replaceChildren(scene);
}
byId("replay-both").addEventListener("click", () => { pause(); setPaired(!paired); showFrame(); });
byId("baseline-vehicle").addEventListener("change", () => { pause(); showFrame(); });
byId("peak-queue").addEventListener("click", () => {
  if (peakIndex < 0) return;
  pause();
  signal = "Queue";
  showChart();
  setFrame(peakIndex);
});
byId("vehicle").addEventListener("change", showFrame);
frameSlider.addEventListener("input", () => { pause(); setFrame(frameIndex()); });
byId("play").addEventListener("click", () => {
  if (timer !== null) { pause(); return; }
  if (frameIndex() === current.frames.length - 1) setFrame(0);
  byId("play").textContent = "Pause";
  timer = setInterval(() => setFrame(frameIndex() + 1), 1200);
});
byId("previous").addEventListener("click", () => { pause(); setFrame(frameIndex() - 1); });
byId("next").addEventListener("click", () => { pause(); setFrame(frameIndex() + 1); });
byId("incident").addEventListener("click", () => { pause(); setFrame(firstIncident); });
document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") pause(); });

// Cards are built by the same Python service as the full app. Selecting a task
// moves the replay to a recorded frame, never a made-up position at task time.
const taskChoice = byId("task-choice");
const taskFilter = byId("task-outcome");
let taskList = [];
let taskPin = null;
function prepareTasks() {
  taskList = current.tasks.filter(t => !taskFilter.value || t.card.outcome === taskFilter.value);
  const prompt = new Option("Choose a task", "");
  prompt.disabled = true;
  taskChoice.replaceChildren(prompt, ...taskList.map(t =>
    new Option(t.vehicle + " · " + number(t.time, 3) + " s · " + t.card.outcome, t.id)));
}
function drawTask(task) {
  const i = taskList.indexOf(task);
  const ctx = byId("task-context");
  const history = byId("task-history");
  const time = current.frames[frameIndex()]?.time;
  taskChoice.value = task?.id ?? "";
  const modeled = task && current.planner?.offers.some(o => o.task === task.id);
  byId("task-plan").hidden = !modeled;
  if (current.planner) {
    if (modeled) planTask.value = task.id;
    drawPlan();
  }
  byId("task-back").disabled = i <= 0;
  byId("task-next").disabled = i + 1 >= taskList.length;
  byId("share-task").disabled = !task;
  if (!task) {
    history.replaceChildren();
    ctx.textContent = current.name + " · No matching arrival yet for " + byId("vehicle").value +
      ". Choose a task from the full run or advance the replay.";
    return;
  }
  ctx.textContent = current.name + " · " + (i + 1) + " of " + taskList.length +
    " matching tasks · " + (time === undefined ? "Vehicle samples unavailable" :
      "Vehicle frame at " + number(time, 3) + " s");
  renderTaskRecord(history, task);
}

function renderTaskRecord(history, task) {
  history.dataset.outcome = task.card.outcome;
  const header = element("div");
  header.append(element("strong", task.card.title), element("span", task.card.outcome));
  const list = element("ol");
  for (const item of task.card.entries) {
    const li = element("li", undefined, "tt-" + item.kind);
    li.append(element("span", item.time), element("strong", item.label), element("span", item.detail));
    list.append(li);
  }
  history.replaceChildren(header, list, element("p", task.card.note));
}
function selectTask(task) {
  pause();
  const index = current.frames.findIndex(f => f.time >= task.time && f.vehicles.some(v => v.id === task.vehicle));
  if (index < 0) {
    drawTask(task);
    return;
  }
  byId("vehicle").value = task.vehicle;
  taskPin = {task, time:current.frames[index].time};
  setFrame(index);
}
taskFilter.addEventListener("change", () => {
  prepareTasks();
  selectTask(taskList[0]);
});
taskChoice.addEventListener("change", () => selectTask(taskList[taskChoice.selectedIndex - 1]));
byId("task-back").addEventListener("click", () => selectTask(taskList[taskChoice.selectedIndex - 2]));
byId("task-next").addEventListener("click", () => selectTask(taskList[taskChoice.selectedIndex]));

// The drill-down uses the original task cards, including incomplete and untimed
// records. The source selector is independent of the main variation selection.
const breakdownRun = byId("breakdown-run");
const breakdownOutcome = byId("breakdown-outcome");
const breakdownVehicle = byId("breakdown-vehicle");
const breakdownTask = byId("breakdown-task");
const reviewedRun = () => breakdownRun.value === "base" ? baseline : current;
let records = [];

const breakdownMode = byId("breakdown-mode");
const percentile = byId("breakdown-p");
const latencyGroup = byId("latency-group");
const peakSample = byId("peak-sample");
const peakWindow = byId("peak-window");
const peakButton = byId("open-peak");
let peaks = [];
let peakFrame = -1;

function openBreakdown(mode = "tasks") {
  pause();
  breakdownMode.replaceChildren(new Option("Task completion", "tasks"),
    new Option("Task latency", "latency"), new Option("Peak queue", "peak"));
  breakdownMode.value = mode;
  percentile.replaceChildren(new Option("P95", "95"), new Option("P99", "99"));
  latencyGroup.replaceChildren(new Option("Contributors", "contributors"),
    new Option("All timed tasks", "all"));
  peakWindow.replaceChildren(...[30, 15, 60, 120].map(n => new Option("±" + n + " s", n)));
  breakdownRun.replaceChildren(new Option(current.name, "variation"), new Option("Baseline", "base"));
  byId("task-breakdown").hidden = false;
  byId("inspect-tasks").setAttribute("aria-expanded", "true");
  chooseRun();
  byId("breakdown-count").focus({preventScroll:true});
  byId("task-breakdown").scrollIntoView({block:"nearest"});
}
function closeBreakdown() {
  byId("task-breakdown").hidden = true;
  byId("inspect-tasks").setAttribute("aria-expanded", "false");
  byId("inspect-tasks").focus();
}
function chooseRun() {
  const run = reviewedRun();
  const mode = breakdownMode.value;
  byId("outcome-filter").hidden = byId("vehicle-filter").hidden = mode !== "tasks";
  byId("percentile-filter").hidden = byId("latency-filter").hidden = mode !== "latency";
  byId("peak-filter").hidden = byId("window-filter").hidden = mode !== "peak";
  peaks = (run.investigation?.peaks ?? []).flatMap(row =>
    row.times.map(time => ({rsu:row.rsu, time, maximum:row.maximum, ties:row.times.length})));
  peaks.sort((a,b) => b.maximum - a.maximum || a.time - b.time || a.rsu.localeCompare(b.rsu));
  peakSample.replaceChildren(...peaks.map((sample,i) =>
    new Option(sample.rsu + " · " + number(sample.time,3) + " s · " + sample.maximum + " waiting", i)));
  peakSample.disabled = peakWindow.disabled = !peaks.length;
  const outcomes = new Map();
  for (const task of run.tasks) {
    const key = task.card.outcome;
    outcomes.set(key, (outcomes.get(key) ?? 0) + 1);
  }
  const incomplete = outcomes.get("Incomplete") ?? 0;
  byId("breakdown-count").textContent = run.name + " · " + count(run) + " completed · " + incomplete + " incomplete";
  breakdownOutcome.replaceChildren(new Option("All outcomes (" + run.tasks.length + ")", ""),
    ...[...outcomes].map(([outcome,n]) => new Option(outcome + " (" + n + ")", outcome)));
  if (incomplete) breakdownOutcome.value = "Incomplete";
  breakdownVehicle.replaceChildren(new Option("All vehicles", ""),
    ...[...new Set(run.tasks.map(t => t.vehicle))].sort().map(id => new Option(id, id)));
  filterRecords();
}
function latencyRecords(run, context) {
  const data = run.investigation;
  const p = data?.percentiles[percentile.value];
  if (!p) {
    context.textContent = "This run has no supported latency percentile.";
    return [];
  }
  const low = data.timed[p.lower], high = data.timed[p.upper];
  const calculation = p.lower === p.upper ?
    "The percentile lands on rank " + (p.lower + 1) + "." :
    "The two neighbouring observations contribute " + (100 - p.upper_percent) + "% of " +
    number(low.ms, 3) + " ms and " + p.upper_percent + "% of " + number(high.ms, 3) + " ms.";
  context.textContent = "P" + percentile.value + " · " + number(p.value, 3) + " ms · " +
    data.timed.length + " timed tasks of " + run.tasks.length + ". " + calculation;
  const selected = latencyGroup.value === "all" ? data.timed.slice().reverse() :
    data.timed.slice(p.lower, p.upper + 1);
  return selected.map(row => run.tasks.find(t => t.id === row.task)).filter(Boolean);
}
function nearbyRecords(run, context) {
  const peak = peaks[peakSample.selectedIndex];
  if (!peak) {
    context.textContent = "No recorded roadside queue samples are available for this run.";
    return [];
  }
  const radius = Number(peakWindow.value);
  peakFrame = current.frames.findIndex(f => f.time === peak.time &&
    baseline.frames.some(b => b.time === peak.time));
  if (peakFrame >= 0) {
    peakButton.hidden = false;
    peakButton.textContent = "Replay both at " + number(peak.time,3) + " s";
  }
  const matches = run.tasks.filter(t => run.investigation.targets[t.id] === peak.rsu &&
    Math.abs(t.time - peak.time) <= radius);
  context.textContent = peak.rsu + " · " + peak.maximum + " waiting at " + number(peak.time,3) +
    " s · " + (peak.ties === 1 ? "one peak sample" : peak.ties + " tied peak samples") +
    ". " + matches.length + " nearby requests targeted this unit. " +
    "Arrival times alone cannot identify which requests were waiting.";
  return matches;
}
function filterRecords() {
  const run = reviewedRun();
  const context = byId("measurement-context");
  peakFrame = -1;
  peakButton.hidden = true;
  context.hidden = breakdownMode.value === "tasks";
  const latencies = new Map();
  if (breakdownMode.value === "latency") {
    records = latencyRecords(run, context);
    for (const entry of run.investigation?.timed ?? []) latencies.set(entry.task, entry.ms);
  } else if (breakdownMode.value === "peak") {
    records = nearbyRecords(run, context);
  } else {
    context.textContent = "";
    records = run.tasks.filter(t =>
      (!breakdownOutcome.value || t.card.outcome === breakdownOutcome.value) &&
      (!breakdownVehicle.value || t.vehicle === breakdownVehicle.value));
  }
  breakdownTask.replaceChildren(...records.map(t =>
    new Option((latencies.has(t.id) ? number(latencies.get(t.id),3) + " ms · " : "") +
      t.id + " · " + number(t.time, 3) + " s · " + t.vehicle, t.id)));
  breakdownTask.disabled = records.length === 0;
  showRecord();
}
function correspondingFrame(task) {
  return current.frames.findIndex(f => f.time >= task.time &&
    reviewedRun().frames.some(point => point.time === f.time && point.vehicles.some(v => v.id === task.vehicle)) &&
    baseline.frames.some(point => point.time === f.time));
}
function showRecord() {
  const task = records[breakdownTask.selectedIndex];
  const history = byId("breakdown-history");
  const status = byId("breakdown-status");
  const open = byId("open-pair");
  byId("open-task").hidden = !task || reviewedRun() === baseline;
  const index = task ? correspondingFrame(task) : -1;
  open.hidden = index < 0;
  history.hidden = !task;
  if (!task) {
    history.replaceChildren();
    status.textContent = breakdownMode.value === "tasks" ?
      "No matching requests. Choose another outcome or vehicle." :
      "No matching task records for this selection.";
    return;
  }
  status.textContent = "Record " + (breakdownTask.selectedIndex + 1) + " of " + records.length +
    " · Arrival " + number(task.time, 3) + " s" +
    (index < 0 ? " · No matching pair of recorded vehicle frames." : "");
  if (index >= 0) open.textContent = "Replay both at " + number(current.frames[index].time, 3) + " s";
  renderTaskRecord(history, task);
}
function visitRecord(both) {
  const task = records[breakdownTask.selectedIndex];
  if (!task) return;
  pause();
  if (both) {
    const index = correspondingFrame(task);
    if (index < 0) return;
    setPaired(true);
    if (reviewedRun() === baseline) {
      byId("baseline-vehicle").value = task.vehicle;
    } else {
      taskFilter.value = "";
      prepareTasks();
      byId("vehicle").value = task.vehicle;
      taskPin = {task, time:current.frames[index].time};
    }
    setFrame(index);
  } else {
    if (reviewedRun() !== current) return;
    taskFilter.value = breakdownMode.value === "tasks" ? breakdownOutcome.value : "";
    prepareTasks();
    selectTask(task);
  }
  const panel = byId(both ? "replay" : "task");
  panel.focus({preventScroll:true});
  panel.scrollIntoView({block:"start"});
}
byId("inspect-tasks").addEventListener("click", () => {
  if (byId("task-breakdown").hidden) openBreakdown();
  else closeBreakdown();
});
byId("close-breakdown").addEventListener("click", closeBreakdown);
breakdownRun.addEventListener("change", chooseRun);
breakdownMode.addEventListener("change", chooseRun);
for (const control of [percentile, latencyGroup, peakSample, peakWindow]) {
  control.addEventListener("change", filterRecords);
}
peakButton.addEventListener("click", () => {
  if (peakFrame < 0 || peakButton.hidden) return;
  pause();
  setPaired(true);
  taskFilter.value = "";
  taskPin = null;
  prepareTasks();
  setFrame(peakFrame);
  byId("replay").focus({preventScroll:true});
  byId("replay").scrollIntoView({block:"start"});
});
breakdownOutcome.addEventListener("change", filterRecords);
breakdownVehicle.addEventListener("change", filterRecords);
breakdownTask.addEventListener("change", showRecord);
byId("open-task").addEventListener("click", () => visitRecord(false));
byId("open-pair").addEventListener("click", () => visitRecord(true));

// All schedules and case counts come from the Python queue model. The two
// sliders filter the fixed menu. Changing a budget never changes a schedule.
const planChoice = byId("plan-choice");
const planCase = byId("plan-case");
const planTask = byId("plan-task");
const budget = byId("budget");
const target = byId("target");
const maxCredits = model => Math.max(20, ...model.plans.map(p => p.cost));
const stageNames = ["Upload", "Wait", "Compute", "Return"];
function preparePlans() {
  const model = current.planner;
  byId("plan-body").hidden = !model;
  byId("share-plan").hidden = !model;
  if (!model) {
    byId("plan-context").textContent = "This example lacks the exact roadside targets needed to compare queues. Try Stressed demand.";
    return;
  }
  const {plans, settings, offers, excluded} = model;
  budget.max = maxCredits(model);
  budget.value = settings.budget;
  target.value = settings.target_percent;
  byId("plan-context").textContent = current.name + " · " + offers.length +
    (offers.length === 1 ? " infrastructure request" : " infrastructure requests") +
    ", " + excluded + " other tasks excluded. This stress test divides arrival gaps by " +
    settings.pace + ". Deadlines stay fixed. The queues start empty.";
  byId("plan-scope").textContent = model.scope;
  byId("plan-settings").textContent = "Each RSU processes " + settings.server_mcycles_s +
    " million cycles/s in upload order, with " + settings.waiting_spaces +
    " waiting spaces. Uploads run at " + settings.uplink_mbps + " Mbit/s and returns take " +
    settings.return_ms + " ms. An upgrade adds the original speed for " + settings.block_cost +
    " credits per RSU. For " + settings.local_cost + " credits, vehicles can process requests locally at " +
    settings.vehicle_mcycles_s + " million cycles/s if their nominal local queue and workload fit the deadline.";
  planChoice.replaceChildren(...plans.slice(1).map((p, i) => new Option(p.title, i + 1)));
  planChoice.value = "2";
  planCase.replaceChildren(...plans[0].cases.map((_, i) => new Option(i ? "Variation " + i : "Nominal", i)));
  planTask.replaceChildren(...offers.map(o => new Option(
    o.vehicle + " · " + number(o.arrival_s, 3) + " s · " + o.target, o.task)));
  const saved = plans[2].cases[0].events.findIndex((e, i) =>
    e.status === "On time" && plans[0].cases[0].events[i].status !== "On time");
  planTask.selectedIndex = Math.max(0, saved);
  drawPlan();
}

function drawAllocationSearch(total, within, meets) {
  const rows = current.investigation?.allocations ?? [];
  byId("allocation-comparison").hidden = !rows.length;
  if (!rows.length) return;
  const ranked = rows.filter(within);
  const targetMet = ranked.some(meets);
  ranked.sort((a,b) => Number(meets(b)) - Number(meets(a)) ||
    (meets(a) ? a.cost - b.cost : 0) || b.minimum - a.minimum ||
    b.cases[0] - a.cases[0] || a.cost - b.cost);
  const chosen = ranked[0];
  const units = Object.keys(chosen.allocation).sort();
  const ties = ranked.filter(r => r.minimum === chosen.minimum && r.cost === chosen.cost &&
    r.cases[0] === chosen.cases[0]).length;
  byId("allocation-best").textContent = (targetMet ? "Cheapest qualifying split" :
    "Target out of reach. Strongest affordable split") + " · " +
    units.map(unit => unit + " +" + chosen.allocation[unit]).join(", ") + " · " +
    chosen.cost + " credits · " + ranked.length + " of " + rows.length + " splits affordable" +
    (ties > 1 ? " · " + ties + " tied for first" : "");
  const head = element("thead");
  const labels = element("tr");
  for (const name of [...units, "Cost", "Nominal", "Lowest of five", "Target"]) {
    const th = element("th", name);
    th.scope = "col";
    labels.append(th);
  }
  head.append(labels);
  const body = element("tbody");
  for (const plan of ranked) {
    const tr = element("tr");
    for (const value of [...units.map(id => "+" + plan.allocation[id]), plan.cost,
         plan.cases[0] + " / " + total, plan.minimum + " / " + total, meets(plan) ? "Met" : "Missed"]) {
      tr.append(element("td", value));
    }
    body.append(tr);
  }
  byId("allocation-table").replaceChildren(head,body);
}

// Precomputed by the same queue model, with one row per exact spacing.
function drawPaces(model, selected, within) {
  const rows = model.paces ?? [];
  const panel = byId("pace-study");
  panel.hidden = !rows.length;
  byId("pace-unavailable").hidden = !!rows.length;
  if (!rows.length) {
    byId("pace-rows").replaceChildren();
    return;
  }
  const total = model.offers.length;
  const required = Math.ceil(Number(target.value) * total / 100);
  const lowest = (point, plan) => Math.min(...point.on_time[plan]);
  function outcome(plan) {
    const passing = rows.filter(point => lowest(point, plan) >= required);
    const firstMiss = rows.find(point => lowest(point, plan) < required);
    if (!passing.length) return "no tested pace met the target";
    const best = passing.at(-1).pace;
    if (!firstMiss) return "met the target at every tested pace through " + best + "×";
    return "fastest passing pace " + best + "× · first miss " + firstMiss.pace + "×" +
      (firstMiss.pace < best ? " · a faster pace passed again" : "");
  }
  byId("pace-verdict").textContent = selected.title + " · " + outcome(planChoice.value) +
    (within(selected) ? "" : " · over budget") + ".";
  byId("pace-reference").textContent = "Unchanged reference · " + outcome(0) + ".";
  byId("pace-target").textContent = "At least " + required + " of " + total +
    " requests must finish on time in each of five cases for the " + target.value +
    "% target. Counts include rejected requests in the total.";
  byId("pace-case").textContent = planCase.selectedIndex ? "Variation " + planCase.value : "Nominal";
  byId("pace-rows").replaceChildren();
  for (const point of rows) {
    const alternative = lowest(point, planChoice.value);
    row("pace-rows", point.pace + "×" + (point.pace === model.settings.pace ? " · current" : ""),
      lowest(point, 0), point.on_time[planChoice.value][planCase.value], alternative,
      alternative >= required ? "Met" : "Missed");
  }
}

function drawPlan() {
  if (!current.planner) return;
  const {plans, offers} = current.planner;
  const total = offers.length;
  const within = p => p.cost <= Number(budget.value);
  const meets = p => p.minimum * 100 >= Number(target.value) * total;
  byId("budget-label").textContent = budget.value + " credits";
  byId("target-label").textContent = target.value + "%";
  budget.setAttribute("aria-valuetext", budget.value + " credits");
  target.setAttribute("aria-valuetext", target.value + "%");
  drawAllocationSearch(total, within, meets);
  const shortlist = plans.filter(p => within(p) && meets(p));
  const cost = Math.min(...shortlist.map(p => p.cost));
  const best = byId("plan-best");
  if (shortlist.length) {
    best.replaceChildren(element("strong", "Lowest qualifying cost · " + cost + " credits"),
      element("span", shortlist.filter(p => p.cost === cost).map(p => p.title).join(" · ")));
    const first = plans.findIndex(p => p.cost === cost && meets(p));
    if (first > 0 && (plans[planChoice.value].cost !== cost || !meets(plans[planChoice.value]))) {
      const button = element("button", "Inspect lowest-cost plan");
      button.type = "button";
      button.addEventListener("click", () => {
        pause();
        planChoice.value = first;
        drawPlan();
        planChoice.focus();
      });
      best.append(button);
    }
  } else {
    best.textContent = "No tested plan meets the target in every case within this budget.";
  }
  const fraction = n => n + " / " + total;
  byId("plan-costs").replaceChildren();
  for (const p of plans) {
    row("plan-costs", p.title, p.cost, fraction(p.cases[0].on_time), fraction(p.minimum),
      within(p) ? "Yes" : "No", meets(p) ? "Yes" : "No");
  }
  const selected = plans[planChoice.value];
  drawPaces(current.planner, selected, within);
  const ref = plans[0].cases[planCase.value];
  const trial = selected.cases[planCase.value];
  function stat(title, value) {
    const item = element("span", title);
    item.append(element("strong", value));
    return item;
  }
  byId("plan-results").replaceChildren(
    stat("Reference on time", fraction(ref.on_time)), stat("Alternative on time", fraction(trial.on_time)),
    stat("Plan cost", selected.cost + " credits"));
  byId("plan-effect").textContent = [
    within(selected) ? "Within budget" : "Over budget",
    meets(selected) ? "Meets target in every case" : "Below target in at least one case",
    "Newly on time " + trial.gained, "No longer on time " + trial.lost, "Rejected by alternative " + trial.rejected,
  ].join(" · ");
  const i = planTask.selectedIndex;
  const job = offers[i];
  if (!job) {
    for (const id of ["plan-origin", "plan-due"]) byId(id).textContent = "";
    byId("plan-explanation").textContent = "No infrastructure request is available to inspect.";
    byId("plan-bars").replaceChildren();
    byId("plan-times").replaceChildren();
    return;
  }
  const original = current.tasks.find(t => t.id === job.task);
  byId("plan-origin").textContent = (job.task === taskChoice.value ?
    "Task in timeline" : "Different task from timeline") + " · " + job.task +
    " · " + number(job.size_bytes) + " bytes · " + number(job.cycles) + " nominal cycles" +
    " · Original outcome “" + (original?.card.outcome ?? "Unavailable") + "”";
  byId("plan-explanation").textContent = trial.events[i].explanation;
  const deadline = job.deadline_ms * 1000;
  const reference = ref.events[i];
  const alternative = trial.events[i];
  const elapsed = e => e.stages_us.reduce((s, t) => s + (t ?? 0), 0);
  const scale = Math.max(deadline, elapsed(reference), elapsed(alternative));
  const ms = us => us === null ? "—" : number(us / 1000, 3);
  const bars = byId("plan-bars");
  bars.replaceChildren();
  byId("plan-times").replaceChildren();
  for (const [name, event] of [["Reference", reference], ["Alternative", alternative]]) {
    const stages = event.stages_us;
    const path = event.path === "vehicle" ? "On vehicle" : job.target;
    const complete = event.status !== "Rejected";
    const time = complete ? ms(elapsed(event)) : "—";
    const label = [name, path, event.status];
    if (complete) label.push(time + " ms");
    const track = element("div", undefined, "stage-track");
    track.setAttribute("aria-hidden", "true");
    stages.forEach((stage, n) => {
      const part = element("i");
      part.style.width = (stage ?? 0) * 100 / scale + "%";
      part.title = stageNames[n] + " · " + (stage === null ? "did not occur" : ms(stage) + " ms");
      track.append(part);
    });
    const line = element("b");
    line.style.left = "calc(" + (deadline * 100 / scale) + "% - 1px)";
    line.title = "Deadline · " + ms(deadline) + " ms";
    track.append(line);
    // Spell out each stage so the breakdown does not depend on colour.
    const parts = stages.map((stage, n) => stage === null ? null : stageNames[n] + " " + ms(stage))
      .filter(Boolean).join(" + ");
    const heading = element("div", label.join(" · "));
    heading.append(element("span", parts ? " — " + parts + " ms" : ""));
    heading.lastChild.setAttribute("style", "font-weight:400;color:var(--soft)");
    bars.append(heading, track);
    row("plan-times", name, ...stages.map(ms), time);
  }
  byId("plan-due").textContent = "The line marks the " + ms(deadline) +
    " ms deadline. A rejected job stops at upload. A dash means the stage did not occur.";
}

function showPlanTask() {
  taskFilter.value = "";
  prepareTasks();
  selectTask(current.tasks.find(t => t.id === planTask.value));
}
for (const control of [planChoice, planCase, budget, target]) {
  control.addEventListener("input", () => { pause(); drawPlan(); });
}
planTask.addEventListener("change", showPlanTask);
byId("plan-record").addEventListener("click", showPlanTask);
byId("task-plan").addEventListener("click", pause);

function render() {
  byId("view-error").hidden = true;
  current = variations[byId("scenario").selectedIndex];
  showMetrics();
  showInputs();
  preparePlans();
  prepareReplay();
  showChart();
}
for (const item of variations) byId("scenario").add(new Option(item.name, item.scenario_id));
for (const label of signalNames) {
  const button = element("button", label);
  button.addEventListener("click", () => { signal = label; showChart(); });
  byId("signals").append(button);
}
byId("scenario").addEventListener("change", render);
byId("see-all").addEventListener("click", () => { byId("all-inputs").open = true; });
byId("sample").addEventListener("input", () => { pause(); showSample(); });
// A deliberate tap, click or keyboard choice stays put while moving to Share.
// Pressing and dragging across the plot scrubs between recorded samples. Hover
// only previews the nearest sample; it never changes the selection.
const chartBox = byId("chart");
let dragging = null;
chartBox.addEventListener("pointerdown", event => {
  if (!plot || (event.pointerType === "mouse" && event.button !== 0)) return;
  pause();
  dragging = event.pointerId;
  chartBox.setPointerCapture?.(event.pointerId);
  previewSample(-1);
  chooseSample(nearestSample(event));
});
chartBox.addEventListener("pointermove", event => {
  if (dragging === event.pointerId) chooseSample(nearestSample(event));
  else if (event.pointerType === "mouse") previewSample(nearestSample(event));
});
for (const type of ["pointerup", "pointercancel"]) {
  chartBox.addEventListener(type, event => {
    if (dragging === event.pointerId) dragging = null;
  });
}
chartBox.addEventListener("pointerleave", () => previewSample(-1));
chartBox.addEventListener("click", event => {
  if (!plot) return;
  pause();
  chooseSample(nearestSample(event));
});

// Use the public example address even from a local ZIP. Never copy the page's
// path, query string, or a fragment supplied by someone else into the link.
const demoAddress = "https://abdulla4akash.github.io/traffictwin-studio/";
const share = byId("share");
const link = byId("share-url");
function currentFragment(section) {
  if (section === "replay" && !current.frames.length) return null;
  const key = [...measures.keys()].find(id => measures.get(id) === signal);
  const parts = [section, current.scenario_id, key];
  const frame = current.frames[frameIndex()];
  if (section === "plan") {
    if (!current.planner) return;
    parts.push(planTask.value, planChoice.value, planCase.value, budget.value, target.value);
  } else if (section === "task") {
    const task = current.tasks.find(t => t.id === taskChoice.value);
    if (!task) return;
    parts.push(task.id);
  } else if (frame) {
    const vehicle = byId("vehicle").value;
    parts.push(frame.time, vehicle);
    if (section === "replay" && paired) {
      parts[0] = "pair";
      parts.push(byId("baseline-vehicle").value);
    }
  }
  return parts.join("/");
}
function shareView(section) {
  pause();
  const fragment = currentFragment(section);
  const view = fragment && readView(fragment);
  if (!view) return;
  share.dataset.section = section;
  link.value = demoAddress + "#" + fragment;
  byId("share-description").textContent = describeView(view);
  byId("copy-status").textContent = "";
  share.showModal();
  link.select();
  link.scrollLeft = 0;
}
byId("share-view").hidden = false;
byId("share-view").addEventListener("click", () => shareView("compare"));
byId("share-replay").addEventListener("click", () => shareView("replay"));
byId("share-plan").addEventListener("click", () => shareView("plan"));
byId("share-task").addEventListener("click", () => shareView("task"));
byId("close-share").addEventListener("click", () => share.close());
link.addEventListener("click", () => link.select());
function enableCopy(button, source, status, message) {
  const read = () => source === link ? link.value : source.textContent;
  button.hidden = false;
  button.addEventListener("click", async () => {
    const text = read();
    try {
      await navigator.clipboard.writeText(text);
      if (text === read()) status.textContent = message;
    } catch {
      if (text !== read() || (source === link && !share.open)) return;
      source.focus();
      if (source === link) link.select();
      else window.getSelection().selectAllChildren(source);
      status.textContent = "Use your device’s Copy command on the selected text.";
    }
  });
}
enableCopy(byId("copy-link"), link, byId("copy-status"), "Link copied.");
enableCopy(byId("copy-command"), byId("launch-command"), byId("command-status"), "Command copied.");

// Only exact identities in this edition of the synthetic demo can be restored.
function readView(fragment) {
  const parts = fragment.split("/");
  const [section, id, key, time, vehicle] = parts;
  const run = variations.find(item => item.scenario_id === id);
  if (!run || !measures.has(key)) return null;
  const measure = measures.get(key);
  if (section === "plan") {
    const task = run.tasks.find(t => t.id === time);
    const model = run.planner;
    const [plan, workload, credits, goal] = parts.slice(4);
    if (!model || !task || !model.offers.some(o => o.task === task.id) || parts.length !== 8 ||
        !parts.slice(4).every(x => /^(0|[1-9]\d{0,2})$/.test(x)) ||
        Number(plan) < 1 || !model.plans[plan]?.cases[workload] ||
        Number(credits) > maxCredits(model) || Number(goal) < 1 || Number(goal) > 100) return null;
    return {section, id, measure, task, plan, workload, credits, goal};
  }
  if (section === "task") {
    const task = run.tasks.find(t => t.id === time);
    return parts.length === 4 && task ? {section, id, measure, task} : null;
  }
  if (section === "pair") {
    const index = run.frames.findIndex(f => String(f.time) === time);
    if (parts.length !== 6 || index < 0 || !baseline.frames.some(f => f.time === run.frames[index].time) ||
        !run.frames.some(f => f.vehicles.some(v => v.id === vehicle)) ||
        !baseline.frames.some(f => f.vehicles.some(v => v.id === parts[5]))) return null;
    return {section:"replay", id, measure, index, vehicle, baseVehicle:parts[5]};
  }
  if (section !== "compare" && section !== "replay") return null;
  if (!run.frames.length) {
    return section === "compare" && parts.length === 3 ? {section, id, measure} : null;
  }
  const index = run.frames.findIndex(frame => String(frame.time) === time);
  if (parts.length !== 5 || index < 0 ||
      !run.frames[index].vehicles.some(v => v.id === vehicle)) return null;
  return {section, id, measure, index, vehicle};
}
// A saved view is an exact public fragment plus an optional local note.
// Derive titles from this edition's data, never from an imported document.
const views = byId("views");
const sectionPicker = byId("view-section");
const viewNote = byId("view-note");
const viewStatus = byId("view-status");
const savedViews = new Map();
const viewLimit = 24;
const fileLimit = 64 * 1024;
const viewFormat = "traffictwin-studio-views/1";
const sectionTitles = {
  compare: "Run traces", replay: "Vehicle replay", task: "Task timeline", plan: "Queue plan",
};

function describeView(view) {
  const run = variations.find(r => r.scenario_id === view.id);
  const parts = [sectionTitles[view.section], run.name, view.measure];
  if (view.task) parts.push(view.task.card.title);
  if (view.section === "plan") {
    parts.push(run.planner.plans[view.plan].title,
      view.workload === "0" ? "Nominal" : "Variation " + view.workload,
      view.credits + " credits", view.goal + "% target");
  }
  if (view.index !== undefined) {
    parts.push(number(run.frames[view.index].time, 3) + " s", view.vehicle);
    if (view.baseVehicle) parts.push("Baseline " + view.baseVehicle);
  }
  return parts.join(" · ");
}

function refreshNote() {
  const fragment = sectionPicker.value;
  const view = readView(fragment);
  byId("view-description").textContent = view ? describeView(view) : "No selection available.";
  viewNote.value = savedViews.get(fragment) ?? "";
  byId("add-view").textContent = savedViews.has(fragment) ? "Update note" : "Save view";
  byId("add-view").disabled = !view || (savedViews.size >= viewLimit && !savedViews.has(fragment));
}

function drawSavedViews() {
  const list = byId("view-list");
  list.replaceChildren();
  byId("saved-views").textContent = savedViews.size ? "Saved views (" + savedViews.size + ")" : "Saved views";
  byId("export-views").disabled = !savedViews.size;
  for (const [fragment, note] of savedViews) {
    const view = readView(fragment);
    const item = element("li");
    const title = describeView(view);
    const open = element("button", note || title, "open-view");
    if (note) open.append(element("span", title));
    open.addEventListener("click", () => {
      views.close();
      openView(view);
    });
    const remove = element("button", "Remove");
    remove.setAttribute("aria-label", "Remove " + (note || title));
    remove.addEventListener("click", () => {
      savedViews.delete(fragment);
      drawSavedViews();
      viewStatus.textContent = "Removed one view.";
      sectionPicker.focus();
    });
    item.append(open, remove);
    list.append(item);
  }
  refreshNote();
}

function showSavedViews(section) {
  pause();
  if (share.open) share.close();
  sectionPicker.replaceChildren();
  for (const [key, title] of Object.entries(sectionTitles)) {
    const fragment = currentFragment(key);
    if (fragment && readView(fragment)) {
      sectionPicker.add(new Option(title, fragment));
      if (section === key) sectionPicker.value = fragment;
    }
  }
  drawSavedViews();
  viewStatus.textContent = "";
  views.showModal();
  sectionPicker.focus();
}

byId("saved-views").hidden = false;
byId("saved-views").addEventListener("click", () => showSavedViews("compare"));
byId("save-shared").addEventListener("click", () => showSavedViews(share.dataset.section));
byId("close-views").addEventListener("click", () => views.close());
sectionPicker.addEventListener("change", () => {
  viewStatus.textContent = "";
  refreshNote();
});
function validNote(note) {
  return typeof note === "string" && note.length <= 120 && !/[\u0000-\u001f\u007f]/.test(note);
}
byId("add-view").addEventListener("click", () => {
  const fragment = sectionPicker.value;
  if (!readView(fragment) || byId("add-view").disabled) return;
  const note = viewNote.value.trim();
  if (!validNote(note)) {
    viewStatus.textContent = "Use up to 120 printable characters.";
    return;
  }
  const updating = savedViews.has(fragment);
  savedViews.set(fragment, note);
  drawSavedViews();
  viewStatus.textContent = updating ? "Note updated." : "View saved in this tab.";
});

byId("export-views").addEventListener("click", () => {
  if (!savedViews.size) return;
  const data = {format: viewFormat, edition: views.dataset.edition,
    views: Array.from(savedViews, ([fragment, note]) => ({fragment, note}))};
  const file = new Blob([JSON.stringify(data, null, 2)], {type: "application/json"});
  const download = element("a");
  download.href = URL.createObjectURL(file);
  download.download = "traffictwin-views.json";
  download.click();
  setTimeout(() => URL.revokeObjectURL(download.href), 1000);
});

function readCollection(text) {
  const data = JSON.parse(text);
  if (data?.format !== viewFormat || !views.dataset.edition || data.edition !== views.dataset.edition ||
      !Array.isArray(data.views) || !data.views.length || data.views.length > viewLimit) return null;
  const incoming = new Map();
  for (const item of data.views) {
    if (!item || typeof item.fragment !== "string" || item.fragment.length > 160 ||
        !readView(item.fragment) || !validNote(item.note) || incoming.has(item.fragment)) return null;
    incoming.set(item.fragment, item.note);
  }
  for (const key of savedViews.keys()) incoming.delete(key);
  return savedViews.size + incoming.size <= viewLimit ? incoming : null;
}
const filePicker = byId("views-file");
byId("import-views").addEventListener("click", () => filePicker.click());
filePicker.addEventListener("change", async () => {
  const file = filePicker.files?.[0];
  filePicker.value = "";
  if (!file) return;
  let incoming;
  try {
    if (file.size <= fileLimit) incoming = readCollection(await file.text());
  } catch { /* Invalid JSON and unreadable files leave the collection untouched. */ }
  if (!incoming) {
    viewStatus.textContent = "No views added. Use a matching file up to 64 KiB with at most 24 views in total.";
    return;
  }
  for (const [fragment, note] of incoming) savedViews.set(fragment, note);
  drawSavedViews();
  viewStatus.textContent = incoming.size === 1 ? "Added one view." : "Added " + incoming.size + " views.";
});

function restoreView() {
  if (share.open) share.close();
  if (views.open) views.close();
  byId("view-error").hidden = true;
  const fragment = location.hash.slice(1);
  if (!/^(compare|replay|pair|task|plan)\//.test(fragment)) return;
  const view = fragment.length <= 160 && readView(fragment);
  if (!view) {
    byId("view-error").hidden = false;
    byId("workspace").scrollIntoView();
    return;
  }
  openView(view);
}
function openView(view) {
  byId("scenario").value = view.id;
  signal = view.measure;
  render();
  if (view.task) selectTask(view.task);
  if (view.section === "plan") {
    planChoice.value = view.plan;
    planCase.value = view.workload;
    budget.value = view.credits;
    target.value = view.goal;
    drawPlan();
  }
  if (view.index !== undefined) {
    if (view.baseVehicle) {
      byId("baseline-vehicle").value = view.baseVehicle;
      setPaired(true);
    }
    byId("vehicle").value = view.vehicle;
    setFrame(view.index);
  }
  const panel = byId(view.section);
  panel.focus({preventScroll:true});
  panel.scrollIntoView({block:panel.offsetHeight < innerHeight ? "center" : "start"});
}
window.addEventListener("resize", showChart);
window.addEventListener("hashchange", restoreView);
render();
restoreView();
