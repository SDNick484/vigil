/* What the server would send: a pure function of the data and a time. No DOM here. */
"use strict";
const VigilLayout = (() => {
  const MIN = 60000;
  const ms = (s) => (s === null || s === undefined ? null : Date.parse(s));
  const HARNESS = { "claude-code": "Claude Code", antigravity: "Antigravity" };
  const KIND = { main: "lead", subagent: "subagent", workflow: "workflow", worker: "worker" };
  const WORD = { running: "running", idle: "idle", requires_action: "waiting on you", unknown: "not known", done: "finished" };
  const ASK = { execute: "run a command", edit: "edit a file", read: "read a file", search: "search" };
  const HANDOFF = [["offered", "Offered"], ["running", "Started"], ["waiting", "Waited"], ["finished", "Finished"], ["taken", "Taken"]];

  const hm = (t) => new Date(t).toISOString().slice(11, 16);
  const span = (d) => {
    const s = Math.max(0, Math.floor(d / 1000));
    if (s < 60) return s + "s";
    const m = Math.floor(s / 60);
    return m < 60 ? m + "m" : Math.floor(m / 60) + "h " + String(m % 60).padStart(2, "0") + "m";
  };
  const count = (n) => (n < 1000 ? String(n) : n < 1e6 ? (n / 1e3).toFixed(n < 1e4 ? 1 : 0) + "k" : (n / 1e6).toFixed(1) + "M");

  function prepare(fx) {
    const start = ms(fx.meta.window.start), end = ms(fx.meta.window.end);
    const runs = fx.runs.map((r) => ({
      ...r, start: ms(r.start), end: ms(r.end), kids: [],
      segs: r.segments.map((s) => ({ ...s, from: ms(s.from), to: ms(s.to) })),
      tools: [], usage: [], handoff: [], asks: [],
      tail: r.id.startsWith("syn-") ? r.id : r.id.split("-").pop(),
    }));
    const byId = new Map(runs.map((r) => [r.id, r]));
    for (const r of runs) if (r.parent) byId.get(r.parent).kids.push(r);
    for (const e of fx.events) {
      const r = byId.get(e.run), t = ms(e.t);
      if (!r) continue;
      if (e.name === "tool.started") r.tools.push([t, e.attrs["vigil.tool.kind"]]);
      if (e.name === "usage.recorded") r.usage.push([t, e.attrs["gen_ai.usage.output_tokens"]]);
      if (e.name === "handoff.changed") r.handoff.push([t, e.attrs["vigil.handoff.state"]]);
      if (e.name === "permission.requested") r.asks.push([t, e.attrs["vigil.tool.kind"]]);
    }
    for (const r of runs) r.shown = r.handoff.length ? Math.min(r.start, r.handoff[0][0]) : r.start;
    const machines = fx.machines.map((m) => ({ ...m, silent: m.silent.map((s) => ({ from: ms(s.from), to: ms(s.to), kind: s.kind })) }));
    const needs = fx.needs_you.map((n) => ({ ...n, since: ms(n.since), until: ms(n.until) }));
    const d = { start, end, runs, byId, machines, needs, machine: new Map(machines.map((m) => [m.id, m])) };
    d.moves = findMoves(d);
    return d;
  }

  const visible = (r, t) => r.shown <= t;
  const open = (r, t) => visible(r, t) && (r.end === null || t < r.end);
  const live = (r, t) => open(r, t) || r.kids.some((k) => live(k, t));
  const under = (r) => r.kids.flatMap((k) => [k, ...under(k)]);
  const itemFor = (d, r, t) => d.needs.find((n) => n.run === r.id && n.since <= t && (n.until === null || t < n.until));
  const sleeping = (d, r, t) => d.machine.get(r.machine).silent.find((s) => s.from <= t && t < s.to);

  function stateOf(r, t) {
    if (!open(r, t)) return { state: "done", since: r.end, guess: false };
    let i = r.segs.findIndex((s) => s.from <= t && t < s.to);
    if (i < 0) i = t < r.start ? 0 : r.segs.length - 1;
    const s = r.segs[i];
    // A state nobody can confirm keeps the last one that was known.
    const known = s.state === "unknown" && i > 0 ? r.segs[i - 1].state : s.state;
    return { state: s.state, known, since: Math.min(s.from, t), guess: s.source === "inferred" };
  }

  function bayOf(d, r, t) {
    const st = stateOf(r, t);
    if (st.state === "done") return "done";
    if (itemFor(d, r, t) || st.known === "requires_action") return "needs";
    if (st.known === "running" || under(r).some((k) => open(k, t) && !itemFor(d, k, t) && stateOf(k, t).known === "running")) return "working";
    return "resting";
  }

  // Every run that has a place of its own on the board: leads, and children pulled out because they need you.
  const places = (d, t) => d.runs.filter((r) => visible(r, t) && (!r.parent || (open(r, t) && itemFor(d, r, t)))).map((r) => [r, r.parent ? "needs" : bayOf(d, r, t)]);

  function findMoves(d) {
    const times = new Set();
    for (const r of d.runs) { times.add(r.shown); if (r.end) times.add(r.end); for (const s of r.segs) times.add(s.from); }
    for (const n of d.needs) { times.add(n.since); if (n.until) times.add(n.until); }
    const moves = [];
    let last = null;
    for (const t of [...times].filter((x) => x >= d.start && x <= d.end).sort((a, b) => a - b)) {
      const now = places(d, t).map(([r, b]) => r.id + b).sort().join();
      if (last !== null && now !== last) {
        if (moves.length && t - moves[moves.length - 1] < 2000) moves.pop();
        moves.push(t);
      }
      last = now;
    }
    return moves;
  }

  function toolsAt(r, t) {
    const total = Object.values(r.tools_by_kind).reduce((a, b) => a + b, 0);
    let mix;
    if (r.end !== null && t >= r.end) mix = Object.entries(r.tools_by_kind);
    else {
      // Kept events are a thinned sample, so scale each kind to its true total.
      mix = Object.entries(r.tools_by_kind).map(([k, n]) => {
        const kept = r.tools.filter((e) => e[1] === k);
        return [k, kept.length ? Math.round((n * kept.filter((e) => e[0] <= t).length) / kept.length) : t >= r.segs[r.segs.length - 1].to ? n : 0];
      });
    }
    mix = mix.filter((e) => e[1]).sort((a, b) => b[1] - a[1]);
    return { total, mix };
  }
  const tokensAt = (r, t) => r.usage.reduce((n, [at, v]) => (at <= t ? n + v : n), 0);

  function trace(d, r, t, scale) {
    const width = Math.max(1000, scale.to - scale.from);
    const at = (x) => (100 * (x - scale.from)) / width;
    const bars = [];
    const stop = Math.min(t, r.end ?? t);
    for (const s of r.segs) {
      if (s.from >= stop) break;
      bars.push({ x: at(s.from), w: at(Math.min(s.to, stop)) - at(s.from), look: s.state, guess: s.source === "inferred", now: s.to > t || t === d.end && r.end === null && s.to >= t });
    }
    // Past the last event of a stalled run there is nothing to vouch for "running".
    const stall = open(r, t) && itemFor(d, r, t);
    if (stall && stall.reason === "stalled") {
      const quiet = at(stall.since - 10 * MIN), b = bars[bars.length - 1];
      bars.push({ x: quiet, w: b.x + b.w - quiet, look: "unknown", guess: false });
      b.w = quiet - b.x;
    }
    for (const s of d.machine.get(r.machine).silent) {
      const a = Math.max(s.from, r.start), b = Math.min(s.to, stop);
      if (b > a) bars.push({ x: at(a), w: at(b) - at(a), look: "asleep", guess: false });
    }
    return bars;
  }

  // Finished children as one mark each, stacked where they overlapped.
  function marks(list, scale) {
    const width = Math.max(1000, scale.to - scale.from), lanes = [];
    const out = list.map((r) => {
      let y = lanes.findIndex((e) => e <= r.start);
      if (y < 0) y = lanes.push(0) - 1;
      lanes[y] = r.end;
      return { x: (100 * (r.start - scale.from)) / width, w: (100 * (r.end - r.start)) / width, y, worker: r.kind === "worker" };
    });
    return { lanes: lanes.length, bars: out };
  }

  function reason(d, r, n) {
    if (n.reason === "permission") {
      const ask = r.asks.filter((a) => a[0] <= n.since).pop();
      return "Asks permission to " + ((ask && ASK[ask[1]]) || "continue");
    }
    if (n.reason === "question") return "Asked you a question";
    if (n.reason === "reply") return "Probably waiting for your reply";
    return "Nothing heard since " + hm(n.since - 10 * MIN) + ", may be stalled";
  }

  function strip(d, r, t, scale, depth, pulled) {
    const st = stateOf(r, t), n = open(r, t) ? itemFor(d, r, t) : null, nap = open(r, t) && sleeping(d, r, t);
    const tools = toolsAt(r, t), kin = under(r).filter((k) => visible(k, t));
    const parent = r.parent && d.byId.get(r.parent);
    const look = n ? "requires_action" : st.state;
    const guess = n ? n.certainty === "inferred" : st.guess;
    const since = n ? n.since : st.since;
    const until = nap && !n ? nap.from : t;
    const offered = t < r.start;
    const v = {
      key: r.id, type: "strip", depth, look, guess, full: !depth || r.kind === "worker",
      lead: !depth, other: r.harness !== "claude-code",
      time: st.state === "done" ? hm(st.since) : span(until - since),
      word: offered ? "offered" : n && n.reason === "stalled" ? "silent" : guess && n ? "maybe waiting" : WORD[look],
      name: r.label, tail: r.tail, kind: KIND[r.kind],
      harness: HARNESS[r.harness] || r.harness, machine: d.machine.get(r.machine).label,
      from: pulled && parent ? { key: parent.id, text: "from " + parent.label + " " + parent.tail } : null,
      bars: trace(d, r, t, scale),
      tools: tools.mix.slice(0, 3), more: tools.mix.slice(3).reduce((a, e) => a + e[1], 0), calls: tools.mix.reduce((a, e) => a + e[1], 0),
      tokens: count(tokensAt(r, t)),
      kids: kin.length ? { live: kin.filter((k) => open(k, t)).length, done: kin.filter((k) => !open(k, t)).length } : null,
      reason: n ? { text: reason(d, r, n), certainty: guess ? "Guess" : "Reported" } : null,
      asleep: nap ? r.machine + " asleep " + span(t - nap.from) + ", last known state" : null,
      note: st.state === "unknown" ? "State not known, was " + WORD[st.known] : null,
      handoff: r.handoff.length ? HANDOFF.map(([k, text]) => {
        const hit = r.handoff.find((h) => h[1] === k && h[0] <= t);
        const cur = r.handoff.filter((h) => h[0] <= t).pop();
        return { text: k === "waiting" && cur && cur[1] === k ? "Waiting" : text, at: hit ? hm(hit[0]) : null, now: Boolean(cur && cur[1] === k), need: k === "waiting" };
      }) : null,
      detail: [
        ["Model", r.model],
        ["Started", (r.clipped_start ? "before " : "") + hm(r.start)],
        ...(r.end && t >= r.end ? [["Ended", hm(r.end) + ", after " + span(r.end - r.start)]] : []),
        ["Tool calls", tools.mix.map(([k, c]) => k + " " + c).join(", ") || "none"],
        ["Tokens out", tokensAt(r, t).toLocaleString("en-US")],
        ["States", r.segs.filter((s) => s.from <= t).slice(-5).map((s) => hm(s.from) + " " + WORD[s.state] + (s.source === "inferred" ? " (guess)" : "")).join(", ")],
      ],
    };
    return v;
  }

  function family(d, top, t, opened, rows) {
    const scale = { from: top.shown, to: top.end !== null && top.end <= t && !under(top).some((k) => open(k, t)) ? top.end : t };
    const topOpen = open(top, t);
    const walk = (r, depth) => {
      rows.push(strip(d, r, t, scale, depth, false));
      const kids = r.kids.filter((k) => visible(k, t));
      const away = kids.filter((k) => open(k, t) && itemFor(d, k, t));
      const stay = kids.filter((k) => !away.includes(k) && (live(k, t) || (k.kind === "worker" && topOpen)));
      const gone = kids.filter((k) => !away.includes(k) && !stay.includes(k)).flatMap((k) => [k, ...under(k)]);
      stay.sort((a, b) => (b.kind === "worker") - (a.kind === "worker") || a.start - b.start);
      for (const k of away) rows.push({ key: "slot-" + k.id, type: "slot", depth: depth + 1, to: k.id, name: k.label + " " + k.tail });
      for (const k of stay) walk(k, depth + 1);
      if (gone.length) {
        const isOpen = opened.has(r.id);
        gone.sort((a, b) => a.start - b.start);
        rows.push({ key: "gone-" + r.id, type: "gone", depth: depth + 1, owner: r.id, n: gone.length, open: isOpen, ...marks(gone, scale), tokens: count(gone.reduce((a, k) => a + tokensAt(k, t), 0)) });
        if (isOpen) for (const k of gone) rows.push(strip(d, k, t, scale, depth + 1 + (k.depth - gone[0].depth > 0 ? 1 : 0), false));
      }
    };
    walk(top, 0);
  }

  function at(d, t, opened) {
    const bays = { needs: [], working: [], resting: [], done: [] }, tally = { needs: 0, working: 0, resting: 0, done: 0 };
    const placed = places(d, t);
    const asleep = (r) => Boolean(sleeping(d, r, t));
    const rank = {
      needs: ([a], [b]) => {
        const na = itemFor(d, a, t), nb = itemFor(d, b, t);
        return asleep(a) - asleep(b) || (na.certainty === "inferred") - (nb.certainty === "inferred") || na.since - nb.since;
      },
      done: ([a], [b]) => b.end - a.end,
    };
    for (const bay of Object.keys(bays)) {
      const here = placed.filter((p) => p[1] === bay).sort(rank[bay] || (([a], [b]) => a.start - b.start));
      tally[bay] = here.length;
      for (const [r] of here) {
        if (r.parent) bays[bay].push(strip(d, r, t, { from: r.shown, to: t }, 0, true));
        else family(d, r, t, opened, bays[bay]);
      }
    }
    // "Working" counts agents, not strips: a lead with nine subagents is ten.
    tally.working = d.runs.filter((r) => open(r, t) && !itemFor(d, r, t) && stateOf(r, t).known === "running").length;
    const machines = d.machines.map((m) => {
      const nap = m.silent.find((s) => s.from <= t && t < s.to), slept = m.silent.filter((s) => s.to <= t).pop();
      const mine = d.runs.filter((r) => r.machine === m.id && open(r, t)).length;
      return { name: m.label, asleep: Boolean(nap), text: nap ? "asleep since " + hm(nap.from) + ", " + span(t - nap.from) : mine ? mine + " open" : "nothing open", past: slept ? "slept " + hm(slept.from) + " to " + hm(slept.to) : null };
    });
    return { t, clock: hm(t), bays, tally, machines };
  }
  return { prepare, at, hm };
})();
