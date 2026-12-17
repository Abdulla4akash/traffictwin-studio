// No-browser interaction probe for the offline explorer (release/demo.js).
//
// Usage: node studio_interactions.mjs <demo.html> <demo.js> <payload.json>
//
// A deliberately small DOM stand-in runs the real script against a real
// payload. It covers only what demo.js uses. Each check prints one line; any
// failed assertion exits non-zero.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const [template, script, payloadPath] = process.argv.slice(2);
const html = readFileSync(template, "utf8");
const code = readFileSync(script, "utf8");
const basePayload = readFileSync(payloadPath, "utf8");

class Node {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase();
    this.localName = tag;
    this.children = [];
    this.attributes = new Map();
    this.listeners = new Map();
    this.style = {};
    this.dataset = {};
    this.hidden = false;
    this.className = "";
    this.title = "";
    this.ownText = "";
    this.parent = null;
    this.doc = doc;
    const classes = new Set();
    this.classList = {
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      contains: name => classes.has(name),
    };
  }
  get textContent() {
    return this.ownText + this.children.map(c => c.textContent).join("");
  }
  set textContent(value) {
    this.children = [];
    this.ownText = String(value);
  }
  get lastChild() { return this.children.at(-1); }
  append(...nodes) {
    for (const n of nodes) {
      const child = typeof n === "string" ? Object.assign(new Node("#text", this.doc), {ownText: n}) : n;
      child.parent = this;
      this.children.push(child);
    }
  }
  replaceChildren(...nodes) {
    this.children = [];
    this.ownText = "";
    this.append(...nodes);
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  removeAttribute(name) { this.attributes.delete(name); }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, props = {}) {
    const event = {type, target: this, preventDefault() {}, ...props};
    event.pending = Promise.all((this.listeners.get(type) ?? []).map(fn => fn(event)));
    return event;
  }
  click() { this.dispatch("click"); }
  all(tag) {
    const found = [];
    for (const c of this.children) {
      if (c.localName === tag) found.push(c);
      found.push(...c.all(tag));
    }
    return found;
  }
  querySelectorAll(tag) { return this.all(tag); }
  focus() { this.doc.activeElement = this; }
  scrollIntoView() {}
  setPointerCapture(id) { this.captured = id; }
  getBoundingClientRect() {
    return {left: 0, top: 0, x: 0, y: 0, width: this.clientWidth, height: 208};
  }
}

class Select extends Node {
  get options() { return this.children.filter(c => c.localName === "option"); }
  get selectedIndex() { return this.options.findIndex(o => o.selected); }
  set selectedIndex(i) { this.options.forEach((o, n) => { o.selected = n === i; }); }
  get value() { return this.options.find(o => o.selected)?.value ?? ""; }
  set value(v) { this.selectedIndex = this.options.findIndex(o => o.value === String(v)); }
  get selectedOptions() { return this.options.filter(o => o.selected); }
  add(option) { this.append(option); this.ensure(); }
  append(...nodes) { super.append(...nodes); this.ensure(); }
  replaceChildren(...nodes) { super.replaceChildren(...nodes); this.ensure(); }
  ensure() { if (this.selectedIndex < 0 && this.options.length) this.options[0].selected = true; }
}

// Range inputs clamp and round like browsers do, including after max changes.
class Range extends Node {
  constructor(tag, doc, attrs) {
    super(tag, doc);
    this.min = attrs.min ?? "0";
    this.max = attrs.max ?? "100";
    this.raw = attrs.value ?? "0";
  }
  get value() {
    const n = Math.round(Number(this.raw));
    return String(Math.min(Math.max(Number.isFinite(n) ? n : 0, Number(this.min)), Number(this.max)));
  }
  set value(v) { this.raw = String(v); }
}

function makeDocument() {
  const doc = {activeElement: null, hidden: false, listeners: new Map()};
  const ids = new Map();
  for (const match of html.matchAll(/<(\w+)([^>]*?)\sid="([^"]+)"([^>]*)>/g)) {
    const [, tag, before, id, after] = match;
    const attrs = Object.fromEntries([...(before + after).matchAll(/(\w+)="([^"]*)"/g)].map(m => [m[1], m[2]]));
    let node;
    if (tag === "select") node = new Select(tag, doc);
    else if (tag === "input" && attrs.type === "range") node = new Range(tag, doc, attrs);
    else node = new Node(tag, doc);
    node.id = id;
    node.hidden = /\shidden(\s|$)/.test(before + after + " ");
    node.clientWidth = 640;
    if (tag === "input") node.value = "";
    if (tag === "dialog") {
      node.open = false;
      node.showModal = () => { node.open = true; };
      node.close = () => { node.open = false; };
    }
    if (tag === "input" && attrs.type !== "range") node.select = () => {};
    ids.set(id, node);
  }
  ids.get("payload").textContent = currentPayload;
  Object.assign(doc, {
    getElementById: id => ids.get(id) ?? null,
    createElement: tag => (tag === "select" ? new Select(tag, doc) : new Node(tag, doc)),
    createElementNS: (_ns, tag) => new Node(tag, doc),
    addEventListener(type, fn) {
      if (!doc.listeners.has(type)) doc.listeners.set(type, []);
      doc.listeners.get(type).push(fn);
    },
  });
  return {doc, ids};
}

let currentPayload = basePayload;
function boot(payloadText = basePayload, hash = "") {
  currentPayload = payloadText;
  const {doc, ids} = makeDocument();
  ids.get("views").dataset.edition = "same-edition";
  const downloads = [];
  const winListeners = new Map();
  const timers = new Map();
  let timerId = 0;
  const location = {hash};
  class Option extends Node {
    constructor(text = "", value) {
      super("option", doc);
      this.ownText = String(text);
      this.value = value === undefined ? String(text) : String(value);
      this.selected = false;
      this.disabled = false;
    }
  }
  const window = {
    addEventListener(type, fn) {
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    getSelection: () => ({selectAllChildren() {}}),
  };
  const context = vm.createContext({
    document: doc, window, location, Option, console, innerHeight: 800,
    Blob, URL: {createObjectURL: file => downloads.push(file), revokeObjectURL() {}},
    setTimeout: fn => fn(),
    navigator: {clipboard: {writeText: async () => {}}},
    setInterval: fn => { timers.set(++timerId, fn); return timerId; },
    clearInterval: id => timers.delete(id),
  });
  vm.runInContext(code + `
;globalThis.probe = {
  get times() { return times; },
  get plot() { return plot; },
  get current() { return current; },
  get signal() { return signal; },
};`, context);
  const fire = (type) => (winListeners.get(type) ?? []).forEach(fn => fn({type}));
  const tick = () => [...timers.values()].forEach(fn => fn());
  return {ids, probe: context.probe, location, fire, tick, timers, downloads};
}

const checks = [];
const check = (name, fn) => checks.push([name, fn]);
const text = node => node.textContent;
const svgOf = ids => ids.get("chart").children[0];

check("initial chart shows discrete recorded samples with an exact readout", () => {
  const {ids, probe} = boot();
  assert.equal(probe.current.scenario_id, "stressed_demand");
  assert.deepEqual([...probe.times], [0, 30, 60, 90, 120, 150, 180, 210, 240, 270, 300]);
  assert.equal(ids.get("sample").max, 10);
  const chart = svgOf(ids);
  assert.equal(chart.localName, "svg");
  assert.equal(chart.all("circle").length, 11, "one variation marker per recorded sample");
  assert.equal(chart.all("rect").filter(r => r.getAttribute("fill") === "var(--panel)").length, 11);
  const paths = chart.all("path");
  assert.equal(paths.length, 2);
  for (const p of paths) assert.equal((p.getAttribute("d").match(/M/g) ?? []).length, 1);
  const out = ids.get("reading").children.map(text);
  assert.deepEqual(out, ["0 s · sample 1 of 11", "Baseline 45.6%",
    "Stressed demand 64.6% (+19 pp vs baseline)"]);
  assert.match(ids.get("sample").getAttribute("aria-valuetext"), /^0 seconds, sample 1 of 11\. Baseline 45\.6%\./);
  assert.match(text(ids.get("axis")), /recorded samples: Baseline 11, Stressed demand 11$/);
  const yLabels = chart.children.filter(c => c.localName === "text").map(text);
  assert.deepEqual(yLabels, ["0", "25", "50", "75", "100", "%"]);
});

check("pointer press and drag snap to recorded samples and sync the replay clock", () => {
  const {ids, probe} = boot();
  const box = ids.get("chart");
  const at = t => probe.plot.x(t);
  box.dispatch("pointerdown", {pointerId: 1, pointerType: "touch", button: 0, clientX: at(150) + 9});
  assert.equal(ids.get("sample").value, "5");
  assert.equal(ids.get("frame").value, "5");
  assert.equal(text(ids.get("at-time")), "150 s");
  assert.equal(probe.plot.guide.getAttribute("x1"), String(at(150)));
  const rows = ids.get("event-counts").children.map(r => r.children.map(text));
  assert.deepEqual(rows[1], ["Stressed demand", "11", "3"]);
  box.dispatch("pointermove", {pointerId: 1, pointerType: "touch", clientX: at(300) - 4});
  assert.equal(ids.get("sample").value, "10");
  box.dispatch("pointerup", {pointerId: 1, pointerType: "touch"});
  box.dispatch("pointermove", {pointerId: 2, pointerType: "mouse", clientX: at(60)});
  assert.equal(ids.get("sample").value, "10", "hover previews only");
  assert.equal(probe.plot.hover.getAttribute("visibility"), "visible");
  assert.equal(probe.plot.hover.getAttribute("x1"), String(at(60)));
  box.dispatch("pointerleave", {});
  assert.equal(probe.plot.hover.getAttribute("visibility"), "hidden");
  box.dispatch("click", {clientX: at(90) + 1});
  assert.equal(ids.get("sample").value, "3");
  box.dispatch("pointerdown", {pointerId: 3, pointerType: "mouse", button: 2, clientX: at(0)});
  assert.equal(ids.get("sample").value, "3", "secondary button does not select");
});

check("selected sample is emphasised and its axis label is shown", () => {
  const {ids, probe} = boot();
  ids.get("sample").value = 7;
  ids.get("sample").dispatch("input");
  const [first] = probe.plot.marks[1].values();
  assert.equal(probe.plot.marks[1].get(210).getAttribute("r"), "5.5");
  assert.equal(first.getAttribute("r"), "3.25");
  const square = probe.plot.marks[0].get(210);
  assert.equal(square.getAttribute("width"), "10");
  const recorded = new Map(globalThisBaseline().traces["RSU load"]).get(210);
  assert.ok(Math.abs(Number(square.getAttribute("y")) + 5 - probe.plot.y(recorded)) < 1e-9,
    "enlarged square stays centred on the recorded value");
  const label = probe.plot.tickLabels[7];
  assert.equal(label.getAttribute("visibility"), "visible");
  assert.match(label.getAttribute("style"), /font-weight:650/);
  assert.equal(text(ids.get("reading").children[0]), "210 s · sample 8 of 11");
  assert.equal(text(ids.get("at-time")), "210 s");
  ids.get("sample").value = 99;
  ids.get("sample").dispatch("input");
  assert.equal(text(ids.get("reading").children[0]), "300 s · sample 11 of 11");
});

// Independent conservative glyph box for a time label (12px chart font).
// Chrome measured "270" at 22px and "300 s" at 32px; these must not be smaller.
function labelBox(label) {
  let w = 0;
  for (const ch of text(label)) w += /[.,: ]/.test(ch) ? 3.8 : 7.6;
  if (/font-weight/.test(label.getAttribute("style") ?? "")) w *= 1.1;
  const at = Number(label.getAttribute("x"));
  const anchor = label.getAttribute("text-anchor");
  const left = anchor === "end" ? at - w : anchor === "start" ? at : at - w / 2;
  return [left, left + w];
}

function assertLegibleTimeAxis(probe, width, index, where) {
  const labels = probe.plot.tickLabels;
  const visible = labels.map((l, i) => [i, l]).filter(([, l]) => l.getAttribute("visibility") === "visible");
  const selected = labels[index];
  assert.equal(selected.getAttribute("visibility"), "visible", where + ": selected label shown");
  assert.match(selected.getAttribute("style"), /font-weight:650/, where);
  const [a, b] = labelBox(selected);
  assert.ok(a >= 0 && b <= width, where + ": selected label inside the chart " + [a, b]);
  const boxes = visible.map(([i, l]) => [i, ...labelBox(l)]).sort((p, q) => p[1] - q[1]);
  for (let k = 1; k < boxes.length; k++) {
    assert.ok(boxes[k - 1][2] + 4 <= boxes[k][1],
      where + ": labels " + boxes[k - 1][0] + " and " + boxes[k][0] + " overlap " + JSON.stringify(boxes));
  }
  return new Set(visible.map(([i]) => i));
}

check("time labels never collide and the selected time stays readable at any width", () => {
  assert.ok(7.6 * 3 >= 22 && 7.6 * 3 + 3.8 + 7.6 >= 32, "estimate covers Chrome glyph widths");
  const {ids, probe, fire} = boot();
  const slider = ids.get("sample");
  for (const width of [280, 320, 335, 360, 390, 430, 480, 560, 640, 900]) {
    ids.get("chart").clientWidth = width;
    fire("resize");
    for (let index = 0; index < probe.times.length; index++) {
      slider.value = index;
      slider.dispatch("input");
      const shown = assertLegibleTimeAxis(probe, width, index, width + "px sample " + index);
      assert.ok(shown.size >= Math.min(3, probe.times.length), width + "px keeps context labels");
      if (width >= 480 && index > 1 && index < probe.times.length - 2) {
        assert.ok(shown.has(0) && shown.has(probe.times.length - 1), width + "px shows both endpoints");
      }
    }
  }
  ids.get("chart").clientWidth = 335;
  fire("resize");
  slider.value = 0;
  slider.dispatch("input");
  const shown = assertLegibleTimeAxis(probe, 335, 0, "reported case");
  assert.ok(!(shown.has(9) && shown.has(10)), "270 and 300 s are not both drawn");
  assert.ok(shown.has(10), "the end of the recording stays labelled");
  assert.equal(text(ids.get("reading").children[0]), "0 s · sample 1 of 11", "readout unchanged");
  for (const pick of [9, 10]) {
    slider.value = pick;
    slider.dispatch("input");
    assertLegibleTimeAxis(probe, 335, pick, "selected " + probe.times[pick]);
  }
});

check("irregular recorded times keep labels apart without changing the samples", () => {
  const payload = JSON.parse(basePayload);
  const warp = t => Number((t * t / 37 + (t % 60 ? 0.25 : 0)).toFixed(2));
  for (const scenario of payload.scenarios) {
    scenario.traces["RSU load"] = scenario.traces["RSU load"].map(([t, v]) => [warp(t), v]);
  }
  const {ids, probe, fire} = boot(JSON.stringify(payload));
  const expected = [...new Set(payload.scenarios[0].traces["RSU load"].map(([t]) => t))].sort((a, b) => a - b);
  assert.deepEqual([...probe.times], expected);
  const slider = ids.get("sample");
  for (const width of [320, 390, 640]) {
    ids.get("chart").clientWidth = width;
    fire("resize");
    for (let index = 0; index < probe.times.length; index++) {
      slider.value = index;
      slider.dispatch("input");
      assertLegibleTimeAxis(probe, width, index, "irregular " + width + "px sample " + index);
      assert.equal(text(ids.get("reading").children[0]),
        probe.times[index].toLocaleString("en-GB", {maximumFractionDigits: 1}) + " s · sample " +
        (index + 1) + " of " + probe.times.length);
    }
  }
});

check("signal buttons switch measurement and keep the chosen time", () => {
  const {ids, probe} = boot();
  ids.get("sample").value = 5;
  ids.get("sample").dispatch("input");
  const speed = ids.get("signals").all("button").find(b => text(b) === "Traffic speed");
  speed.dispatch("click");
  assert.equal(probe.signal, "Traffic speed");
  assert.equal(speed.getAttribute("aria-pressed"), "true");
  assert.equal(text(ids.get("reading").children[0]), "150 s · sample 6 of 11");
  assert.match(text(ids.get("reading").children[2]), / m\/s \([+−][\d.]+ m\/s vs baseline\)$/);
});

check("a run without samples hides the chart and names what is missing", () => {
  const {ids, probe} = boot();
  ids.get("scenario").value = "partial_evidence";
  ids.get("scenario").dispatch("change");
  assert.equal(probe.current.scenario_id, "partial_evidence");
  assert.equal(ids.get("trace-body").hidden, true);
  assert.equal(ids.get("missing").hidden, false);
  assert.match(text(ids.get("missing")), /The variation has no samples for this trace\. Missing readings are not shown as zero\./);
  assert.equal(ids.get("chart").children.length, 0);
  assert.equal(ids.get("player").hidden, true);
  ids.get("chart").dispatch("click", {clientX: 100});
  ids.get("scenario").value = "stressed_demand";
  ids.get("scenario").dispatch("change");
  assert.equal(ids.get("trace-body").hidden, false);
});

check("gaps and absent timestamps break lines and read as no recorded sample", () => {
  const data = JSON.parse(basePayload);
  const run = data.scenarios[1];
  run.traces["RSU load"] = run.traces["RSU load"].map(([t, v]) => [t, t === 90 ? null : v]).filter(([t]) => t !== 210);
  const {ids, probe} = boot(JSON.stringify(data));
  assert.equal(probe.times.length, 11, "baseline still records every time");
  const variation = svgOf(ids).all("path")[1].getAttribute("d");
  assert.equal(variation.match(/M/g).length, 3);
  assert.equal(probe.plot.marks[1].size, 9);
  ids.get("sample").value = 3;
  ids.get("sample").dispatch("input");
  const out = ids.get("reading").children.map(text);
  assert.equal(out[2], "Stressed demand No recorded sample");
  assert.doesNotMatch(out.join(" "), /vs baseline|NaN|undefined/);
  assert.match(ids.get("sample").getAttribute("aria-valuetext"), /Stressed demand No recorded sample\.$/);
});

check("vehicle replay draws recorded points only and follows a vehicle", () => {
  const {ids, probe} = boot();
  ids.get("frame").value = 5;
  ids.get("frame").dispatch("input");
  ids.get("vehicle").value = "veh-002";
  ids.get("vehicle").dispatch("change");
  const plane = ids.get("plane").children[0];
  const frame = probe.current.frames[5];
  const lines = plane.all("line");
  assert.equal(lines.length, 8, "grid lines only; no trails between samples");
  assert.equal(plane.all("path").length, 0);
  const hollow = plane.all("circle").filter(c => c.getAttribute("fill") === "none" && c.getAttribute("r") === "2.5");
  const seen = probe.current.frames.filter((f, n) => n !== 5 && f.vehicles.some(v => v.id === "veh-002")).length;
  assert.equal(hollow.length, seen);
  const solid = plane.all("circle").filter(c => c.getAttribute("fill") === "currentColor");
  assert.equal(solid.length, frame.vehicles.length - 1);
  assert.match(text(ids.get("vehicle-detail")), /^veh-002 at 150 s {2}· {2}x /);
  assert.match(text(ids.get("vehicle-detail")), /recorded in \d+ of 11 frames$/);
  assert.match(text(ids.get("incident-name")), /^Active incident · .* · frame 6 of 11$/);
  assert.equal(ids.get("frame").getAttribute("aria-valuetext"), "150 seconds, frame 6 of 11, incident active");
  assert.equal(ids.get("sample").value, "5", "chart follows the replay clock");
  // Tap the nearest marker.
  const other = frame.vehicles.find(v => v.id !== "veh-002");
  const marker = solid.find(c => c.children[0].textContent.startsWith("Follow " + other.id));
  plane.dispatch("click", {clientX: Number(marker.getAttribute("cx")) + 2, clientY: Number(marker.getAttribute("cy")) - 2});
  assert.equal(ids.get("vehicle").value, other.id);
});

check("playback advances one recorded frame per tick and pauses on input", () => {
  const {ids, tick, timers} = boot();
  ids.get("play").dispatch("click");
  assert.equal(text(ids.get("play")), "Pause");
  tick();
  assert.equal(ids.get("frame").value, "1");
  assert.equal(text(ids.get("reading").children[0]), "30 s · sample 2 of 11");
  ids.get("chart").dispatch("pointerdown", {pointerId: 1, pointerType: "mouse", button: 0, clientX: 600});
  assert.equal(timers.size, 0);
  assert.equal(ids.get("frame").value, "10");
  assert.equal(text(ids.get("play")), "Restart", "last recorded frame offers a restart");
  for (let i = 0; i < 3; i++) ids.get("previous").dispatch("click");
  assert.equal(ids.get("frame").value, "7");
});

check("hash navigation restores a replay view and sharing reproduces it", () => {
  const {ids, location, fire} = boot();
  location.hash = "#replay/stressed_demand/load/150/veh-002";
  fire("hashchange");
  assert.equal(ids.get("sample").value, "5");
  assert.equal(ids.get("vehicle").value, "veh-002");
  ids.get("share-view").dispatch("click");
  assert.equal(ids.get("share-url").value,
    "https://abdulla4akash.github.io/traffictwin-studio/#compare/stressed_demand/load/150/veh-002");
  assert.equal(ids.get("share").open, true);
  location.hash = "#compare/stressed_demand/load/151/veh-002";
  fire("hashchange");
  assert.equal(ids.get("view-error").hidden, false);
  location.hash = "#compare/partial_evidence/queue";
  fire("hashchange");
  assert.equal(ids.get("view-error").hidden, true);
  assert.equal(ids.get("missing").hidden, false);
});

check("queue plan stage details spell out each modelled stage", () => {
  const {ids, location, fire} = boot();
  location.hash = "#plan/stressed_demand/queue/task-stressed_demand-0052/2/0/10/90";
  fire("hashchange");
  const bars = ids.get("plan-bars").children;
  assert.equal(bars.length, 4);
  assert.match(text(bars[0]), /^Reference · .* · Late · 849\.145 ms — Upload 60 \+ Wait 487\.478 \+ Compute 291\.667 \+ Return 10 ms$/);
  assert.match(text(bars[2]), /^Alternative · .* · On time · .* — Upload 60 \+ Wait 66\.298 \+ Compute 145\.834 \+ Return 10 ms$/);
  const segments = bars[1].all("i");
  assert.deepEqual(segments.map(s => s.title), ["Upload · 60 ms", "Wait · 487.478 ms", "Compute · 291.667 ms", "Return · 10 ms"]);
  assert.match(bars[1].all("b")[0].title, /^Deadline · [\d.]+ ms$/);
  assert.equal(ids.get("plan-times").children.length, 2);
});

let baselineCache;
function globalThisBaseline() {
  baselineCache ??= JSON.parse(basePayload).scenarios[0];
  return baselineCache;
}

check("open the completion figure, inspect a task and carry it into both replays", () => {
  const {ids} = boot();
  ids.get("metrics").all("button")[0].dispatch("click");
  assert.equal(ids.get("task-breakdown").hidden, false);
  assert.match(text(ids.get("breakdown-count")), /12 of 54 completed · 42 incomplete/);
  assert.equal(ids.get("breakdown-outcome").value, "Incomplete");
  assert.equal(ids.get("breakdown-task").options.length, 42);
  ids.get("breakdown-task").value = "task-stressed_demand-0027";
  ids.get("breakdown-task").dispatch("change");
  assert.match(text(ids.get("breakdown-status")), /145\.174 s/);
  ids.get("open-pair").dispatch("click");
  assert.equal(ids.get("replay-both").getAttribute("aria-pressed"), "true");
  assert.equal(ids.get("at-time").textContent, "150 s");
  assert.equal(ids.get("task-choice").value, "task-stressed_demand-0027");
  assert.equal(ids.get("vehicle").value, "veh-007");
  assert.equal(ids.get("base-recording").hidden, false);
  assert.equal(ids.get("baseline-plane").all("svg").length, 1);
  assert.equal(ids.get("plane").all("svg").length, 1);
  assert.deepEqual(ids.get("event-counts").all("td").map(text), ["7", "7", "11", "3"]);
  ids.get("breakdown-run").value = "base";
  ids.get("breakdown-run").dispatch("change");
  assert.equal(ids.get("open-task").hidden, true);
  assert.equal(ids.get("breakdown-task").options.length, 2);
  assert.match(text(ids.get("breakdown-count")), /31 of 33 completed/);
});

check("paired replay restores independent selections and rejects unknown baseline IDs", () => {
  const url = "#pair/stressed_demand/load/150/veh-007/veh-002";
  const {ids, location, fire} = boot(basePayload, url);
  assert.equal(ids.get("vehicle").value, "veh-007");
  assert.equal(ids.get("baseline-vehicle").value, "veh-002");
  ids.get("share-replay").dispatch("click");
  assert.equal(ids.get("share-url").value.split("#")[1], url.slice(1));
  location.hash = url.replace("veh-002", "unknown");
  fire("hashchange");
  assert.equal(ids.get("view-error").hidden, false);
  ids.get("replay-both").dispatch("click");
  assert.equal(ids.get("base-recording").hidden, true);
  ids.get("peak-queue").dispatch("click");
  assert.equal(ids.get("peak-queue").hidden, false);
  assert.match(text(ids.get("reading")), /waiting|tasks|queue/i);
});

check("an empty task filter clears old details and missing frames never enable paired replay", () => {
  const {ids} = boot();
  ids.get("inspect-tasks").dispatch("click");
  ids.get("breakdown-run").value = "base";
  ids.get("breakdown-run").dispatch("change");
  const excluded = ids.get("breakdown-vehicle").options.find(o => o.value &&
    !ids.get("breakdown-task").options.some(task => text(task).includes(o.value)));
  ids.get("breakdown-vehicle").value = excluded.value;
  ids.get("breakdown-vehicle").dispatch("change");
  assert.equal(ids.get("breakdown-task").disabled, true);
  assert.equal(text(ids.get("breakdown-history")), "");
  assert.equal(ids.get("open-pair").hidden, true);
  ids.get("scenario").value = "partial_evidence";
  ids.get("scenario").dispatch("change");
  assert.equal(ids.get("task-breakdown").hidden, true);
  ids.get("inspect-tasks").dispatch("click");
  assert.equal(ids.get("open-pair").hidden, true);
  assert.equal(ids.get("open-task").hidden, false);
  ids.get("open-task").dispatch("click");
  assert.ok(text(ids.get("task-context")).includes("Vehicle samples unavailable"));
});

check("latency figures open both interpolating requests and the corresponding vehicle", () => {
  const {ids} = boot();
  ids.get("metrics").all("button")[1].dispatch("click");
  assert.equal(ids.get("breakdown-mode").value, "latency");
  const context = ids.get("measurement-context");
  assert.match(text(context), /P95 · 458\.797 ms · 12 timed tasks of 54/);
  assert.match(text(context), /55% of 454\.702 ms and 45% of 463\.803 ms/);
  const task = ids.get("breakdown-task");
  assert.deepEqual(task.options.map(o => o.value), ["task-stressed_demand-0044", "task-stressed_demand-0047"]);
  ids.get("breakdown-p").value = "99";
  ids.get("breakdown-p").dispatch("change");
  assert.match(text(context), /P99 · 462\.802 ms/);
  ids.get("latency-group").value = "all";
  ids.get("latency-group").dispatch("change");
  assert.equal(task.options.length, 12);
  assert.equal(task.value, "task-stressed_demand-0047");
  ids.get("open-pair").dispatch("click");
  assert.equal(ids.get("vehicle").value, "veh-007");
  assert.equal(ids.get("at-time").textContent, "270 s");
});

check("a queue peak keeps measured times separate from nearby infrastructure arrivals", () => {
  const {ids} = boot();
  ids.get("metrics").all("button")[2].dispatch("click");
  assert.equal(ids.get("breakdown-mode").value, "peak");
  const peak = ids.get("peak-sample");
  assert.equal(peak.options.length, 22);
  peak.selectedIndex = peak.options.findIndex(o => text(o).includes("rsu-1 · 150 s"));
  peak.dispatch("change");
  assert.match(text(ids.get("measurement-context")), /11 tied peak samples/);
  assert.ok(ids.get("breakdown-task").options.some(o => o.value === "task-stressed_demand-0027"));
  ids.get("open-peak").dispatch("click");
  assert.equal(ids.get("at-time").textContent, "150 s");
  assert.equal(ids.get("replay-both").getAttribute("aria-pressed"), "true");
  ids.get("scenario").value = "partial_evidence";
  ids.get("scenario").dispatch("change");
  ids.get("inspect-tasks").dispatch("click");
  ids.get("breakdown-mode").value = "peak";
  ids.get("breakdown-mode").dispatch("change");
  assert.equal(ids.get("open-peak").hidden, true);
  assert.equal(ids.get("breakdown-task").options.length, 0);
  assert.match(text(ids.get("measurement-context")), /No recorded/);
});

check("speed-only recommendations respect the shared budget and worst-case result", () => {
  const {ids} = boot();
  const status = ids.get("allocation-best");
  assert.match(text(status), /Cheapest qualifying split · rsu-1 \+1, rsu-2 \+1 · 10 credits/);
  ids.get("budget").value = 5;
  ids.get("budget").dispatch("input");
  assert.match(text(status), /Strongest affordable split · rsu-1 \+1, rsu-2 \+0/);
  ids.get("budget").value = 0;
  ids.get("budget").dispatch("input");
  assert.equal(ids.get("allocation-table").all("tbody")[0].children.length, 1);
  ids.get("scenario").value = "partial_evidence";
  ids.get("scenario").dispatch("change");
  assert.equal(ids.get("plan-body").hidden, true);
});


check("named views reopen the selected pair, task, plan and partial comparison across variations", () => {
  const pair = "#pair/stressed_demand/load/150/veh-007/veh-002";
  const plan = "#plan/stressed_demand/queue/task-stressed_demand-0052/2/1/7/92";
  const task = "#task/stressed_demand/speed/task-stressed_demand-0027";
  const {ids, location, fire, timers} = boot(basePayload, pair);
  const click = id => ids.get(id).dispatch("click");
  const list = ids.get("view-list");
  const label = "<b>Private & local</b>";
  for (const [hash, section] of [[pair, "replay"], [plan, "plan"], [task, "task"]]) {
    location.hash = hash;
    fire("hashchange");
    click("share-" + section);
    click("save-shared");
    assert.equal(ids.get("view-section").value, hash.slice(1));
    assert.equal(ids.get("share").open, false);
    ids.get("view-note").value = label;
    click("add-view");
    click("add-view");
    click("close-views");
  }
  assert.equal(list.children.length, 3, "updates must not create copies");
  assert.equal(list.all("b").length, 0);
  assert.ok(list.textContent.includes(label));
  location.hash = "#compare/partial_evidence/queue";
  fire("hashchange");
  click("saved-views");
  assert.equal(ids.get("view-section").options.some(o => o.value.startsWith("plan/")), false);
  click("add-view");
  assert.equal(list.children.length, 4);
  list.children[0].children[0].dispatch("click");
  assert.equal(ids.get("views").open, false);
  assert.equal(ids.get("vehicle").value, "veh-007");
  assert.equal(ids.get("baseline-vehicle").value, "veh-002");
  assert.equal(ids.get("base-recording").hidden, false);
  click("share-replay");
  assert.equal(ids.get("share-url").value.split("#")[1], pair.slice(1));
  click("close-share");
  click("play");
  click("saved-views");
  assert.equal(timers.size, 0);
  list.children[1].children[0].dispatch("click");
  click("share-plan");
  assert.equal(ids.get("share-url").value.split("#")[1], plan.slice(1));
  click("save-shared");
  list.children[2].children[0].dispatch("click");
  assert.equal(ids.get("task-choice").value, "task-stressed_demand-0027");
  click("saved-views");
  list.children[0].children[1].dispatch("click");
  assert.equal(list.children.length, 3);
  list.children[2].children[0].dispatch("click");
  assert.equal(ids.get("scenario").value, "partial_evidence");
  assert.equal(boot().ids.get("view-list").children.length, 0);
});

check("saved views validate every entry and import atomically without replacing local notes", async () => {
  const {ids, downloads} = boot();
  const click = id => ids.get(id).dispatch("click");
  click("saved-views");
  ids.get("view-note").value = "keep this note";
  click("add-view");
  click("export-views");
  const data = JSON.parse(await downloads[0].text());
  assert.equal(data.views.length, 1);
  const file = ids.get("views-file");
  const load = async (doc, size = 300) => {
    file.files = [{size, text: async () => JSON.stringify(doc)}];
    await file.dispatch("change").pending;
  };
  const valid = {fragment: "pair/stressed_demand/load/150/veh-007/veh-002", note: "Peak"};
  const list = ids.get("view-list");
  await load({...data, views: [valid], edition: "stale"});
  await load({...data, views: [valid]}, 65537);
  await load({...data, views: [valid, {fragment: "plan/nonsense", note:""}]});
  await load({...data, views: [valid, valid]});
  await load({...data, views: [{...valid, note:"x".repeat(121)}]});
  assert.equal(list.children.length, 1);
  data.views[0].note = "conflicting note";
  await load({...data, views: [...data.views, valid]});
  assert.equal(list.children.length, 2);
  assert.match(text(list), /keep this note/);
  assert.doesNotMatch(text(list), /conflicting/);
  assert.match(text(list), /Peak/);
  click("export-views");
  const restored = boot().ids;
  restored.get("views-file").files = [downloads[1]];
  await restored.get("views-file").dispatch("change").pending;
  assert.equal(restored.get("view-list").children.length, 2);
});

check("the arrival pace table follows plan, case and target, including a later pass after a miss", () => {
  const {ids, probe} = boot();
  const paceText = () => text(ids.get("pace-verdict"));
  const rows = ids.get("pace-rows");
  assert.equal(rows.children.length, 7);
  assert.match(paceText(), /fastest passing pace 200× · first miss 500×/);
  assert.deepEqual(rows.children[3].children.map(text), ["100× · current", "11", "28", "28", "Met"]);
  ids.get("plan-choice").value = "1";
  ids.get("plan-choice").dispatch("input");
  ids.get("plan-case").value = "4";
  ids.get("plan-case").dispatch("input");
  assert.equal(text(ids.get("pace-case")), "Variation 4");
  assert.equal(text(rows.children[3].children[2]), "19");
  assert.equal(text(rows.children[3].children[4]), "Missed");
  ids.get("target").value = "65";
  ids.get("target").dispatch("input");
  assert.equal(text(rows.children[3].children[4]), "Met");
  const model = probe.current.planner;
  model.paces[0].on_time[1][3] = 0;
  ids.get("budget").value = "0";
  ids.get("budget").dispatch("input");
  assert.match(paceText(), /first miss 1× · a faster pace passed again · over budget/);
  ids.get("scenario").value = "under_offloading";
  ids.get("scenario").dispatch("change");
  assert.equal(ids.get("plan-body").hidden, false);
  assert.equal(ids.get("pace-study").hidden, true);
  assert.equal(ids.get("pace-unavailable").hidden, false);
  assert.equal(rows.children.length, 0);
});

let failed = 0;
for (const [name, fn] of checks) {
  try {
    await fn();
    console.log("ok - " + name);
  } catch (error) {
    failed++;
    console.log("not ok - " + name + "\n  " + String(error.stack ?? error).split("\n").slice(0, 6).join("\n  "));
  }
}
console.log(`${checks.length - failed}/${checks.length} checks passed`);
process.exit(failed ? 1 : 0);
