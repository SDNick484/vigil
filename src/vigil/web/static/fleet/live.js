// The live page: which agent runs are running, waiting, or idle, on which machine.
//
// The server lays the runs out (vigil.fleet.lanes). Part 1 reads its answer, part 2 draws it,
// part 3 writes the same as text, and part 4 keeps it up to date. Text from the server reaches the
// page only as textContent, and never as the name of a class, an element, or an attribute.

const MIN = 60_000;
const SVG = "http://www.w3.org/2000/svg";
const byId = (id) => document.getElementById(id);

// ---- 1. Reading the lanes

const WAITING = {
  permission: ["waiting for permission", "asks permission"],
  question: ["asking a question", "asks a question"],
  reply: ["waiting on a reply", "awaits a reply"],
};
const LIT = { running: "clear", stop: "stop", reply: "caution", unknown: "caution" };

const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const dated = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const at = (time) => clock.format(time);
// With the date once the time alone could be taken for today's.
const when = (time, now) => (now - time > 12 * 60 * MIN ? dated : clock).format(time);
const keyOf = (machine, run) => JSON.stringify([machine, run]);

// A name from a machine, without the characters that turn the direction of the text around them.
const clean = (name) => String(name).replace(/[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, "");
// A name inside a sentence: its own direction, left or right, stays inside.
const aside = (name) => `\u2068${name}\u2069`;

function lasted(ms) {
  if (ms < MIN) return `${Math.max(0, Math.floor(ms / 1000))} s`;
  return ms < 90 * MIN ? `${Math.floor(ms / MIN)} min` : `${(ms / 60 / MIN).toFixed(1)} h`;
}

function readSegment(raw) {
  const waits = raw.state === "requires_action";
  const guess = raw.inferred === true;
  // Red says that a person is needed, so only a reported wait for one gets it.
  // The time between an end of a run and what reopened it.
  if (raw.state === "ended") {
    return { from: Date.parse(raw.start), to: Date.parse(raw.end), kind: "closed", guess: false, words: ["finished", "finished"] };
  }
  const kind = waits ? (guess || raw.waiting_on === "reply" ? "reply" : "stop")
    : raw.state === "running" || raw.state === "idle" ? raw.state : "unknown";
  const words = !waits ? [kind === "unknown" ? "state not known" : kind, kind]
    : Object.hasOwn(WAITING, raw.waiting_on) ? WAITING[raw.waiting_on] : ["waiting on you", "needs you"];
  return {
    from: Date.parse(raw.start), to: Date.parse(raw.end), kind, guess,
    words: guess && kind !== "unknown" ? words.map((word) => `probably ${word}`) : words,
  };
}

// What a run is doing now: the last stretch of its lane that is all in one state.
function present(segments, end) {
  if (end !== null) return { kind: "closed", guess: false, words: ["finished", "finished"], from: end, lit: Infinity };
  let first = segments.length - 1;
  if (first < 0) return { kind: "unknown", guess: true, words: ["state not known", "unknown"], from: null, lit: Infinity };
  const last = segments[first];
  while (first > 0 && segments[first - 1].words[0] === last.words[0]) first -= 1;
  return { ...last, from: segments[first].from, lit: first };
}

// What a run of a silent machine was last known to be doing. Its line goes no further than
// `heard`. A subagent turns unknown some time after its last event: when that is only because the
// machine went silent, it is left out, and what came before it is told.
function lastKnown(segments, heard) {
  const last = segments.at(-1);
  const lapsed = segments.length > 1 && last.kind === "unknown" && last.guess && heard !== null && last.from > heard;
  const kept = lapsed ? segments.slice(0, -1) : segments;
  const state = present(kept, null);
  const words = state.kind === "unknown" ? state.words : [`was ${state.words[0]}`, `was ${state.words[0]}`];
  return { segments: kept, state: { ...state, words, past: state.lit, lit: Infinity, silent: true } };
}

function read(raw) {
  const data = {
    cursor: Number(raw.cursor), start: Date.parse(raw.start), now: Date.parse(raw.now),
    machines: raw.machines.map((key) => {
      const name = String(key);
      const contact = Object.hasOwn(raw.contact ?? {}, name) ? raw.contact[name] : {};
      const heard = Date.parse(contact.at ?? "");
      const unverified = Object.hasOwn(raw.unverified ?? {}, name) ? raw.unverified[name].map(clean) : [];
      return { key: name, name: clean(name), lanes: [], unverified, silent: contact.silent === true, heard: Number.isFinite(heard) ? heard : null };
    }),
  };
  if (![data.cursor, data.start, data.now].every(Number.isFinite)) throw new Error("not lanes");
  const machines = new Map(data.machines.map((machine) => [machine.key, machine]));
  const lanes = new Map();
  for (const lane of raw.lanes) {
    const segments = lane.segments.map(readSegment)
      .filter((segment) => Number.isFinite(segment.from) && Number.isFinite(segment.to));
    const end = lane.end === null ? null : Date.parse(lane.end);
    const start = Date.parse(lane.start);
    if (!Number.isFinite(start) || (end !== null && !Number.isFinite(end))) continue;
    const machine = machines.get(lane.machine);
    if (!machine) continue;
    const known = machine.silent && end === null ? lastKnown(segments, machine.heard)
      : { segments, state: present(segments, end) };
    const entry = {
      key: keyOf(lane.machine, lane.run), machine, label: clean(lane.label),
      id: clean(lane.run).slice(0, 8), child: lane.depth > 0 || lane.parent !== null, parent: null,
      start, end, more: Number(lane.hidden_children) || 0, ...known,
    };
    lanes.set(entry.key, entry);
    machine.lanes.push(entry);
  }
  for (const link of raw.links) {
    const child = lanes.get(keyOf(link.machine, link.child));
    if (child) child.parent = lanes.get(keyOf(link.machine, link.parent)) ?? null;
  }
  for (const machine of data.machines) {
    // How far a silent machine's lines go. A state can arrive a moment after the last contact.
    const latest = machine.lanes.map((lane) => lane.segments.at(-1)?.from ?? data.start);
    machine.until = machine.silent && machine.heard !== null ? Math.max(machine.heard, ...latest) : null;
    for (const lane of machine.lanes) lane.until = lane.end === null ? machine.until : null;
  }
  data.lanes = [...lanes.values()];
  return data;
}

function sinceText(state, data) {
  if (state.from === null || state.silent) return "";
  if (state.kind === "closed") return ` ${at(state.from)}`;
  return ` ${state.from <= data.start ? "over " : ""}${lasted(data.now - state.from)}`;
}

// Reported and probable states are counted apart, so that a guess is never told as a fact.
const COUNTED = [
  ["running", false, "running"], ["running", true, "probably running"],
  ["reply", false, "waiting on a reply"], ["reply", true, "probably waiting"],
  ["idle", false, "idle"], ["idle", true, "probably idle"], ["unknown", true, "not known"],
];

function summary(data) {
  const heard = data.machines.filter((machine) => !machine.silent).flatMap((machine) => machine.lanes);
  const needed = heard.filter((lane) => lane.state.kind === "stop");
  const counts = COUNTED.map(([kind, guess, words]) => {
    const count = heard.filter(({ state }) => state.kind === kind && (kind === "unknown" || state.guess === guess)).length;
    return count ? `${count} ${words}` : "";
  }).filter(Boolean).join(", ");
  const silent = data.machines
    .filter((machine) => machine.silent && machine.lanes.some((lane) => lane.end === null))
    .map(({ name, heard: last }) => ({ name, since: last === null ? "" : when(last, data.now) }));
  return headline(needed.map(({ label, machine }) => ({ label, machine: machine.name })), counts, silent);
}

// The page's first line: who needs a person, then how many are in each state, then the machines
// that are not heard from.
function headline(needed, counts, silent) {
  const who = needed.length === 0 ? "" : needed.length === 1
    ? `${aside(needed[0].label)} on ${aside(needed[0].machine)} needs you` : `${needed.length} agents need you`;
  const quiet = silent.map(({ name, since }) => `${aside(name)} has not been heard from${since && ` since ${since}`}`);
  return [who, counts, ...quiet].filter(Boolean).join(". ") || "Nothing is running";
}

const needsYou = (data) => data.machines.some((machine) => !machine.silent && machine.lanes.some((lane) => lane.state.kind === "stop"));

// ---- 2. Drawing

const px = (value) => {
  const number = Number(value);
  return Number.isFinite(number) ? Math.round(number * 10) / 10 : 0;
};
// A path whose every number has been through px.
const path = (parts, ...numbers) => String.raw({ raw: parts }, ...numbers.map(px));

function svg(parent, name, attributes, text) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) {
    node.setAttribute(key, typeof value === "number" ? px(value) : value);
  }
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}

// Text no wider than `width`, cut short when it must be. Returns the width it takes.
function fit(parent, attributes, text, width) {
  const node = svg(parent, "text", attributes, text);
  if (node.getComputedTextLength() > width) {
    const letters = [...text];
    let few = 0;
    let many = letters.length;
    while (few < many) {
      const half = Math.ceil((few + many) / 2);
      node.textContent = `${letters.slice(0, half).join("").trimEnd()}\u2026`;
      if (node.getComputedTextLength() > width) many = half - 1; else few = half;
    }
    node.textContent = few ? `${letters.slice(0, few).join("").trimEnd()}\u2026` : "";
    svg(node, "title", {}, text);
  }
  return node.getComputedTextLength();
}

// The width of a line says the state, crossbars that a person is needed, dashes that it is a guess,
// and dots that it is not known.
const WIDTH = { running: 6, idle: 2, stop: 3.5, reply: 3.5, unknown: 5 };

function track(parent, d, kind, guess, color) {
  const line = { class: `line ${color}`, d, "stroke-width": WIDTH[kind] };
  if (kind === "unknown") svg(parent, "path", { ...line, "stroke-dasharray": "0.1 8", "stroke-linecap": "round" });
  else svg(parent, "path", guess ? { ...line, "stroke-dasharray": "9 5" } : line);
  if (kind === "stop") svg(parent, "path", { ...line, "stroke-width": 11, "stroke-dasharray": "2 6" });
}

function lamp(parent, { kind, guess, silent }, x, y, r) {
  const look = silent ? { class: "husk", fill: "url(#hatch)" }
    : { class: `lamp ${LIT[kind] ?? ""}${guess ? " guess" : ""}` };
  if (kind === "stop" || kind === "reply") {
    svg(parent, "rect", { ...look, x: x - r, y: y - r, width: 2 * r, height: 2 * r });
    if (kind === "stop" && !silent) svg(parent, "path", { class: "glyph", d: path`M${x} ${y - r / 2}V${y + r / 2}` });
  } else if (kind === "unknown") {
    const s = r + 2;
    svg(parent, "path", { ...look, d: path`M${x} ${y - s}l${s} ${s}l${-s} ${s}l${-s} ${-s}z` });
  } else if (kind !== "closed") {
    svg(parent, "circle", { ...look, cx: x, cy: y, r });
  }
}

const DESKTOP = {
  side: 340, left: 16, corner: 8, squeeze: 0.38, lamp: 20, name: 18, clock: "t34",
  head: 64, machine: 36, main: 56, child: 27, closed: 30, pad: 12,
};
const PHONE = {
  side: 176, left: 8, corner: 5, squeeze: 0.24, lamp: 13, name: 13, clock: "t26",
  head: 62, machine: 30, main: 46, child: 36, closed: 36, pad: 6,
};
const RECENT = 30 * MIN;

// When each branch was first seen, so that it is drawn in only once.
let branches = null;

// Small text, with no color, for a harness in a version that vigil was not verified with. Returns
// the width it takes.
function markUnverified(art, { unverified }, x, y, room) {
  if (!unverified.length || room <= 0) return 0;
  return fit(art, { class: "t11 quiet over", x, y }, `${unverified.join(", ")}: unverified version`, room);
}

function draw(data) {
  const panel = byId("panel");
  const art = byId("art");
  const width = panel.clientWidth;
  const phone = window.innerWidth <= 720;
  const size = phone ? PHONE : DESKTOP;
  const plot = width - size.side; // where the present is
  const lampX = plot + size.lamp;
  const nameX = lampX + size.name;
  const room = width - nameX - (phone ? 6 : 14);
  art.replaceChildren();
  byId("empty").hidden = data.lanes.length > 0;

  // The last half hour is large, and all before it is squeezed to the left of a double seam.
  const early = Math.max(0, data.now - RECENT - data.start);
  const cut = data.now - RECENT;
  const joint = early ? size.left + (plot - size.left) * size.squeeze : size.left;
  const X = (time) => (time >= cut
    ? joint + ((plot - joint) * (Math.min(time, data.now) - cut)) / RECENT
    : size.left + ((joint - size.left) * Math.max(0, time - data.start)) / early);

  // Rows
  let y = size.head;
  const rows = new Map();
  for (const machine of data.machines) {
    machine.top = y;
    y += size.machine;
    for (const lane of machine.lanes) {
      const height = lane.child ? size.child : lane.state.kind === "closed" ? size.closed : size.main;
      rows.set(lane, { y: y + height / 2, order: rows.size });
      y += height;
    }
    machine.bottom = y;
    y += size.pad;
  }
  panel.style.minHeight = rows.size ? `${px(y + 4)}px` : "";
  const tall = Math.max(y, panel.clientHeight);
  art.setAttribute("width", px(width));
  art.setAttribute("height", px(tall));

  // Time
  const figures = [];
  const figure = (time) => {
    const x = X(time);
    const node = svg(art, "text", { class: "t12 quiet", x, y: size.head - 14, "text-anchor": "middle" }, at(time));
    const half = node.getComputedTextLength() / 2 + 5;
    if (x - half < 0 || x + half > plot || figures.some(([a, b]) => x + half > a && x - half < b)) node.remove();
    else figures.push([x - half, x + half]);
  };
  const seams = (from, to) => {
    const scale = (X(to) - X(from)) / ((to - from) / MIN);
    const step = ([1, 5, 10, 15, 30].find((minutes) => minutes * scale >= 64) ?? 60) * MIN;
    const zone = new Date(to).getTimezoneOffset() * MIN; // so that hours fall on local hours
    for (let time = Math.ceil((from - zone) / step) * step + zone; time < to; time += step) {
      svg(art, "path", { class: "seam", d: path`M${X(time)} ${size.head - 6}V${tall}` });
      figure(time);
    }
  };
  if (early) {
    svg(art, "path", { class: "joint", d: path`M${joint - 2} ${size.head - 6}V${tall}M${joint + 2} ${size.head - 6}V${tall}` });
    figure(cut);
    if (!phone) svg(art, "text", { class: "t12 quiet", x: size.left, y: 22 }, "Earlier, smaller scale");
  }
  svg(art, "text", { class: "t12 quiet", x: joint, y: 22 }, "Last 30 min");
  seams(Math.max(cut, data.start), data.now);
  if (early) seams(data.start, cut);
  svg(art, "path", { class: "now", d: path`M${plot} ${size.head - 6}V${tall}` });
  svg(art, "text", { class: size.clock, x: plot + (phone ? 8 : 12), y: phone ? 40 : 44 }, at(data.now));

  const hatch = svg(svg(art, "defs", {}), "pattern", {
    id: "hatch", width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)",
  });
  svg(hatch, "path", { class: "hatch", d: "M0 0V7" });

  data.machines.forEach((machine, index) => {
    if (index) svg(art, "path", { class: "border", d: path`M0 ${machine.top}H${width}` });
    const line = machine.top + size.machine / 2 + 6;
    const took = fit(art, { class: "t16 over", x: size.left, y: line }, machine.name, (plot - size.left) * (machine.silent ? 0.4 : 1));
    const gap = phone ? 8 : 14;
    let x = size.left + took + gap;
    const marked = markUnverified(art, machine, x, line, plot - 4 - x);
    if (marked) x += marked + gap;
    if (!machine.silent) return;
    const last = machine.heard === null ? "not heard from" : `last heard ${when(machine.heard, data.now)}`;
    fit(art, { class: `${phone ? "t11" : "t13"} quiet over`, x, y: line }, last, plot - 4 - x);
    if (machine.until === null) return;
    // From the last contact on there is nothing to draw, and the hatching says so.
    const from = Math.max(size.left, X(machine.until));
    const top = machine.top + size.machine;
    svg(art, "rect", { fill: "url(#hatch)", x: from, y: top, width: Math.max(3, plot - from), height: machine.bottom - top });
  });

  const under = svg(art, "g", {});
  const lines = svg(art, "g", {});
  const marks = svg(art, "g", {});

  // Branches: down from the parent's line at the time the child started, with cut corners.
  const full = size.corner;
  const heads = new Map(); // where each lane's own line starts
  const risers = new Map(); // the last branch off each lane
  const seen = branches ?? new Map();
  for (const lane of [...rows.keys()].sort((a, b) => a.start - b.start || rows.get(a).order - rows.get(b).order)) {
    const row = rows.get(lane);
    const up = lane.parent && rows.get(lane.parent);
    if (!up || up.order >= row.order) { heads.set(lane, Math.min(X(lane.start), plot - 4)); continue; }
    // Never past the present, however lately the parent started.
    let x = Math.min(Math.max(X(lane.start) - full, (heads.get(lane.parent) ?? 0) + 3), plot - 4);
    // Branches within a few pixels of each other share one.
    if (x - (risers.get(lane.parent) ?? -Infinity) < 7) x = risers.get(lane.parent);
    risers.set(lane.parent, x);
    const c = Math.min(full, (plot - x) / 2);
    const head = Math.max(X(lane.start), x + 2 * c);
    heads.set(lane, head);
    if (!seen.has(lane.key)) seen.set(lane.key, branches ? performance.now() : -Infinity);
    const age = performance.now() - seen.get(lane.key);
    const branch = svg(under, "path", {
      class: `line ${lane.state.kind === "closed" || lane.state.silent ? "closed" : ""}${age < 600 ? " fresh" : ""}`,
      d: path`M${x} ${up.y}l${c} ${c}V${row.y - c}l${c} ${c}H${head}`, "stroke-width": 2,
    });
    if (age < 600) {
      branch.setAttribute("pathLength", 1);
      branch.style.animationDelay = `${px(-age)}ms`;
    }
    // A break where it passes under the line of another run, so that it does not seem to join it.
    for (const [other, { y: line, order }] of rows) {
      if (order <= up.order || order >= row.order || heads.get(other) === undefined) continue;
      const stop = X(other.end ?? other.until ?? data.now);
      if (heads.get(other) < x + c && stop > x + c) {
        svg(under, "path", { class: "gap", d: path`M${x + c - 5} ${line}h10`, "stroke-width": 14 });
      }
    }
  }
  branches = new Map([...seen].filter(([key]) => data.lanes.some((lane) => lane.key === key)));

  for (const [lane, { y: line }] of rows) {
    const { state } = lane;
    const closed = state.kind === "closed";
    const dim = closed || state.silent;
    const head = heads.get(lane);
    lane.segments.forEach((segment, index) => {
      if (segment.kind === "closed") {
        // Nothing to draw but the end before it, unless that was before the window.
        const x = Math.max(X(segment.from), head);
        if (segment.from > data.start) svg(marks, "path", { class: "line closed", d: path`M${x} ${line - 7}V${line + 7}`, "stroke-width": 3 });
        return;
      }
      const color = dim ? "closed" : index >= state.lit ? LIT[segment.kind] ?? "" : "";
      const from = Math.max(head, X(segment.from));
      const live = !closed && index === lane.segments.length - 1;
      const to = live && lane.until === null ? lampX
        : Math.max(X(live ? lane.until : segment.to), from + 1);
      track(lines, path`M${from} ${line}H${to}`, segment.kind, segment.guess, color);
      if (segment.kind === "stop" || segment.kind === "reply") {
        svg(marks, "rect", { class: `mark ${color}`, x: from - 4.5, y: line - 4.5, width: 9, height: 9 });
      }
    });
    if (closed) {
      const x = Math.max(X(lane.end), head);
      svg(marks, "path", { class: "line closed", d: path`M${x} ${line - 7}V${line + 7}`, "stroke-width": 3 });
    }
    lamp(marks, state, lampX, line, lane.child ? 6.5 : 8);
    name(art, lane, data, { x: nameX, y: line, room, phone });
  }
}

function name(art, lane, data, { x, y, room, phone }) {
  const closed = lane.state.kind === "closed";
  const more = lane.more ? (phone ? `, +${lane.more} done` : `, ${lane.more} more finished`) : "";
  const words = lane.state.words[lane.child || phone ? 1 : 0] + sinceText(lane.state, data) + more;
  const quiet = closed || lane.state.silent ? " quiet" : "";
  let top = y;
  let left = room;
  if (phone || (!lane.child && !closed)) {
    // Two lines: the name, and what it is doing.
    top = phone ? y - 2 : y - 3;
    fit(art, { class: (phone ? "t11" : "t13") + quiet, x, y: phone ? y + 11 : y + 15 }, words, room);
  } else {
    top = y + 5;
    left -= fit(art, { class: `t13${quiet}`, x: x + room, y: top, "text-anchor": "end" }, words, room * 0.65) + 12;
  }
  const type = phone ? "t12" : lane.child || closed ? "t14" : "t16";
  const took = fit(art, { class: type + quiet, x, y: top }, lane.label, left);
  const id = svg(art, "text", { class: `${type} quiet`, x: x + took + 7, y: top }, lane.id);
  if (took + 7 + id.getComputedTextLength() > left) id.remove();
}

function drawKey() {
  const entries = [
    ["Running", "running", false], ["Idle", "idle", false], ["Needs you", "stop", false],
    ["Waiting on a reply", "reply", false], ["Not known", "unknown", true],
    ["Dashed: probably, not reported", "running", true],
    ["Hatched: machine not heard from", null, false],
  ];
  for (const [text, kind, guess] of entries) {
    const item = document.createElement("li");
    const picture = svg(item, "svg", { viewBox: "0 0 44 18", "aria-hidden": "true" });
    if (kind === null) {
      svg(picture, "rect", { fill: "url(#hatch)", x: 0, y: 2, width: 44, height: 14 });
      item.append(text);
      byId("key").append(item);
      continue;
    }
    track(picture, "M0 9H32", kind, guess, LIT[kind] ?? "");
    lamp(picture, { kind, guess }, 34, 9, 6.5);
    item.append(text);
    byId("key").append(item);
  }
}

// ---- 3. The same as text, for who does not see the drawing

let written = "";

function write(data) {
  const silent = new Map(data.machines.filter((machine) => machine.silent)
    .map((machine) => [machine, machine.heard === null ? ", not heard from" : `, last heard ${when(machine.heard, data.now)}`]));
  const cells = data.lanes.map((lane) => [
    aside(lane.machine.name) + (silent.get(lane.machine) ?? "") + (lane.machine.unverified.length ? ", unverified version" : ""),
    `${aside(lane.label)} ${lane.id}`,
    lane.parent ? `${aside(lane.parent.label)} ${lane.parent.id}` : "",
    lane.state.words[0] + (lane.more ? `, ${lane.more} more finished` : ""),
    lane.state.from === null ? "" : (lane.state.kind !== "closed" && lane.state.from <= data.start ? "before " : "") + at(Math.max(lane.state.from, data.start)),
    lane.segments.slice(0, lane.state.past ?? lane.state.lit).map((segment) => `${segment.words[0]} from ${at(segment.from)}`).join(", "),
  ]);
  const text = JSON.stringify(cells);
  if (text === written) return; // Left alone, so that a reader keeps its place.
  written = text;
  byId("rows").replaceChildren(...cells.map((row) => {
    const line = document.createElement("tr");
    line.append(...row.map((cell) => {
      const node = document.createElement("td");
      node.textContent = cell;
      return node;
    }));
    return line;
  }));
}

// ---- 4. Keeping it up to date

const GAP = 250; // the least time between two reads of the lanes
const IDLE = 30_000; // read them this often with no news, so that the time axis moves on
const RETRY = 5_000;
const OFF = 60_000;
const POLL = 5_000;

// The stream can fail without a word: a proxy may hold back all it sends, or all but its start.
const MAX_ERRORS = 3;
const OPEN_WITHIN = 10_000;
const TOLD_WITHIN = 5_000;
const STREAM_AGAIN = 5 * MIN;

// Whether a read of the lanes found news that the stream has not told of.
const isBehind = (told, found) => found > told;

// Whether to give up on the stream and poll: it is closed for good, it keeps failing, it has been
// `opening` for too long, or it is open and has been `behind` for too long. Both are times in
// milliseconds, and null when it is not so.
const givesUp = ({ closed, errors, opening, behind }) => closed || errors >= MAX_ERRORS
  || (opening !== null && opening >= OPEN_WITHIN) || (behind !== null && behind >= TOLD_WITHIN);

// Whether a page that polls should try the stream again, `since` milliseconds after it gave up.
const triesAgain = (since) => since >= STREAM_AGAIN;

// Where that try starts: one before the last news, so that a stream that works tells it at once.
const tryFrom = (cursor) => Math.max(0, cursor - 1);

let data = null;

function tell(title, notice, state) {
  if (byId("summary").textContent !== title) byId("summary").textContent = title;
  if (byId("notice").textContent !== notice) byId("notice").textContent = notice;
  byId("summary").classList.toggle("needed", state === "live" && needsYou(data));
  byId("panel").classList.toggle("stale", state === "stale");
  byId("panel").hidden = byId("key").hidden = data === null;
}

function show(title, notice, state) {
  tell(title, notice, state);
  if (data === null) return;
  write(data);
  draw(data);
}

function notDrawn(error) {
  console.warn("vigil: could not show the lanes:", error);
  tell(byId("summary").textContent, "Something went wrong while drawing, so this may be old or incomplete. Trying again every few seconds. If this goes on, reload the page.", "stale");
}

function redraw() {
  if (data === null) return;
  try { draw(data); } catch (error) { notDrawn(error); }
}

// There are no lanes here. Everything stops but a read once a minute, which starts it again.
function off() {
  stopStream();
  stopPolling();
  data = null;
  written = "";
  byId("rows").replaceChildren();
  show("The live view is off", "To turn it on, set enabled = true under [fleet] in vigil's config file (config.toml), then restart vigil.", "off");
  due = Infinity;
  loadIn(OFF);
}

// Reads the lanes and shows them. Returns how long to wait before the next time.
async function load() {
  let answer;
  try {
    answer = await fetch("/api/v1/lanes", { cache: "no-store", signal: AbortSignal.timeout(15_000) });
    if (answer.ok) data = read(await answer.json());
  } catch (error) {
    console.warn("vigil: could not read the lanes:", error);
    answer = null;
  }
  if (answer?.ok) {
    if (!source && !polls) listen(data.cursor);
    compare();
    show(summary(data), "", "live");
    return IDLE;
  }
  if (answer?.status === 404) {
    off();
    return OFF;
  }
  const last = data ? ` This is what it last said, at ${at(data.now)}.` : "";
  show(data ? byId("summary").textContent : "Live", answer?.status === 401
    ? `You are signed out. Reload the page to sign in.${last}`
    : `Cannot reach vigil.${last} Trying again every few seconds. If this goes on, reload the page.`, "stale");
  return RETRY;
}

let timer = 0;
let due = Infinity;
let loading = false;
let again = false;

function loadIn(delay) {
  if (performance.now() + delay >= due) return;
  clearTimeout(timer);
  due = performance.now() + delay;
  timer = setTimeout(reload, delay);
}

async function reload() {
  clearTimeout(timer);
  due = Infinity;
  if (loading) { again = true; return; }
  loading = true;
  again = false;
  let next = RETRY;
  try {
    next = await load();
  } catch (error) {
    notDrawn(error);
  } finally {
    loading = false;
    loadIn(again ? GAP : next);
  }
}

let source = null;
let stream = null; // of `source`: the last cursor it told, its errors, and since when it is opening or behind
let polls = 0;
let gaveUp = 0;

function listen(after) {
  source = new EventSource(`/api/v1/stream?after=${after}`);
  stream = { told: after, errors: 0, opening: performance.now(), behind: null };
  source.onopen = () => { stream.opening = null; compare(); };
  source.onmessage = (event) => {
    stream.told = Number(event.lastEventId);
    stream.errors = 0;
    compare();
    stopPolling(); // It delivers, so nothing else is needed.
    loadIn(GAP);
  };
  source.onerror = () => {
    stream.errors += 1;
    stream.opening ??= performance.now();
    stream.behind = null;
    watch();
  };
}

// Notes since when the stream is behind, once it is open.
function compare() {
  if (!source || !data) return;
  const behind = stream.opening === null && isBehind(stream.told, data.cursor);
  stream.behind = behind ? stream.behind ?? performance.now() : null;
}

function watch() {
  const now = performance.now();
  const since = (time) => (time === null ? null : now - time);
  if (source) {
    const closed = source.readyState === EventSource.CLOSED;
    if (!givesUp({ closed, errors: stream.errors, opening: since(stream.opening), behind: since(stream.behind) })) return;
    stopStream();
    gaveUp = now;
    polls ||= setInterval(poll, POLL);
  } else if (polls && data && triesAgain(now - gaveUp)) {
    listen(tryFrom(data.cursor));
  }
}

function stopStream() {
  source?.close();
  source = null;
}

function stopPolling() {
  clearInterval(polls);
  polls = 0;
}

// The stream does not reach this page, so ask for the cursor instead.
async function poll() {
  try {
    const answer = await fetch("/api/v1/fleet/cursor", { cache: "no-store", signal: AbortSignal.timeout(POLL) });
    if (answer.status === 404) off();
    else if (answer.ok && (await answer.json()).cursor !== data?.cursor) loadIn(GAP);
  } catch {
    loadIn(GAP); // which says what is wrong
  }
}

drawKey();
reload();
setInterval(watch, 1_000);
let width = 0;
new ResizeObserver(() => {
  if (width === window.innerWidth) return;
  width = window.innerWidth;
  redraw();
}).observe(document.body);
document.fonts.load('14px "B612"').then(redraw);
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadIn(0); });
