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
    const before = element("p", "Baseline ");
    before.append(element("b", format(metric(baseline, key))));
    if (ratio) before.append(element("span", count(baseline), "count"));
    const change = format(item, true);
    const detail = change === "Unavailable" ? "No comparable value" : change;
    block.append(element("h3", label), reading,
      element("span", (ratio ? count(current) + " · " : "") + detail), before);
    byId("metrics").append(block);
  }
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
function showChart() {
  const box = byId("chart");
  const series = [baseline.traces[signal], current.traces[signal]];
  const missing = series.some(points => !points.some(([, value]) => Number.isFinite(value)));
  byId("trace-body").hidden = missing;
  byId("missing").hidden = !missing;
  byId("series-name").textContent = current.name;
  byId("axis").textContent = signals[signal] + " · elapsed seconds";
  for (const button of byId("signals").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.textContent === signal));
  }
  if (missing) {
    times = [];
    showFrame();
    byId("missing").textContent = "This comparison needs " + signal.toLowerCase() +
      " readings for both runs. The variation has no samples for this trace.";
    return;
  }

  times = [...new Set(series.flat().map(([time]) => time))].sort((a, b) => a - b);
  const slider = byId("sample");
  slider.max = times.length - 1;
  const width = box.clientWidth;
  if (!width) return;
  const chart = svg("svg", {role: "img", "aria-label": signals[signal] + " over time for both runs. Select a point or use the slider to inspect each sample."});
  const max = Math.max(1, ...series.flat().map(([, v]) => v).filter(Number.isFinite));
  const step = signal === "RSU load" && max <= 100 ? 25 : Math.max(1, Math.ceil(max / 4));
  const x = time => 35 + (width - 49) * (time - times[0]) / (times.at(-1) - times[0] || 1);
  const y = value => 174 - 158 * value / (4 * step);
  for (let i = 0; i <= 4; i++) {
    const v = step * i;
    chart.append(svg("line", {x1:35, x2:width-14, y1:y(v), y2:y(v), class:"gridline"}));
    chart.append(svg("text", {x:25, y:y(v)+4, "text-anchor":"end"}, number(v)));
  }
  const stride = width < 350 ? 5 : 2;
  times.forEach((time, i) => {
    if (i % stride === 0 || i === times.length - 1) {
      chart.append(svg("text", {x:x(time), y:197, "text-anchor":"middle"}, number(time)));
    }
  });
  const chosen = times[Number(slider.value)];
  chart.append(svg("line", {x1:x(chosen),x2:x(chosen),y1:10,y2:174,class:"guide"}));
  const output = byId("reading");
  output.replaceChildren(element("b", number(chosen) + " s"));
  slider.setAttribute("aria-valuetext", number(chosen) + " seconds");
  series.forEach((points, i) => {
    const colour = i ? "var(--var)" : "var(--base)";
    const values = new Map(points);
    let path = "";
    let drawing = false;
    for (const time of times) {
      const value = values.get(time);
      if (!Number.isFinite(value)) { drawing = false; continue; }
      path += (drawing ? "L" : "M") + x(time) + " " + y(value);
      drawing = true;
    }
    chart.append(svg("path", {d:path,fill:"none",stroke:colour,"stroke-width":2.75,
      "stroke-linejoin":"round","stroke-dasharray":i ? "none" : "5 5"}));
    const unit = {"RSU load":"%", "Traffic speed":" m/s", "Queue":" tasks"}[signal];
    const reading = v => number(v, 2) + (unit === " tasks" && v === 1 ? " task" : unit);
    const name = i ? current.name : "Baseline";
    for (const [t, v] of points) {
      if (!Number.isFinite(v)) continue;
      const radius = t === chosen ? 5.5 : 3;
      const mark = i ? svg("circle",{cx:x(t),cy:y(v),r:radius})
        : svg("rect",{x:x(t)-radius,y:y(v)-radius,width:2*radius,height:2*radius,rx:1});
      mark.setAttribute("fill",colour);
      mark.setAttribute("stroke","var(--panel)");
      mark.append(svg("title", {}, name + " · " + number(t) + " s · " + reading(v)));
      chart.append(mark);
    }
    const v = values.get(chosen);
    output.append(element("span", name + "  " + (Number.isFinite(v) ? reading(v) : "Unavailable")));
  });
  box.replaceChildren(chart);
  const index = current.frames.findIndex(f => f.time === chosen);
  if (index >= 0) frameSlider.value = index;
  showFrame();
}

// The explorer and the workbench share recorded positions and precomputed event counts.
// Keep the chart in sync by matching timestamps, never by estimating a missing position.
let timer = null;
let bounds;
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
    showChart();
  } else {
    showFrame();
  }
}

function prepareReplay() {
  pause();
  const frames = current.frames;
  taskPin = null;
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
  bounds = ["x", "y"].map(axis => {
    const values = vehicles.map(v => v[axis]);
    return [Math.min(...values), Math.max(...values)];
  });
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
  const vehicle = frame.vehicles.find(v => v.id === selected);
  if (taskPin && (taskPin.time !== frame.time || taskPin.task.vehicle !== selected)) taskPin = null;
  drawTask(taskPin?.task ?? taskList.findLast(t => t.vehicle === selected && t.time <= frame.time));
  byId("previous").disabled = i === 0;
  byId("next").disabled = i === current.frames.length - 1;
  if (byId("next").disabled || timer === null) pause();
  byId("at-time").textContent = number(frame.time) + " s";
  frameSlider.setAttribute("aria-valuetext", number(frame.time) + " seconds");
  byId("incident-name").textContent = frame.incidents.length ?
    "Active incident · " + frame.incidents.join(", ").replaceAll("_", " ") :
    number(frame.vehicles.length) + " recorded vehicle positions";
  byId("incident-name").classList.toggle("active", frame.incidents.length > 0);
  const speed = Number.isFinite(vehicle?.speed) ? number(vehicle.speed, 3) + " m/s" : "Speed unavailable";
  byId("vehicle-detail").textContent = vehicle ?
    [selected, "x " + number(vehicle.x, 3), "y " + number(vehicle.y, 3), speed, vehicle.lane ?? "Lane unavailable"].join("  ·  ") :
    selected + " has no recorded position for this sample.";
  const baselineFrame = baseline.frames.find(f => f.time === frame.time);
  byId("window-time").textContent = "Task events · " + number(Math.max(0, frame.time - 60)) + "–" + number(frame.time) + " s";
  byId("event-counts").replaceChildren();
  for (const [name, f] of [["Baseline", baselineFrame], [current.name, frame]]) {
    row("event-counts", name, f?.arrivals ?? "—", f?.completions ?? "—");
  }
  const box = byId("plane");
  const w = box.clientWidth;
  if (!w) return;
  const [[left, right], [bottom, top]] = bounds;
  const x = value => 24 + (w - 48) * (value - left) / (right - left || 1);
  const y = value => 154 - 130 * (value - bottom) / (top - bottom || 1);
  const scene = svg("svg", {role:"img", "aria-label":frame.vehicles.length +
    " recorded positions at " + frame.time + " seconds. Use Follow vehicle for individual readings."});
  for (let tick = 0; tick <= 4; tick++) {
    const v = left + tick * (right - left) / 4;
    scene.append(svg("line", {x1:x(v),x2:x(v),y1:8,y2:170,stroke:"#314A60"}));
    scene.append(svg("text", {x:x(v),y:190,"text-anchor":"middle"}, number(v, 2)));
  }
  const previous = new Map((current.frames[i-1]?.vehicles ?? []).map(v => [v.id, v]));
  for (const v of frame.vehicles) {
    const colour = v.id === selected ? "#FFD478" : "#55DCC5";
    const prior = previous.get(v.id);
    if (prior) scene.append(svg("line", {
      x1:x(prior.x), x2:x(v.x), y1:y(prior.y), y2:y(v.y), stroke:colour,
      "stroke-width":3, opacity:.46, "stroke-linecap":"round"
    }));
    const marker = svg("g", {transform:"translate(" + x(v.x) + " " + y(v.y) + ")"});
    marker.append(svg("title", {}, "Follow " + v.id + " · x " + v.x + " · y " + v.y));
    marker.append(svg("circle", {r:13, fill:"transparent"}));
    if (v.id === selected) marker.append(svg("circle", {r:12,stroke:colour,fill:"none","stroke-width":1.5}));
    marker.append(svg("rect", {x:-8,y:-4,width:16,height:8,rx:3,fill:colour}));
    marker.append(svg("rect", {x:-3,y:-3,width:6,height:6,rx:1.4,fill:"#152C41"}));
    scene.append(marker);
  }
  // Neighbouring tap targets can touch on narrow screens. Pick the closest centre.
  scene.addEventListener("click", event => {
    const rect = scene.getBoundingClientRect();
    let closest;
    let limit = 15;
    for (const v of frame.vehicles) {
      const distance = Math.hypot(event.clientX - rect.left - x(v.x), event.clientY - rect.top - y(v.y));
      if (distance < limit) { closest = v; limit = distance; }
    }
    if (closest) {
      byId("vehicle").value = closest.id;
      showFrame();
    }
  });
  box.replaceChildren(scene);
}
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

// All schedules and case counts come from the Python queue model. The two
// sliders filter the fixed menu. Changing a budget never changes a schedule.
const planChoice = byId("plan-choice");
const planCase = byId("plan-case");
const planTask = byId("plan-task");
const budget = byId("budget");
const target = byId("target");
const maxCredits = model => Math.max(20, ...model.plans.map(p => p.cost));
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
  const original = current.tasks.find(t => t.id === job.task);
  byId("plan-origin").textContent = (job.task === taskChoice.value ?
    "Task in timeline" : "Different task from timeline") + " · " + job.task +
    " · " + number(job.size_bytes) + " bytes · " + number(job.cycles) + " nominal cycles" +
    " · Original outcome “" + original.card.outcome + "”";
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
    for (const stage of stages) {
      const part = element("i");
      part.style.width = (stage ?? 0) * 100 / scale + "%";
      track.append(part);
    }
    const line = element("b");
    line.style.left = "calc(" + (deadline * 100 / scale) + "% - 1px)";
    track.append(line);
    bars.append(element("div", label.join(" · ")), track);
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
byId("sample").addEventListener("input", () => { pause(); showChart(); });
// A deliberate tap, click or keyboard choice stays put while moving to Share.
byId("chart").addEventListener("click", event => {
  if (!times.length) return;
  pause();
  const bounds = byId("chart").getBoundingClientRect();
  const position = (event.clientX - bounds.x - 35) / (bounds.width - 49);
  const time = times[0] + position * (times.at(-1) - times[0]);
  const closest = times.reduce((a, b) => Math.abs(b - time) < Math.abs(a - time) ? b : a);
  const slider = byId("sample");
  if (+slider.value !== times.indexOf(closest)) {
    slider.value = times.indexOf(closest);
    showChart();
  }
});

// Use the public example address even from a local ZIP. Never copy the page's
// path, query string, or a fragment supplied by someone else into the link.
const demoAddress = "https://abdulla4akash.github.io/traffictwin-studio/";
const share = byId("share");
const link = byId("share-url");
function shareView(section) {
  pause();
  const key = [...measures.keys()].find(id => measures.get(id) === signal);
  const parts = [section, current.scenario_id, key];
  const description = [current.name, signal];
  const frame = current.frames[frameIndex()];
  if (section === "plan") {
    if (!current.planner) return;
    parts.push(planTask.value, planChoice.value, planCase.value, budget.value, target.value);
    description.push(planTask.value, current.planner.plans[planChoice.value].title,
      planCase.selectedOptions[0].text, budget.value + " credits", target.value + "% target");
  } else if (section === "task") {
    const task = current.tasks.find(t => t.id === taskChoice.value);
    if (!task) return;
    parts.push(task.id);
    description.push(task.card.title);
  } else if (frame) {
    const vehicle = byId("vehicle").value;
    parts.push(frame.time, vehicle);
    description.push(number(frame.time) + " s", vehicle);
  }
  link.value = demoAddress + "#" + parts.join("/");
  byId("share-description").textContent = description.join(" · ");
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
  if (section !== "compare" && section !== "replay") return null;
  if (!run.frames.length) {
    return section === "compare" && parts.length === 3 ? {section, id, measure} : null;
  }
  const index = run.frames.findIndex(frame => String(frame.time) === time);
  if (parts.length !== 5 || index < 0 ||
      !run.frames[index].vehicles.some(v => v.id === vehicle)) return null;
  return {section, id, measure, index, vehicle};
}
function restoreView() {
  if (share.open) share.close();
  byId("view-error").hidden = true;
  const fragment = location.hash.slice(1);
  if (!/^(compare|replay|task|plan)\//.test(fragment)) return;
  const view = fragment.length <= 160 && readView(fragment);
  if (!view) {
    byId("view-error").hidden = false;
    byId("workspace").scrollIntoView();
    return;
  }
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
