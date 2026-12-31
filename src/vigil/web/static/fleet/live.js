// The live page: which agent runs are running, waiting, or idle, on which machine.
//
// The server lays the runs out (vigil.fleet.lanes) and says which need a person (vigil.fleet.needs),
// and lanes.js reads its answers. Part 1 draws the lanes, part 2 writes the list and the lanes as
// text, and part 3 keeps them up to date.

import { follow } from "./feed.js";
import {
  awake, cardOf, caveats, foldWords, loops, marksOf, read, rowsOf, sinceText, sleepText, summary,
} from "./lanes.js";
import { MIN, aside, at, byId, fit, path, px, svg, when } from "./panel.js";

// ---- 1. Drawing

const LIT = { running: "clear", reply: "caution", unknown: "caution" };
// Red is for what is on the list, and nothing else: a wait that has only just begun is not on it yet.
const lit = (kind, need) => (kind === "stop" ? (need ? "stop" : "caution") : LIT[kind] ?? "");

// The width of a line says the state, crossbars that a person is needed, dashes that it is a guess,
// and dots that it is not known. Two rails are a worker's: another agent has the work.
const WIDTH = { running: 6, idle: 2, stop: 3.5, reply: 3.5, unknown: 5 };

function track(parent, d, kind, guess, color, worker = false) {
  const width = WIDTH[kind] + (worker ? 2 : 0);
  const line = { class: `line ${color}`, d, "stroke-width": width };
  if (kind === "unknown") svg(parent, "path", { ...line, "stroke-dasharray": "0.1 8", "stroke-linecap": "round" });
  else svg(parent, "path", guess ? { ...line, "stroke-dasharray": "9 5" } : line);
  if (worker && kind !== "unknown") svg(parent, "path", { class: "core", d, "stroke-width": width - 3 });
  if (kind === "stop") svg(parent, "path", { ...line, "stroke-width": 11, "stroke-dasharray": "2 6" });
}

// What a run is doing now. One that is on the list has the list's mark, whatever its line says: a
// red square, or a dashed one for a guess.
function lamp(parent, { kind, guess, silent }, need, x, y, r) {
  if (need) kind = "stop";
  const look = silent ? { class: "husk", fill: "url(#hatch)" }
    : { class: `lamp ${need ?? `${lit(kind, need)}${guess ? " guess" : ""}`}` };
  if (kind === "stop" || kind === "reply") {
    svg(parent, "rect", { ...look, x: x - r, y: y - r, width: 2 * r, height: 2 * r });
    if (need === "stop") svg(parent, "path", { class: "glyph", d: path`M${x} ${y - r / 2}V${y + r / 2}` });
  } else if (kind === "unknown") {
    const s = r + 2;
    svg(parent, "path", { ...look, d: path`M${x} ${y - s}l${s} ${s}l${-s} ${s}l${-s} ${-s}z` });
  } else if (kind !== "closed") {
    svg(parent, "circle", { ...look, cx: x, cy: y, r });
  }
}

const DESKTOP = {
  side: 340, left: 16, corner: 8, squeeze: 0.38, lamp: 20, name: 18, clock: "t34",
  head: 64, machine: 36, main: 56, child: 27, closed: 30, loop: 16, pad: 12,
};
const PHONE = {
  side: 176, left: 8, corner: 5, squeeze: 0.24, lamp: 13, name: 13, clock: "t26",
  head: 62, machine: 30, main: 50, child: 36, closed: 36, loop: 10, pad: 6,
};
const RECENT = 30 * MIN;

// When each run was first seen, so that its branch is drawn in only once.
let branches = null;

// The keys of the runs whose finished children are unfolded.
const opened = new Set();

// The caveats are small text with no color. Returns the width it takes.
function markCaveats(art, machine, x, y, room) {
  const text = caveats(machine).join("; ");
  if (!text || room <= 0) return 0;
  return fit(art, { class: "t11 quiet over", x, y }, text, room);
}

function draw(data) {
  const panel = byId("panel");
  const art = byId("art");
  const width = panel.clientWidth;
  const phone = window.innerWidth <= 720;
  const size = phone ? PHONE : DESKTOP;
  // Where the present is. With room to spare, the names get more of it.
  const plot = width - size.side - (width >= 1100 ? 44 : 0);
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
    for (const row of rowsOf(machine.lanes, opened)) {
      const { lane } = row;
      const own = lane.child ? size.child : lane.state.kind === "closed" ? size.closed : size.main;
      // A main run's row has the room for a loop over its line. The others get it.
      const lift = row.folded.length && own < size.main ? size.loop : 0;
      rows.set(lane, { ...row, y: y + lift + own / 2, order: rows.size });
      y += lift + own;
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
    const marked = markCaveats(art, machine, x, line, plot - 4 - x);
    if (marked) x += marked + gap;
    const top = machine.top + size.machine;
    const away = (from, to) => svg(art, "rect", {
      fill: "url(#hatch)", x: from, y: top, width: Math.max(3, to - from), height: machine.bottom - top,
    });
    for (const sleep of machine.sleeps) away(X(sleep.from), X(sleep.to));
    if (!machine.silent) {
      const slept = sleepText(machine.sleeps, data.now);
      if (slept && plot - 4 - x > 60) fit(art, { class: `${phone ? "t11" : "t13"} quiet over`, x, y: line }, slept, plot - 4 - x);
      return;
    }
    const last = machine.heard === null ? "not heard from" : `last heard ${when(machine.heard, data.now)}`;
    fit(art, { class: `${phone ? "t11" : "t13"} quiet over`, x, y: line }, last, plot - 4 - x);
    if (machine.until === null) return;
    // From the last contact on there is nothing to draw, and the hatching says so.
    away(Math.max(size.left, X(machine.until)), plot);
  });

  const under = svg(art, "g", {});
  const lines = svg(art, "g", {});
  const marks = svg(art, "g", {});

  // Branches: down from the parent's line at the time the child started, with cut corners. Each is
  // one path. The server puts the newest child nearest to its parent, so on its way down a branch
  // meets the line of no other run.
  const full = size.corner;
  const heads = new Map(); // where each lane's own line starts
  const risers = new Map(); // the last branch off each lane
  const time = performance.now();
  const seen = branches ?? new Map();
  for (const { key } of data.lanes) if (!seen.has(key)) seen.set(key, branches ? time : -Infinity);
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
    const age = time - seen.get(lane.key);
    const dim = (lane.state.kind === "closed" && !lane.worker) || lane.state.silent ? "closed" : "";
    const d = path`M${x} ${up.y}l${c} ${c}V${row.y - c}l${c} ${c}H${head}`;
    const branch = svg(under, "path", { class: `line ${dim}${age < 600 ? " fresh" : ""}`, d, "stroke-width": lane.worker ? 6 : 2 });
    if (age < 600) {
      branch.setAttribute("pathLength", 1);
      branch.style.animationDelay = `${px(-age)}ms`;
    }
    if (!lane.worker) continue;
    svg(under, "path", { class: "core", d, "stroke-width": 3 });
    svg(marks, "path", { class: `handoff ${dim}`, d: path`M${x} ${up.y - 8}l8 8l-8 8l-8 -8z` });
  }
  branches = new Map(data.lanes.map(({ key }) => [key, seen.get(key)]));

  for (const [lane, row] of rows) {
    const { state } = lane;
    const line = row.y;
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
      const color = dim ? "closed" : index >= state.lit ? lit(segment.kind, lane.need) : "";
      const live = !closed && index === lane.segments.length - 1;
      const until = live ? lane.until ?? data.now : segment.to;
      // A machine that slept did nothing, so its lines have a gap. Hatching fills it.
      const parts = awake(segment.from, until, lane.machine.sleeps).map(([from, to]) => {
        const start = Math.max(head, X(from));
        const end = live && lane.until === null && to === until ? lampX : Math.max(X(to), start + 1);
        return path`M${start} ${line}H${end}`;
      });
      if (parts.length) track(lines, parts.join(""), segment.kind, segment.guess, color, lane.worker);
      if (segment.kind === "stop" || segment.kind === "reply") {
        svg(marks, "rect", { class: `mark ${color}`, x: Math.max(head, X(segment.from)) - 4.5, y: line - 4.5, width: 9, height: 9 });
      }
    });
    if (closed) {
      const x = Math.max(X(lane.end), head);
      svg(marks, "path", { class: "line closed", d: path`M${x} ${line - 7}V${line + 7}`, "stroke-width": 3 });
    }
    for (const { a, b, count } of loops(row.folded, X)) {
      const end = Math.max(Math.min(b, closed ? X(lane.end) : plot), a + 22);
      svg(under, "path", { class: `line ${dim ? "closed" : ""}`, d: path`M${a} ${line}l9 -9H${end - 9}l9 9`, "stroke-width": 2 });
      svg(marks, "text", { class: `${phone ? "t11" : "t12"} quiet over`, x: (a + end) / 2, y: line - 13, "text-anchor": "middle" }, String(count));
    }
    lamp(marks, state, lane.need, lampX, line, lane.child ? 6.5 : 8);
  }

  const took = drawFolds([...rows.values()], phone);
  for (const [lane, row] of rows) {
    const button = took.get(lane.key);
    name(art, lane, data, { x: nameX, y: row.y, room: room - (button ? button + 10 : 0), phone, more: button ? 0 : lane.more });
  }
  drawKey(marksOf(data, [...rows.values()]));
}

// The buttons that unfold and fold a row, each beside its name. They are kept from one drawing to
// the next, so that the one in use keeps its focus. Returns the width of each by its lane's key.
const buttons = new Map();
function drawFolds(rows, phone) {
  const box = byId("folds");
  const took = new Map();
  let next = box.firstElementChild;
  for (const row of rows.filter(({ done }) => done > 0)) {
    const { key } = row.lane;
    let button = buttons.get(key);
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.addEventListener("click", () => {
        if (!opened.delete(key)) opened.add(key);
        redraw();
      });
      buttons.set(key, button);
    }
    if (button === next) next = next.nextElementSibling;
    else {
      const used = document.activeElement === button;
      box.insertBefore(button, next);
      if (used) button.focus({ preventScroll: true });
    }
    const words = foldWords(row, phone);
    if (button.textContent !== words.text) button.textContent = words.text;
    button.setAttribute("aria-label", words.name);
    button.setAttribute("aria-expanded", String(row.opened));
    button.style.top = `${px(row.y)}px`;
    took.set(key, 0);
  }
  for (const [key, button] of buttons) {
    if (took.has(key)) took.set(key, button.offsetWidth);
    else { button.remove(); buttons.delete(key); opened.delete(key); }
  }
  return took;
}

function name(art, lane, data, { x, y, room, phone, more: hidden }) {
  const closed = lane.state.kind === "closed";
  const more = hidden ? (phone ? `, +${hidden} done` : `, ${hidden} more finished`) : "";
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

// The key: each mark that is drawn now, with its words. The last two are pictures of their own.
const KEY = [
  ["running", "Running", "running"], ["idle", "Idle", "idle"], ["stop", "Needs you", "stop", "stop"],
  ["maybe", "May need you", "running", "maybe"], ["reply", "Waiting on a reply, or in a menu", "reply"],
  ["unknown", "Not known", "unknown"], ["guess", "Dashed: probably, not reported", "running"],
  ["closed", "Finished", "running"], ["worker", "Handed to a worker", "running"],
  ["folded", "Finished subagents, folded"], ["away", "Machine asleep, or not heard from"],
];
let keyed = "";

function drawKey(marks) {
  const entries = KEY.filter(([mark]) => marks.has(mark));
  const text = entries.map(([mark]) => mark).join();
  if (text === keyed) return;
  keyed = text;
  byId("key").replaceChildren(...entries.map(([mark, words, kind, need = null]) => {
    const item = document.createElement("li");
    const picture = svg(item, "svg", { viewBox: "0 0 44 18", "aria-hidden": "true" });
    if (mark === "away") svg(picture, "rect", { fill: "url(#hatch)", x: 0, y: 2, width: 44, height: 14 });
    else if (mark === "folded") svg(picture, "path", { class: "line", d: "M0 14H44M8 14l9 -9H27l9 9", "stroke-width": 2 });
    else if (mark === "closed") {
      svg(picture, "path", { class: "line closed", d: "M0 9H34", "stroke-width": WIDTH.running });
      svg(picture, "path", { class: "line closed", d: "M34 2V16", "stroke-width": 3 });
    } else if (mark === "worker") {
      track(picture, "M8 9H44", kind, false, "", true);
      svg(picture, "path", { class: "handoff", d: "M8 1l8 8l-8 8l-8 -8z" });
    } else {
      const guess = mark === "guess" || kind === "unknown";
      if (mark !== "maybe") track(picture, "M0 9H32", kind, guess, lit(kind, need));
      lamp(picture, { kind, guess }, need, mark === "maybe" ? 22 : 34, 9, 6.5);
    }
    item.append(words);
    return item;
  }));
}

// ---- 2. The list, and the lanes as text for who does not see the drawing

let listed = "";

// A card for each item: why it is there, which agent it is, since when, and how certain that is. On
// a phone its time stands in a band down its side, which is filled red only for what is reported.
function list(data) {
  const cards = data.items.map((item) => cardOf(item, data.now));
  byId("needs").hidden = cards.length === 0;
  const text = JSON.stringify(cards);
  if (text === listed) return;
  listed = text;
  byId("needs-list").replaceChildren(...cards.map((card) => {
    const item = document.createElement("li");
    item.className = card.look;
    const line = (...parts) => {
      const node = document.createElement("p");
      for (const part of parts.filter((name) => card[name])) {
        const words = document.createElement("span");
        words.className = part;
        words.textContent = card[part];
        node.append(words, " ");
      }
      item.append(node);
    };
    line("why", "who", "id");
    line("how", "wait", "where");
    return item;
  }));
}

let written = "";

function write(data) {
  const silent = new Map(data.machines.filter((machine) => machine.silent)
    .map((machine) => [machine, machine.heard === null ? ", not heard from" : `, last heard ${when(machine.heard, data.now)}`]));
  const cells = data.lanes.map((lane) => [
    aside(lane.machine.name) + (silent.get(lane.machine) ?? "")
      + (lane.machine.sleeps.length ? `, ${sleepText(lane.machine.sleeps, data.now)}` : "") + (lane.machine.unverified.length ? ", unverified version" : "")
      + (lane.machine.blind.length ? `, ${lane.machine.blind.join(", ")} cannot report waiting` : ""),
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

// ---- 3. Keeping it up to date

let data = null;

function tell(title, notice, state) {
  if (byId("summary").textContent !== title) byId("summary").textContent = title;
  if (byId("notice").textContent !== notice) byId("notice").textContent = notice;
  for (const part of ["needs", "panel"]) byId(part).classList.toggle("stale", state === "stale");
  byId("panel").hidden = byId("key").hidden = data === null;
}

function show(title, notice, state) {
  tell(title, notice, state);
  if (data === null) return;
  list(data);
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

// The list, read after the lanes, so that it is never older than what they show.
async function readNeeds() {
  const answer = await fetch("/api/v1/needs-you", { cache: "no-store", signal: AbortSignal.timeout(15_000) });
  if (!answer.ok) throw new Error(`no list: ${answer.status}`);
  return answer.json();
}

// Something can get onto the list with no event to tell of it: that it still waits, or still does
// nothing. The server says when, and the lanes are read again then.
let soon = 0;
function lookAgain() {
  clearTimeout(soon);
  if (data.next !== null) soon = setTimeout(readAgain, Math.max(100, Math.min(data.next + 50, 60 * MIN)));
}

const readAgain = follow({
  url: () => "/api/v1/lanes",
  take: async (raw) => { data = read(raw, await readNeeds()); },
  cursor: () => data?.cursor ?? null,
  live: () => { lookAgain(); show(summary(data), "", "live"); },
  stale: (say) => show(data ? byId("summary").textContent : "Live",
    say(data ? ` This is what it last said, at ${at(data.now)}.` : ""), "stale"),
  off: () => {
    data = null;
    clearTimeout(soon);
    listed = written = "";
    byId("needs").hidden = true;
    byId("needs-list").replaceChildren();
    byId("rows").replaceChildren();
    show("The live view is off", "To turn it on, set enabled = true under [fleet] in vigil's config file (config.toml), then restart vigil.", "off");
  },
  broken: notDrawn,
});
let width = 0;
new ResizeObserver(() => {
  if (width === window.innerWidth) return;
  width = window.innerWidth;
  redraw();
}).observe(document.body);
document.fonts.load('14px "B612"').then(redraw);
