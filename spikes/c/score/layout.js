/* The part the server would own: a pure function from recorded data and a time
   window to a layout. It knows rows, segments, marks and links, and no pixels. */
(function () {
  'use strict';
  const MIN = 60000;
  const LINGER = 2 * MIN; // a finished child keeps its stave this long, so rows do not snap shut
  const ms = (s) => (s === null || s === undefined ? null : Date.parse(s));

  function prepare(fx) {
    const runs = new Map();
    for (const r of fx.runs) {
      runs.set(r.id, {
        id: r.id, parent: r.parent, machine: r.machine, harness: r.harness, label: r.label,
        kind: r.kind, model: r.model, start: ms(r.start), end: ms(r.end), clipped: !!r.clipped_start,
        tools: r.tools_by_kind, tokens: r.tokens, children: [], marks: [], minutes: new Map(),
        compactions: [], endInferred: false,
        segs: r.segments.map((s) => ({
          from: ms(s.from), to: ms(s.to), state: s.state, on: s.waiting_on, inferred: s.source === 'inferred',
        })).filter((s) => s.to > s.from),
      });
    }
    for (const r of runs.values()) if (r.parent) runs.get(r.parent).children.push(r.id);

    const calls = new Map();
    const handoffs = new Map();
    for (const e of fx.events) {
      const run = runs.get(e.run);
      const t = ms(e.t);
      const id = e.attrs['gen_ai.tool.call.id'];
      if (e.name === 'tool.started') {
        const mark = { kind: e.attrs['vigil.tool.kind'], from: t, to: null };
        calls.set(id, mark);
        run.marks.push(mark);
      } else if (e.name === 'tool.finished') {
        if (calls.has(id)) calls.get(id).to = t;
      } else if (e.name === 'usage.recorded') {
        const m = Math.floor(t / MIN) * MIN;
        run.minutes.set(m, (run.minutes.get(m) || 0) + e.attrs['gen_ai.usage.output_tokens']);
      } else if (e.name === 'context.compacted') {
        run.compactions.push(t);
      } else if (e.name === 'agent.finished' || e.name === 'session.ended') {
        run.endInferred = e.source === 'inferred';
      } else if (e.name === 'handoff.changed') {
        const h = handoffs.get(e.run) || {};
        const s = e.attrs['vigil.handoff.state'];
        if (!(s in h)) h[s] = t;
        handoffs.set(e.run, h);
      }
    }
    return {
      start: ms(fx.meta.window.start), end: ms(fx.meta.window.end), runs, handoffs,
      machines: fx.machines.map((m) => ({
        id: m.id, label: m.label, gaps: m.silent.map((g) => ({ from: ms(g.from), to: ms(g.to) })),
      })),
      needs: fx.needs_you.map((n) => ({
        id: n.id, run: n.run, machine: n.machine, reason: n.reason, since: ms(n.since),
        until: ms(n.until), inferred: n.certainty === 'inferred',
      })),
      thinning: { kept: fx.meta.thinning.tool_calls_kept, total: fx.meta.thinning.tool_calls_total },
    };
  }

  const openNeeds = (m, t) => m.needs.filter((n) => n.since <= t && (n.until === null || n.until > t));
  const gapAt = (machine, t) => machine.gaps.find((g) => g.from <= t && t < g.to) || null;
  const descendants = (m, id) => m.runs.get(id).children.flatMap((c) => [c, ...descendants(m, c)]);

  // Cut one segment around the times its machine was silent.
  function cut(seg, gaps) {
    let parts = [seg];
    for (const g of gaps) {
      parts = parts.flatMap((p) => {
        if (g.to <= p.from || g.from >= p.to) return [p];
        const out = [];
        if (g.from > p.from) out.push({ ...p, to: g.from });
        if (g.to < p.to) out.push({ ...p, from: g.to });
        return out;
      });
    }
    return parts;
  }

  function stateAt(m, run, machine, t) {
    if (run.end !== null && run.end <= t) return { name: 'finished', since: run.end, inferred: run.endInferred };
    const seg = run.segs.find((s) => s.from <= t && t < s.to) || run.segs[run.segs.length - 1];
    const base = {
      name: seg.state, on: seg.on, since: seg.from, inferred: seg.inferred,
      atLeast: run.clipped && seg.from === m.start,
    };
    const gap = gapAt(machine, t);
    if (gap) return { name: 'asleep', since: gap.from, inferred: false, was: base };
    const stall = openNeeds(m, t).find((n) => n.run === run.id && n.reason === 'stalled');
    if (stall) return { name: 'stalled', since: stall.since - 10 * MIN, inferred: stall.inferred };
    return base;
  }

  function buildRow(m, run, machine, from, t, kind, depth) {
    const hasNeed = openNeeds(m, t).some((n) => n.run === run.id);
    const segs = [];
    for (const s of run.segs) {
      if (s.from > t || s.to < from) continue;
      const live = s.from <= t && (t < s.to || (run.end === null && s.to === m.end));
      for (const p of cut({ ...s, to: Math.min(s.to, t) }, machine.gaps)) {
        if (p.to < from) continue;
        // Red is for a wait that is open now. A settled wait keeps its shape and gives up its color.
        segs.push({ ...p, from: Math.max(p.from, from), open: live && hasNeed && s.state === 'requires_action', whole: s });
      }
    }
    const stall = openNeeds(m, t).find((n) => n.run === run.id && n.reason === 'stalled');
    if (stall && segs.length) {
      const last = segs.pop();
      const silent = Math.max(stall.since - 10 * MIN, last.from);
      if (silent > last.from) segs.push({ ...last, to: silent });
      segs.push({ ...last, from: silent, state: 'stalled', inferred: stall.inferred, open: true });
    }
    const limit = Math.min(t, run.end === null ? t : run.end);
    const marks = run.marks.filter((k) => k.from <= t && (k.to === null || k.to >= from)).map((k) => ({
      kind: k.kind, from: Math.max(k.from, from), to: Math.min(k.to === null ? limit : k.to, limit),
    }));
    const minutes = [...run.minutes].filter(([a]) => a <= t && a + MIN > from).sort((a, b) => a[0] - b[0])
      .map(([a, n]) => ({ from: Math.max(a, run.start, from), to: Math.min(a + MIN, limit), n }));
    const still = kind === 'main' && !marks.length && segs.every((s) => s.state === 'idle');
    return {
      type: 'run', id: run.id, label: run.label, size: still ? 'still' : kind === 'main' && run.end !== null && run.end <= t ? 'child' : kind, depth, kind: run.kind,
      harness: run.harness, state: stateAt(m, run, machine, t), segs, marks, minutes,
      compactions: run.compactions.filter((c) => c >= from && c <= t),
      enters: !run.clipped && run.start >= from ? run.start : null,
      leaves: run.end !== null && run.end <= t && run.end >= from ? run.end : null,
      endInferred: run.endInferred,
    };
  }

  // Greedy packing of overlapping spans into as few lanes as possible.
  function pack(items, maxLanes) {
    const ends = [];
    return items.map((it) => {
      let lane = ends.findIndex((e) => e <= it.from);
      if (lane < 0) lane = ends.length;
      ends[lane] = it.to;
      return { ...it, lane: Math.min(lane, maxLanes - 1) };
    });
  }

  function at(m, t, spanMin, opened) {
    const from = Math.max(m.start, t - spanMin * MIN);
    const links = [];
    const systems = m.machines.map((machine) => {
      const rows = [];
      const earlier = [];
      const roots = [...m.runs.values()].filter((r) => r.machine === machine.id && !r.parent && r.start <= t);
      for (const root of roots) {
        if (root.end !== null && root.end < from) {
          earlier.push({ label: root.label, end: root.end });
          continue;
        }
        rows.push(buildRow(m, root, machine, from, t, 'main', 0));
        const kids = descendants(m, root.id).map((id) => m.runs.get(id)).filter((r) => r.start <= t);
        const shown = [];
        const folded = [];
        for (const k of kids) {
          const finished = k.end !== null && k.end <= t;
          if (!finished || t - k.end < LINGER) shown.push(k);
          else if (k.kind === 'worker' && k.end >= from) shown.push(k); // a hand-off keeps its stave while in view
          else folded.push(k);
        }
        if (folded.length) {
          const inView = folded.filter((k) => k.end >= from);
          rows.push({
            type: 'group', id: root.id + '/finished', root: root.id, label: root.label, count: folded.length,
            open: opened.has(root.id), depth: 1,
            spans: pack(inView.sort((a, b) => a.start - b.start)
              .map((k) => ({ from: Math.max(k.start, from), to: k.end })), 5),
          });
          if (opened.has(root.id)) shown.push(...inView);
        }
        const visible = new Set([root.id, ...shown.map((k) => k.id)]);
        const place = (parentId, depth) => {
          const mine = shown.filter((k) => {
            let p = k.parent;
            while (!visible.has(p)) p = m.runs.get(p).parent;
            return p === parentId;
          }).sort((a, b) => a.start - b.start);
          for (const k of mine) {
            rows.push(buildRow(m, k, machine, from, t, k.kind === 'worker' ? 'worker' : 'child', depth));
            const h = m.handoffs.get(k.id);
            if (h) {
              if (h.offered >= from && h.offered <= t) links.push({ type: 'offer', from: parentId, to: k.id, t: h.offered });
              if (h.taken >= from && h.taken <= t) links.push({ type: 'take', from: k.id, to: parentId, t: h.taken, since: h.finished });
            } else if (k.start >= from) links.push({ type: 'spawn', from: parentId, to: k.id, t: k.start });
            place(k.id, depth + 1);
          }
        };
        place(root.id, 1);
      }
      return {
        id: machine.id, label: machine.label, rows, earlier, asleep: gapAt(machine, t),
        gaps: machine.gaps.filter((g) => g.from < t && g.to > from)
          .map((g) => ({ from: Math.max(g.from, from), to: Math.min(g.to, t), whole: g, ongoing: g.to > t })),
      };
    });

    const counts = {};
    for (const r of m.runs.values()) {
      if (r.start > t) continue;
      const s = stateAt(m, r, m.machines.find((x) => x.id === r.machine), t).name;
      counts[s] = (counts[s] || 0) + 1;
    }
    const needs = openNeeds(m, t).map((n) => {
      const gap = gapAt(m.machines.find((x) => x.id === n.machine), t);
      return { ...n, label: m.runs.get(n.run).label, lastKnown: gap ? gap.from : null };
    });
    return { from, t, systems, links, counts, needs };
  }

  // Every run in the recording, one thin line each, packed.
  function overview(m) {
    return m.machines.map((machine) => {
      const items = [...m.runs.values()].filter((r) => r.machine === machine.id)
        .sort((a, b) => a.start - b.start)
        .map((r) => ({ from: r.start, to: r.end === null ? m.end : r.end, segs: r.segs.flatMap((s) => cut(s, machine.gaps)) }));
      const lanes = pack(items, 99);
      return { label: machine.label, gaps: machine.gaps, lanes, height: 1 + Math.max(...lanes.map((l) => l.lane)) };
    });
  }

  window.ScoreLayout = { prepare, at, overview };
})();
