// What the live page decides: how the server's lanes and list read, which of them are folded, and in
// what words they are told. It draws nothing and knows no element, so a test can load it.

import { aside, at, clean, lasted, when } from "./panel.js";

// ---- Reading the answers

const WAITING = {
  permission: ["waiting for permission", "asks permission"],
  question: ["asking a question", "asks a question"],
  reply: ["waiting on a reply", "awaits a reply"],
  other: ["in a menu", "in a menu"],
};

export const keyOf = (machine, run) => JSON.stringify([machine, run]);

function readSegment(raw) {
  const waits = raw.state === "requires_action";
  const guess = raw.inferred === true;
  // The time between an end of a run and what reopened it.
  if (raw.state === "ended") {
    return { from: Date.parse(raw.start), to: Date.parse(raw.end), kind: "closed", guess: false, words: ["finished", "finished"] };
  }
  const kind = waits ? (guess || ["reply", "other"].includes(raw.waiting_on) ? "reply" : "stop")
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

// Why a run is on the list. The page has words for each of vigil.fleet.needs.REASONS.
const REASONS = {
  permission: "Asks for permission",
  question: "Asks a question",
  waiting: "Waits for you",
  asked: "Ended its turn with what looks like a question",
  failed: "Failed",
  timed_out: "Timed out",
  stalled: "Said to be running, but does nothing",
};
const WAITS = { permission: WAITING.permission, question: WAITING.question, waiting: ["waiting on you", "waits for you"] };
const ENDED = { failed: "failed", timed_out: "timed out" };

function readItem(raw) {
  const since = Date.parse(raw.since);
  const known = Date.parse(raw.known_at ?? "");
  return {
    key: keyOf(raw.machine, raw.run), machine: clean(raw.machine), label: clean(raw.label), id: clean(raw.run).slice(0, 8),
    parent: raw.parent_label === null ? null : clean(raw.parent_label),
    words: Object.hasOwn(REASONS, raw.reason) ? REASONS[raw.reason] : "Needs you",
    waits: Object.hasOwn(WAITS, raw.reason) ? WAITS[raw.reason] : null,
    ended: Object.hasOwn(ENDED, raw.reason) ? ENDED[raw.reason] : null,
    guess: raw.certainty !== "reported", past: raw.last_known === true,
    since: Number.isFinite(since) ? since : null, known: Number.isFinite(known) ? known : null,
  };
}

// The segments of a run with those that a reported item makes: an agent that asked for something
// waits from then on, also when its harness has no state for that.
function asking(segments, item, end) {
  if (!item || item.guess || item.waits === null || item.since === null || end !== null) return segments;
  if (segments.length && segments.at(-1).kind === "stop") return segments;
  const from = Math.max(item.since, segments[0]?.from ?? item.since);
  const before = segments.filter((segment) => segment.from < from).map((segment) => ({ ...segment, to: Math.min(segment.to, from) }));
  return [...before, { from, to: Math.max(from, segments.at(-1)?.to ?? from), kind: "stop", guess: false, words: item.waits }];
}

const stretch = (raw) => ({ from: Date.parse(raw.start), to: Date.parse(raw.end) });
const isStretch = ({ from, to }) => Number.isFinite(from) && Number.isFinite(to);

export function read(raw, needs) {
  const next = Date.parse(needs.next_at ?? "");
  const data = {
    items: needs.items.map(readItem),
    next: Number.isFinite(next) ? next - Date.parse(needs.now) : null,
    cursor: Number(raw.cursor), start: Date.parse(raw.start), now: Date.parse(raw.now),
    machines: raw.machines.map((key) => {
      const name = String(key);
      const contact = Object.hasOwn(raw.contact ?? {}, name) ? raw.contact[name] : {};
      const heard = Date.parse(contact.at ?? "");
      const unverified = Object.hasOwn(raw.unverified ?? {}, name) ? raw.unverified[name].map(clean) : [];
      return {
        key: name, name: clean(name), lanes: [], unverified, blind: [],
        sleeps: (raw.sleeps ?? []).filter(({ machine }) => machine === key).map(stretch).filter(isStretch),
        silent: contact.silent === true, heard: Number.isFinite(heard) ? heard : null,
      };
    }),
  };
  if (![data.cursor, data.start, data.now].every(Number.isFinite)) throw new Error("not lanes");
  const machines = new Map(data.machines.map((machine) => [machine.key, machine]));
  const lanes = new Map();
  const items = new Map(); // of each run that needs a person now: a reported one, or else a guess
  for (const item of data.items) {
    if (!item.past && (!items.has(item.key) || items.get(item.key).guess)) items.set(item.key, item);
  }
  for (const lane of raw.lanes) {
    const segments = lane.segments.map(readSegment).filter(isStretch);
    const end = lane.end === null ? null : Date.parse(lane.end);
    const start = Date.parse(lane.start);
    if (!Number.isFinite(start) || (end !== null && !Number.isFinite(end))) continue;
    const machine = machines.get(lane.machine);
    if (!machine) continue;
    const key = keyOf(lane.machine, lane.run);
    const item = items.get(key);
    const shown = asking(segments, item, end);
    const known = machine.silent && end === null ? lastKnown(segments, machine.heard)
      : { segments: shown, state: present(shown, end) };
    if (end !== null && item?.ended) known.state.words = [item.ended, item.ended];
    const entry = {
      key, machine, label: clean(lane.label), id: clean(lane.run).slice(0, 8), worker: lane.kind === "worker",
      child: lane.depth > 0 || lane.parent !== null, parent: null, start, end,
      more: Number(lane.hidden_children) || 0,
      folds: (lane.folds ?? []).map((fold) => ({ ...stretch(fold), count: Number(fold.count) || 0 })).filter(isStretch),
      need: item ? (item.guess ? "maybe" : "stop") : null, ...known,
    };
    lanes.set(key, entry);
    const harness = clean(lane.harness);
    if ((raw.no_waiting ?? []).includes(lane.harness) && !machine.blind.includes(harness)) machine.blind.push(harness);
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

// ---- Folding

// The rows of one machine's `lanes`, which come with each child below its parent. A child that is
// over, with all that it started, is folded into its parent's line, unless the parent's key is in
// `opened`. What a person is needed for is not folded away, and neither is work handed to a worker,
// whose result is still to be taken. `done` is how many of a row's children fold.
export function rowsOf(lanes, opened) {
  const goesOn = new Set();
  for (const lane of [...lanes].reverse()) {
    if (lane.end === null || lane.need || goesOn.has(lane)) {
      goesOn.add(lane);
      if (lane.parent) goesOn.add(lane.parent);
    }
  }
  const rows = new Map();
  const away = new Set();
  for (const lane of lanes) {
    const up = lane.parent;
    if (away.has(up)) { away.add(lane); continue; }
    const folds = up && rows.has(up) && !lane.worker && !goesOn.has(lane);
    if (folds) rows.get(up).done += 1;
    if (folds && !opened.has(up.key)) {
      rows.get(up).folded.push({ from: lane.start, to: lane.end, count: 1 });
      away.add(lane);
    } else {
      rows.set(lane, { lane, folded: [...lane.folds], done: 0, opened: opened.has(lane.key) });
    }
  }
  return [...rows.values()];
}

// The passing loops over a line that stand for what is folded into it. `X` turns a time into a
// place. Those that would touch are one, and none is narrower than `least`.
export function loops(folded, X, least = 22, apart = 6) {
  const found = [];
  for (const { from, to, count } of [...folded].sort((a, b) => a.from - b.from)) {
    const a = X(from);
    const b = Math.max(X(to), a + least);
    const last = found.at(-1);
    if (last && a < last.b + apart) {
      last.b = Math.max(last.b, b);
      last.count += count;
    } else found.push({ a, b, count });
  }
  return found;
}

// What is left of a stretch when the machine's `sleeps`, oldest first, are cut out of it.
export function awake(from, to, sleeps) {
  const parts = [];
  let start = from;
  for (const sleep of sleeps) {
    if (sleep.to <= start || sleep.from >= to) continue;
    if (sleep.from > start) parts.push([start, sleep.from]);
    start = sleep.to;
  }
  if (start < to) parts.push([start, to]);
  return parts;
}

// ---- Words

export function sinceText(state, data) {
  if (state.from === null || state.silent) return "";
  if (state.kind === "closed") return ` ${at(state.from)}`;
  return ` ${state.from <= data.start ? "over " : ""}${lasted(data.now - state.from)}`;
}

// Reported and probable states are counted apart, so that a guess is never told as a fact.
const COUNTED = [
  ["running", false, "running"], ["running", true, "probably running"],
  ["reply", false, "waiting on a reply or in a menu"], ["reply", true, "probably waiting"],
  ["idle", false, "idle"], ["idle", true, "probably idle"], ["unknown", true, "not known"],
];

export function summary(data) {
  const heard = data.machines.filter((machine) => !machine.silent).flatMap((machine) => machine.lanes);
  const counts = COUNTED.map(([kind, guess, words]) => {
    const count = heard.filter(({ state }) => state.kind === kind && (kind === "unknown" || state.guess === guess)).length;
    return count ? `${count} ${words}` : "";
  }).filter(Boolean).join(", ");
  const silent = data.machines
    .filter((machine) => machine.silent && machine.lanes.some((lane) => lane.end === null))
    .map(({ name, heard: last }) => ({ name, since: last === null ? "" : when(last, data.now) }));
  return headline(data.items.filter((item) => !item.past), counts, silent);
}

// Who needs a person. A run can have several requests, and is one agent. What is a guess is told as
// one.
export function whoNeeds(items) {
  const byRun = new Map();
  for (const item of items) if (!byRun.has(item.key) || !item.guess) byRun.set(item.key, item);
  const runs = [...byRun.values()];
  const sure = runs.filter((item) => !item.guess).length;
  const maybe = runs.length - sure;
  const [first] = runs;
  if (!first) return "";
  if (runs.length === 1) return `${aside(first.label)} on ${aside(first.machine)} ${sure ? "needs" : "may need"} you`;
  if (!sure) return `${maybe} agents may need you`;
  return `${sure} ${sure === 1 ? "agent needs" : "agents need"} you${maybe ? `, and ${maybe} more may` : ""}`;
}

// The page's first line: who needs a person, then how many are in each state, then the machines
// that are not heard from.
export function headline(items, counts, silent) {
  const who = whoNeeds(items);
  const quiet = silent.map(({ name, since }) => `${aside(name)} has not been heard from${since && ` since ${since}`}`);
  return [who, counts, ...quiet].filter(Boolean).join(". ") || "Nothing is running";
}

// One item of the list as its card tells it. How long is not told of a silent machine: whether it
// still waits is not known.
export function cardOf(item, now) {
  return {
    look: item.past ? "past" : item.guess ? "guess" : "sure",
    why: item.words, who: aside(item.label), id: item.id,
    where: `on ${aside(item.machine)}${item.parent === null ? "" : `, started by ${aside(item.parent)}`}`,
    wait: item.since === null ? "" : item.past ? `since ${when(item.since, now)}` : `for ${lasted(now - item.since).replace(" ", "\u00a0")}`,
    how: item.past ? `${item.guess ? "a guess, " : ""}last known${item.known === null ? "" : ` ${when(item.known, now)}`}`
      : item.guess ? "a guess" : "reported",
  };
}

// When a machine slept, for beside its name.
export function sleepText(sleeps, now) {
  if (!sleeps.length) return "";
  if (sleeps.length === 1) return `slept ${when(sleeps[0].from, now)} to ${when(sleeps[0].to, now)}`;
  return `slept ${sleeps.length} times, ${lasted(sleeps.reduce((sum, { from, to }) => sum + to - from, 0))}`;
}

// What a reader should know of a machine's harnesses: a version that vigil was not verified with,
// and that one cannot say that it waits for you, so that its silence is no sign that it does not.
export function caveats({ unverified, blind }) {
  return [
    unverified.length ? `${unverified.join(", ")}: unverified version` : "",
    blind.length ? `${blind.join(", ")}: cannot report waiting` : "",
  ].filter(Boolean);
}

// The button that unfolds a row: its text, and its name for who does not see where it is.
export function foldWords({ lane, done, opened }, phone) {
  const all = done + lane.more;
  const some = lane.more ? `${done} of ${all}` : String(all);
  const under = `finished under ${aside(lane.label)} ${lane.id}`;
  if (opened) return { text: "Fold", name: `Fold ${done} ${under}` };
  if (phone) return { text: String(all), name: `Show ${some} ${under}` };
  return { text: `Show ${some}${lane.more ? "" : " finished"}`, name: `Show ${some} ${under}` };
}

// Which marks the key explains: those that are drawn, so that a quiet page has little to learn.
export function marksOf(data, rows) {
  const drawn = new Set();
  for (const { lane, folded } of rows) {
    if (lane.need) drawn.add(lane.need);
    if (lane.worker) drawn.add("worker");
    if (folded.length) drawn.add("folded");
    for (const { kind, guess } of lane.segments) {
      if (kind === "closed") continue;
      drawn.add(kind);
      if (guess && kind !== "unknown") drawn.add("guess");
    }
    if (lane.state.kind === "closed") drawn.add("closed");
  }
  if (data.machines.some((machine) => machine.silent || machine.sleeps.length)) drawn.add("away");
  return drawn;
}
