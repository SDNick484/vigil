// The map page: which files of a repository agents read, search, and edit, and where in them.
//
// The server lays the files out as tiles on a grid of cells (vigil.maps.draw). Part 1 reads its
// answer, part 2 draws it, part 3 writes the same as text, and part 4 asks for it.

import { follow } from "./feed.js";
import { MIN, aside, at, byId, clean, path, svg, when } from "./panel.js";

// ---- 1. Reading the map

const CELL = { w: 8, h: 16 };
const WORDS = {
  read: ["reading", "read"], search: ["searching", "searched"], edit: ["editing", "edited"],
  create: ["creating", "created"], delete: ["deleting", "deleted"],
};
const LIT = MIN; // how long after its last use of a file an agent is shown as at work
const PRESENT = 10 * MIN; // and how long it is on the map at all

// On a hub, the map is of what machines share, and each project has its machine.
const isHub = document.body.hasAttribute("data-hub");

let data = null;
let layout = { name: null, tiles: [], headers: [] };

// The agents keep their letters for as long as the page is open.
const letters = new Map();
const keyOf = ({ harness, run }) => JSON.stringify([harness, run]);

function letterOf(use) {
  const key = keyOf(use);
  if (!letters.has(key)) {
    const count = letters.size;
    letters.set(key, count < 26 ? String.fromCharCode(65 + count) : String(count + 1));
  }
  return letters.get(key);
}

function readUse(raw) {
  const time = Date.parse(raw.at);
  if (!Number.isFinite(time) || !Object.hasOwn(WORDS, raw.op)) throw new Error("not a use");
  return { op: raw.op, lines: raw.lines, ok: raw.ok, run: String(raw.run), harness: String(raw.harness), time };
}

function take(raw) {
  const now = Date.parse(raw.now);
  if (!Number.isFinite(now) || !Number.isFinite(raw.cursor)) throw new Error("not a map");
  if (raw.tiles !== null) layout = { name: raw.layout, tiles: raw.tiles, headers: raw.headers };
  else if (raw.layout !== layout.name) throw new Error("not the map that was asked for");
  const runs = raw.runs.map((run) => ({
    run: String(run.run), harness: String(run.harness), label: clean(run.label ?? "agent"),
    id: clean(run.run).slice(0, 8), parent: run.parent, ended: run.ended,
    last: { ...readUse(run.last), path: String(run.last.path) },
  }));
  for (const run of runs) run.letter = letterOf(run);
  data = {
    now, cursor: raw.cursor, minutes: raw.minutes, repo: raw.repo, listed: raw.listed, elsewhere: raw.elsewhere ?? 0,
    repositories: raw.repositories.map(({ id, name, machine }) => ({ id: String(id), name: clean(name), machine: clean(machine ?? "") })),
    sent: raw.sent ? { machine: clean(raw.sent.machine), time: Date.parse(raw.sent.at), silent: raw.sent.silent } : null,
    changed: new Set(raw.changed), runs, byRun: new Map(runs.map((run) => [keyOf(run), run])),
    files: raw.files.map((file) => ({ ...file, last: readUse(file.last) })),
    // Those that tell which files were used and not which lines.
    vague: [...new Set(runs.map((run) => run.harness))].filter((name) => raw.harnesses[name] === "paths").map(clean),
  };
}

const has = (file, kind) => file.ranges[kind].length > 0 || file.whole.includes(kind);
const isLit = (run) => !run.ended && (run.last.ok === null || data.now - run.last.time < LIT);

function lineWords(lines) {
  if (lines === null) return "";
  return lines[0] === lines[1] ? ` line ${lines[0]}` : ` lines ${lines[0]} to ${lines[1]}`;
}

function useWords({ op, ok, lines }) {
  if (ok === false) return `failed to ${op}`;
  const unknown = lines === null && (op === "read" || op === "edit") && ok !== null ? ", lines not known" : "";
  return WORDS[op][ok === null ? 0 : 1] + lineWords(lines) + unknown;
}

function markWords(file) {
  return [
    file.failed && file.last.ok !== false && "failed edit", file.changed && "not committed",
    file.agents > 1 && `${file.agents} agents`, file.tile === null && data.listed && "not on the map",
  ].filter(Boolean).join(", ");
}

const windowWords = () => (data.minutes === 60 ? "hour" : `${data.minutes / 60} hours`);

function summary() {
  const repo = data.repositories.find(({ id }) => id === data.repo);
  if (!repo) return "Map";
  const edited = data.files.filter((file) => has(file, "edit")).length;
  const read = data.files.filter((file) => has(file, "read") && !has(file, "edit")).length;
  const searched = data.files.filter((file) => has(file, "search") && !has(file, "read") && !has(file, "edit")).length;
  const counts = [[edited, "edited"], [read, "only read"], [searched, "only searched"]]
    .filter(([count]) => count).map(([count, word]) => `${count} ${word}`).join(", ");
  const where = repo.machine && ` on ${aside(repo.machine)}`;
  return `Files of ${aside(repo.name)}${where}: ${counts || "none used"} in the last ${windowWords()}`;
}

// How old a hub's data is. What a machine that is off did last is still worth seeing, but not as news.
function ageWords({ machine, time, silent }) {
  const who = aside(machine);
  return silent ? `${who} is not in contact. This is what it last sent, at ${when(time, data.now)}.` : `Sent by ${who} at ${when(time, data.now)}.`;
}

function notice() {
  if (data.repo === null && isHub) return "No machine has shared a map in the last day. To share one, list the folders of its repositories as maps under [hub] in that machine's config file (config.toml), and restart vigil there.";
  if (data.repo === null && data.elsewhere > 0) return `In the last day, agents on this machine used ${data.elsewhere === 1 ? "1 file" : `${data.elsewhere} files`} that vigil knows of, and none in a git repository. The map shows only files in one.`;
  if (data.repo === null) return "vigil knows of no file that an agent on this machine used in the last day. What agents do on another machine is on that machine's map.";
  return [
    data.sent && ageWords(data.sent),
    !data.listed && "git could not list the files of this repository, so only the files that agents used are shown.",
    data.vague.length > 0 && `${data.vague.join(", ")} reports files but not lines.`,
  ].filter(Boolean).join(" ");
}

// ---- 2. Drawing

const SHARE = { search: 0.38, read: 0.62, edit: 1 }; // how much of a tile's width a mark takes
const KINDS = ["search", "read", "edit"];
const NAME = 13; // the height of a tile's name

const ruler = document.createElement("canvas").getContext("2d");
const widthOf = (text) => ruler.measureText(text).width;

// `text` cut to `room`, or nothing when too little of it would be left.
function cut(text, room) {
  if (widthOf(text) <= room) return text;
  const all = [...text];
  let few = 0;
  let many = all.length;
  while (few < many) {
    const half = Math.ceil((few + many) / 2);
    if (widthOf(`${all.slice(0, half).join("")}\u2026`) > room) many = half - 1; else few = half;
  }
  return few > 3 ? `${all.slice(0, few).join("")}\u2026` : "";
}

const inside = ({ x, y, w, h }) => ({ x: x * CELL.w + 2, y: y * CELL.h + 2, w: w * CELL.w - 4, h: h * CELL.h - 4 });

let base = null; // what is drawn of the layout, which seldom changes

function drawBase(art) {
  art.replaceChildren();
  const tiles = svg(art, "g", {});
  const marks = svg(art, "g", {});
  const names = svg(art, "g", {});
  const over = svg(art, "g", {});
  for (const header of layout.headers) {
    const x = header.x * CELL.w + 2;
    const y = header.y * CELL.h;
    svg(tiles, "path", { class: "rule", d: path`M${x} ${y + 1.5}H${x + header.w * CELL.w - 4}` });
    svg(names, "text", { class: "t11 name", x, y: y + 13 }, cut(clean(header.label), header.w * CELL.w - 6));
  }
  const drawn = layout.tiles.map((tile) => {
    const { x, y, w, h } = inside(tile);
    const box = svg(tiles, "rect", { class: "tile", x, y, width: w, height: h });
    svg(box, "title", {}, clean(tile.path || tile.label));
    const label = cut(clean(tile.label), w - 6);
    return { box, name: label ? svg(names, "text", { class: "t11 name", x: x + 3, y: y + 10 }, label) : null };
  });
  base = { name: layout.name, drawn, marks, over };
}

// Where a file is in its tile: all of it, or its part of a folder's, below the name if there is room.
function placeOf(file) {
  const box = inside(layout.tiles[file.tile]);
  if (layout.tiles[file.tile].h > 1 && base.drawn[file.tile].name) {
    box.y += NAME;
    box.h -= NAME;
  }
  return { ...box, y: box.y + file.start * box.h, h: (file.end - file.start) * box.h };
}

function bar(parent, kind, box, from, to) {
  const height = Math.max(2, (to - from) * box.h);
  const y = Math.min(box.y + from * box.h, box.y + box.h - height);
  svg(parent, "rect", { class: kind, x: box.x, y, width: Math.max(3, box.w * SHARE[kind]), height });
}

function frame(parent, kind, box) {
  const height = Math.max(2, box.h - 2);
  svg(parent, "rect", { class: `guess ${kind}`, x: box.x + 1, y: box.y + 1, width: Math.max(2, box.w - 2), height });
}

function drawFile(parent, file) {
  const box = placeOf(file);
  for (const kind of KINDS) {
    if (file.total === null) {
      if (has(file, kind)) frame(parent, kind, box);
      continue;
    }
    for (const [first, last] of file.ranges[kind]) bar(parent, kind, box, (first - 1) / file.total, last / file.total);
    if (file.whole.includes(kind)) frame(parent, kind, box);
  }
}

// The marks in the lower right corner, from the right. Each is a character, so none needs a color.
function drawPins(parent, tile, { failed, changed, agents }) {
  const box = inside(tile);
  let x = box.x + box.w - 2;
  const y = box.y + box.h - 3;
  const pin = (text, isBlock) => {
    const width = widthOf(text) + (isBlock ? 6 : 0);
    if (x - width < box.x) return;
    if (isBlock) svg(parent, "rect", { class: "block", x: x - width, y: y - 9, width, height: 11 });
    svg(parent, "text", { class: `t11 pin${isBlock ? " failed" : ""}`, x: x - width + (isBlock ? 3 : 0), y }, text);
    x -= width + 4;
  };
  if (failed) pin("!", true);
  if (agents > 1) pin(String(agents), false);
  if (changed) pin("M", false);
}

function lamp(parent, run, x, y) {
  const lit = isLit(run);
  svg(parent, "circle", { class: `lamp${lit ? " clear" : ""}`, cx: x, cy: y, r: 7.5 });
  svg(parent, "text", { class: `t11 letter${lit ? " lit" : ""}`, x, y: y + 4, "text-anchor": "middle" }, run.letter);
}

function draw() {
  const art = byId("art");
  ruler.font = '11px "B612", sans-serif';
  if (base?.name !== layout.name) drawBase(art);
  art.setAttribute("width", asked.cols * CELL.w);
  art.setAttribute("height", asked.rows * CELL.h);
  byId("panel").style.height = `${asked.rows * CELL.h + 4}px`;
  base.marks.replaceChildren();
  base.over.replaceChildren();
  const onMap = data.files.filter((file) => file.tile !== null);
  const used = new Map(); // the files of each tile
  for (const file of onMap) used.set(file.tile, [...used.get(file.tile) ?? [], file]);
  base.drawn.forEach(({ box, name }, number) => {
    box.classList.toggle("used", used.has(number));
    name?.classList.toggle("used", used.has(number));
  });
  for (const file of onMap.toReversed()) drawFile(base.marks, file);
  layout.tiles.forEach((tile, number) => {
    const files = used.get(number) ?? [];
    const failed = files.some((file) => file.failed);
    const agents = tile.kind === "file" ? files[0]?.agents ?? 0 : 0;
    if (failed || agents > 1 || data.changed.has(number)) {
      drawPins(base.over, tile, { failed, agents, changed: data.changed.has(number) });
    }
  });
  // Where each agent is, beside each other when they are in one tile.
  const places = new Map(onMap.map((file) => [file.path, file]));
  const present = new Map();
  for (const run of data.runs) {
    const file = places.get(run.last.path);
    if (!file || run.ended || data.now - run.last.time > PRESENT) continue;
    present.set(file.tile, [...present.get(file.tile) ?? [], { run, file }]);
  }
  for (const [number, here] of present) {
    const tile = inside(layout.tiles[number]);
    here.forEach(({ run, file }, index) => {
      const box = placeOf(file);
      const line = run.last.lines === null || file.total === null ? 0.5
        : Math.min(1, (run.last.lines[0] + run.last.lines[1]) / 2 / file.total);
      const x = tile.x + tile.w / 2 + (index - (here.length - 1) / 2) * 17;
      const y = Math.min(Math.max(box.y + line * box.h, tile.y + 6), tile.y + tile.h - 6);
      lamp(base.over, run, x, y);
    });
  }
  // Over all of it, what a tile says when it is pointed at.
  for (const [number, files] of used) {
    const { x, y, w, h } = inside(layout.tiles[number]);
    const words = files.slice(0, 12).map((file) => `${clean(file.path)}: ${[useWords(file.last), markWords(file)].filter(Boolean).join(", ")}`);
    if (files.length > 12) words.push(`and ${files.length - 12} more`);
    svg(svg(base.over, "rect", { class: "hover", x, y, width: w, height: h }), "title", {}, words.join("\n"));
  }
}

function drawKey() {
  const entries = [
    ["Read", 28, (picture) => bar(picture, "read", { x: 0, y: 2, w: 44, h: 14 }, 0.2, 0.8)],
    ["Edited", 44, (picture) => bar(picture, "edit", { x: 0, y: 2, w: 44, h: 14 }, 0.2, 0.8)],
    ["Searched", 19, (picture) => bar(picture, "search", { x: 1, y: 2, w: 44, h: 14 }, 0.2, 0.8)],
    ["Dashed: used, lines not known", 44, (picture) => frame(picture, "read", { x: 0, y: 1, w: 44, h: 16 })],
    ["Not committed", 14, (picture) => drawPins(picture, { x: 0, y: 0, w: 2, h: 1 }, { changed: true })],
    ["Failed edit", 14, (picture) => drawPins(picture, { x: 0, y: 0, w: 2, h: 1 }, { failed: true })],
    ["Used by 2 agents", 14, (picture) => drawPins(picture, { x: 0, y: 0, w: 2, h: 1 }, { agents: 2 })],
    ["An agent, green while at work", 18, (picture) => {
      svg(picture, "circle", { class: "lamp clear", cx: 9, cy: 9, r: 7.5 });
      svg(picture, "text", { class: "t11 letter lit", x: 9, y: 13, "text-anchor": "middle" }, "A");
    }],
  ];
  ruler.font = '11px "B612", sans-serif';
  byId("key").replaceChildren(...entries.map(([text, wide, picture]) => {
    const item = document.createElement("li");
    picture(svg(item, "svg", { viewBox: `0 0 ${wide} 18`, width: wide, height: 18, "aria-hidden": "true" }));
    item.append(text);
    return item;
  }));
}

// ---- 3. The same as text

const LISTED = 60;
let written = "";

function agentWords(run) {
  const parent = run.parent === null ? null : data.runs.find((other) => other.run === run.parent);
  const by = parent ? `, started by ${parent.letter}` : "";
  const state = run.ended ? ", finished" : "";
  return `${aside(run.label)} ${run.id}${by}${state}: ${useWords(run.last)}, ${aside(clean(run.last.path))}, ${when(run.last.time, data.now)}`;
}

function write() {
  const agents = data.runs.map((run) => ({ run, words: agentWords(run) }));
  const cells = data.files.slice(0, LISTED).map((file) => [
    clean(file.path), useWords(file.last), data.byRun.get(keyOf(file.last))?.letter ?? "",
    when(file.last.time, data.now), markWords(file),
  ]);
  const text = JSON.stringify([agents.map(({ run, words }) => [run.letter, isLit(run), words]), cells, data.files.length]);
  if (text === written) return; // Left alone, so that a reader keeps its place.
  written = text;
  byId("agents").replaceChildren(...agents.map(({ run, words }) => {
    const item = document.createElement("li");
    item.classList.toggle("past", run.ended);
    lamp(svg(item, "svg", { viewBox: "0 0 18 18", role: "img", "aria-label": run.letter }), run, 9, 9);
    const said = document.createElement("span");
    said.textContent = words;
    item.append(said);
    return item;
  }));
  byId("rows").replaceChildren(...cells.map((row) => {
    const line = document.createElement("tr");
    line.append(...row.map((cell) => {
      const node = document.createElement("td");
      node.textContent = cell;
      return node;
    }));
    return line;
  }));
  byId("more").hidden = data.files.length <= LISTED;
  byId("more").textContent = `and ${data.files.length - LISTED} more files`;
}

function offer() {
  const picker = byId("repo");
  const now = JSON.stringify(data.repositories);
  if (picker.dataset.offered !== now) {
    picker.dataset.offered = now;
    const groups = new Map(); // the projects of each machine; those of this one have none
    for (const { id, name, machine } of data.repositories) {
      groups.set(machine, [...groups.get(machine) ?? [], new Option(name, id)]);
    }
    picker.replaceChildren(...[...groups].flatMap(([machine, options]) => {
      if (!machine) return options;
      const group = document.createElement("optgroup");
      group.label = machine;
      group.append(...options);
      return [group];
    }));
  }
  picker.value = data.repo ?? "";
  byId("minutes").value = String(data.minutes);
}

// ---- 4. Asking for it

// What is asked is in the page's address, so that a reload shows the same. The first project shown
// stays, whichever is used after it.
const address = new URL(location.href);
const asked = { repo: address.searchParams.get("repo"), minutes: address.searchParams.get("minutes"), cols: 0, rows: 0 };
if (!/^[0-9a-f]{12}$/.test(asked.repo ?? "")) asked.repo = null;
if (!["60", "180", "1440"].includes(asked.minutes)) asked.minutes = "180";

function measure() {
  const wide = document.querySelector("main").clientWidth - 4; // the panel's border
  const tall = window.innerWidth <= 720 ? window.innerHeight * 0.62 : Math.max(420, window.innerHeight - 250);
  const cols = Math.min(400, Math.max(10, Math.floor(wide / CELL.w)));
  const rows = Math.min(120, Math.max(10, Math.floor(tall / CELL.h)));
  const isNew = cols !== asked.cols || rows !== asked.rows;
  Object.assign(asked, { cols, rows });
  return isNew;
}

function url() {
  measure();
  const query = new URLSearchParams({ cols: asked.cols, rows: asked.rows, minutes: asked.minutes });
  if (asked.repo) query.set("repo", asked.repo);
  if (layout.name) query.set("have", layout.name);
  return `/api/v1/map?${query}`;
}

function tell(title, words, state) {
  if (byId("summary").textContent !== title) byId("summary").textContent = title;
  if (byId("notice").textContent !== words) byId("notice").textContent = words;
  byId("panel").classList.toggle("stale", state === "stale");
  byId("asks").hidden = byId("told").hidden = data === null || data.repo === null;
  byId("panel").hidden = byId("key").hidden = data === null || data.repo === null || !data.listed;
}

function show(title, words, state) {
  tell(title, words, state);
  if (data === null || data.repo === null) return;
  offer();
  write();
  if (data.listed) draw();
}

function notDrawn(error) {
  console.warn("vigil: could not show the map:", error);
  tell(byId("summary").textContent, "Something went wrong while drawing, so this may be old or incomplete. Trying again every few seconds. If this goes on, reload the page.", "stale");
}

function live() {
  if (data.repo !== null) {
    asked.repo = data.repo;
    address.search = new URLSearchParams({ repo: asked.repo, minutes: asked.minutes });
    history.replaceState(null, "", address);
  }
  show(summary(), notice(), "live");
}

document.fonts.load('11px "B612"').finally(() => {
  drawKey();
  const again = follow({
    url, take, live,
    gap: 1_000, // git and the disk are asked for each
    ...(isHub && { news: "/api/v1/map/stream", newest: "/api/v1/map/cursor" }),
    cursor: () => data?.cursor ?? null,
    stale: (say) => show(data ? byId("summary").textContent : "Map",
      say(data ? ` This is what it last said, at ${at(data.now)}.` : ""), "stale"),
    off: () => {
      data = null;
      show("The map is off", "It needs enabled = true under [fleet] in vigil's config file (config.toml), and no touches = false there. Restart vigil after a change.", "off");
    },
    broken: notDrawn,
  });
  for (const name of ["repo", "minutes"]) {
    byId(name).addEventListener("change", (event) => {
      asked[name] = event.target.value;
      again();
    });
  }
  let waiting = 0;
  new ResizeObserver(() => {
    clearTimeout(waiting);
    waiting = setTimeout(() => { if (measure()) again(); }, 200);
  }).observe(document.body);
});
