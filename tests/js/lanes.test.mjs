// How the live page reads the server's answers, folds them, and tells them (lanes.js).

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  awake, cardOf, foldWords, headline, loops, marksOf, read, rowsOf, sinceText, sleepText, summary, whoNeeds,
} from "./fleet/lanes.js";
import { clean } from "./fleet/panel.js";

const T0 = Date.parse("2026-01-31T10:00:00Z");
const MIN = 60_000;
const time = (minute) => new Date(T0 + minute * MIN).toISOString();
const plain = (text) => text.replace(/[\u2068\u2069]/g, "").replaceAll("\u00a0", " ");

const segment = (start, end, state, more = {}) => ({ start: time(start), end: time(end), state, waiting_on: null, inferred: false, ...more });
// A lane from minute `start`, to `end` or on, all in one state.
const lane = (run, { parent = null, start = 0, end = null, state = "running", segments, ...more } = {}) => ({
  machine: "desk", run, parent, harness: "claude-code", label: `name-${run}`, kind: parent ? "subagent" : "main",
  depth: parent ? 1 : 0, start: time(start), end: end === null ? null : time(end),
  segments: segments ?? [segment(start, end ?? 60, state)], hidden_children: 0, folds: [], ...more,
});
const item = (run, reason, more = {}) => ({
  machine: "desk", run, reason, certainty: "reported", since: time(50), label: `name-${run}`,
  parent_label: null, last_known: false, known_at: null, ...more,
});
const answer = (lanes, { items = [], ...more } = {}) => read({
  cursor: 1, start: time(0), now: time(60), machines: ["desk"], lanes, contact: {}, unverified: {}, no_waiting: [], sleeps: [],
  links: lanes.filter(({ parent }) => parent).map(({ machine, run, parent }) => ({ machine, parent, child: run })), ...more,
}, { items, now: time(60), next_at: null });

const rows = (data, ...opened) => rowsOf(data.machines[0].lanes, new Set(opened.map((run) => JSON.stringify(["desk", run]))));
const names = (found) => found.map((row) => row.lane.id);

test("finished children fold into their parent's line, and unfold", () => {
  const data = answer([
    lane("s1"), lane("a3", { parent: "s1", start: 20 }), lane("a2", { parent: "s1", start: 10, end: 15 }),
    lane("b1", { parent: "a2", start: 11, end: 12 }), lane("a1", { parent: "s1", start: 1, end: 5 }),
  ]);
  const [s1, a3] = rows(data);
  assert.deepEqual([s1.lane.id, a3.lane.id, s1.done], ["s1", "a3", 2]);
  assert.deepEqual(s1.folded.map(({ from, to, count }) => [(from - T0) / MIN, (to - T0) / MIN, count]), [[10, 15, 1], [1, 5, 1]]);
  assert.deepEqual(names(rows(data, "s1")), ["s1", "a3", "a2", "a1"]); // a2's own child stays folded
  assert.deepEqual(names(rows(data, "s1", "a2")), ["s1", "a3", "a2", "b1", "a1"]);
  assert.deepEqual(rows(data, "s1")[0].folded, []);
});

test("what is not over is never folded, and neither is what leads to it", () => {
  const data = answer([lane("s1"), lane("a1", { parent: "s1", end: 5 }), lane("b1", { parent: "a1", start: 2 })]);
  assert.deepEqual(names(rows(data)), ["s1", "a1", "b1"]);
});

test("a finished child that a person is needed for is not folded", () => {
  const lanes = [lane("s1"), lane("a1", { parent: "s1", end: 5 })];
  const data = answer(lanes, { items: [item("a1", "failed")] });
  assert.deepEqual(names(rows(data)), ["s1", "a1"]);
  assert.deepEqual([data.lanes[1].need, data.lanes[1].state.words[0]], ["stop", "failed"]);
  assert.deepEqual(names(rows(answer(lanes, { items: [item("a1", "failed", { last_known: true })] }))), ["s1"]);
});

test("work handed to a worker keeps its line until its lead's goes", () => {
  const worker = { kind: "worker", start: 2, end: 5 };
  assert.deepEqual(names(rows(answer([lane("s1"), lane("w1", { ...worker, parent: "s1" })]))), ["s1", "w1"]);
  const deep = [lane("s1"), lane("a1", { parent: "s1", end: 9 }), lane("w1", { ...worker, parent: "a1" })];
  assert.deepEqual(names(rows(answer(deep))), ["s1"]);
});

test("the children that the server left out are in the loops too", () => {
  const folds = [{ start: time(1), end: time(4), count: 40 }];
  const [s1] = rows(answer([lane("s1", { hidden_children: 40, folds }), lane("a1", { parent: "s1", start: 30, end: 31 })]));
  assert.deepEqual(loops(s1.folded, (at) => (at - T0) / MIN * 10), [{ a: 10, b: 40, count: 40 }, { a: 300, b: 322, count: 1 }]);
  assert.equal(plain(foldWords(s1, false).name), "Show 1 of 41 finished under name-s1 s1");
  assert.equal(foldWords(s1, true).text, "41");
});

test("loops that would touch are one", () => {
  const spans = [[50, 51], [0, 1], [20, 21], [90, 120]].map(([from, to]) => ({ from, to, count: 1 }));
  assert.deepEqual(loops(spans, (at) => at), [{ a: 0, b: 42, count: 2 }, { a: 50, b: 72, count: 1 }, { a: 90, b: 120, count: 1 }]);
});

test("sleep is cut out of a line", () => {
  const sleeps = [{ from: 10, to: 20 }, { from: 30, to: 40 }];
  assert.deepEqual(awake(0, 50, sleeps), [[0, 10], [20, 30], [40, 50]]);
  assert.deepEqual(awake(12, 35, sleeps), [[20, 30]]);
  assert.deepEqual(awake(12, 18, sleeps), []);
  assert.deepEqual(awake(20, 30, sleeps), [[20, 30]]);
  const data = answer([lane("s1")], { sleeps: [{ machine: "desk", start: time(10), end: time(50) }, { machine: "other", start: time(0), end: time(9) }] });
  assert.equal(data.machines[0].sleeps.length, 1);
  assert.match(sleepText(data.machines[0].sleeps, data.now), /^slept .+ to .+$/);
  assert.equal(sleepText([...sleeps, ...sleeps].map(({ from, to }) => ({ from: from * MIN, to: to * MIN })), 0), "slept 4 times, 40 min");
});

test("a guess is never told as a fact", () => {
  const guess = { inferred: true };
  const data = answer([
    lane("s1"), lane("s2", { segments: [segment(0, 60, "running", guess)] }),
    lane("s3", { segments: [segment(0, 60, "requires_action", { ...guess, waiting_on: "question" })] }),
    lane("s4", { segments: [segment(0, 30, "running"), segment(30, 60, "unknown", guess)] }), lane("s5", { state: "idle" }),
  ]);
  assert.equal(summary(data), "1 running, 1 probably running, 1 probably waiting, 1 idle, 1 not known");
  assert.deepEqual(data.lanes.map(({ state }) => state.words[0]), ["running", "probably running", "probably asking a question", "state not known", "idle"]);
  assert.equal(sinceText(data.lanes[3].state, data), " 30 min");
  assert.equal(sinceText(data.lanes[0].state, data), " over 60 min");
});

test("a run that asked for something waits from then on, whatever its own state says", () => {
  const worker = lane("w1", { segments: [segment(0, 58, "running", { inferred: true }), segment(58, 60, "unknown", { inferred: true })] });
  const [w1] = answer([worker], { items: [item("w1", "permission")] }).lanes;
  assert.deepEqual(w1.segments.map(({ kind, from, to }) => [kind, (from - T0) / MIN, (to - T0) / MIN]), [["running", 0, 50], ["stop", 50, 60]]);
  assert.deepEqual([w1.state.kind, w1.state.words[0], w1.need], ["stop", "waiting for permission", "stop"]);
  const [guessed] = answer([worker], { items: [item("w1", "stalled", { certainty: "inferred" })] }).lanes;
  assert.deepEqual([guessed.state.kind, guessed.need], ["unknown", "maybe"]);
});

test("a silent machine's runs are told as they were", () => {
  const segments = [segment(0, 32, "running"), segment(32, 60, "unknown", { inferred: true })];
  const data = answer([lane("s1", { segments })], { contact: { desk: { at: time(30), silent: true } } });
  assert.deepEqual([data.lanes[0].state.words[0], data.lanes[0].segments.length], ["was running", 1]);
  assert.match(plain(summary(data)), /^desk has not been heard from since /);
});

test("the headline names who needs you, and counts agents and not requests", () => {
  const need = (key, guess = false) => ({ key, label: key, machine: "desk", guess });
  const told = (...items) => plain(whoNeeds(items));
  assert.equal(told(), "");
  assert.equal(told(need("a")), "a on desk needs you");
  assert.equal(told(need("a"), need("a", true)), "a on desk needs you");
  assert.equal(told(need("a", true)), "a on desk may need you");
  assert.equal(told(need("a", true), need("b", true)), "2 agents may need you");
  assert.equal(told(need("a"), need("b"), need("c", true)), "2 agents need you, and 1 more may");
  assert.equal(told(need("a"), need("b", true)), "1 agent needs you, and 1 more may");
  assert.equal(headline([], "", []), "Nothing is running");
  assert.equal(plain(headline([need("a")], "1 idle", [{ name: "laptop", since: "" }])), "a on desk needs you. 1 idle. laptop has not been heard from");
});

test("a card says why, who, since when, and how certain", () => {
  const card = (more) => {
    const { items: [first], now } = answer([], { items: [item("s1", "question", more)] });
    const { look, why, who, wait, how, where } = cardOf(first, now);
    return [look, why, who, wait, how, where].map(plain);
  };
  assert.deepEqual(card(), ["sure", "Asks a question", "name-s1", "for 10 min", "reported", "on desk"]);
  assert.deepEqual(card({ certainty: "inferred", parent_label: "lead" }).slice(3), ["for 10 min", "a guess", "on desk, started by lead"]);
  const [look, , , wait, how] = card({ last_known: true, known_at: time(55) });
  assert.equal(look, "past");
  assert.match(wait, /^since /); // not how long: whether it still waits is not known
  assert.match(how, /^last known /);
  assert.equal(card({ reason: "from a newer vigil" })[1], "Needs you");
});

test("a label is cleaned of what turns the text around it", () => {
  const marks = [0x61c, 0x200e, 0x200f, 0x202a, 0x202e, 0x2066, 0x2069].map((code) => String.fromCharCode(code)).join("");
  assert.equal(clean(`a${marks}b`), "ab");
  assert.equal(clean("سلام <b>"), "سلام <b>");
  const [s1] = answer([lane("s1", { label: `${marks}demo` })]).lanes;
  assert.equal(s1.label, "demo");
});

test("the key explains what is drawn and no more", () => {
  const quiet = answer([lane("s1")]);
  assert.deepEqual([...marksOf(quiet, rows(quiet))], ["running"]);
  const busy = answer([lane("s1", { state: "idle" }), lane("w1", { parent: "s1", kind: "worker" }), lane("a1", { parent: "s1", end: 4 })], { items: [item("s1", "asked", { certainty: "inferred" })] });
  assert.deepEqual([...marksOf(busy, rows(busy))].sort(), ["folded", "idle", "maybe", "running", "worker"]);
});

test("an answer that is not lanes is refused, and a bad lane left out", () => {
  assert.throws(() => answer([], { cursor: "x" }), /not lanes/);
  assert.equal(answer([lane("s1"), { ...lane("s2"), start: "?" }, lane("s3", { machine: "gone" })]).lanes.length, 1);
});
