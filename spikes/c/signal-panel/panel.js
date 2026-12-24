"use strict";
/* Part 1 (layout) is a pure function of the data, a time, and the set of opened parents. In the
   real tool it runs on the server. Part 2 (drawing) only turns its times and rows into pixels. */
(() => {
  const F = window.VIGIL_FIXTURE;
  const MIN = 60000;
  const ms = (s) => (s ? Date.parse(s) : null);
  const START = ms(F.meta.window.start);
  const END = ms(F.meta.window.end);

  // ---------------------------------------------------------------- data, parsed once
  const runs = F.runs.map((r) => ({
    ...r, from: ms(r.start), to: ms(r.end), kids: [],
    segs: r.segments.map((s) => ({
      from: ms(s.from), to: ms(s.to), state: s.state, on: s.waiting_on, guess: s.source === "inferred",
    })),
  }));
  const byId = new Map(runs.map((r) => [r.id, r]));
  for (const r of runs) if (r.parent) byId.get(r.parent).kids.push(r);
  const needs = F.needs_you.map((n) => ({ ...n, from: ms(n.since), to: ms(n.until) }));
  const machines = F.machines.map((m) => ({
    ...m, sleeps: m.silent.map((s) => ({ from: ms(s.from), to: ms(s.to) })),
  }));
  const machineOf = new Map(machines.map((m) => [m.id, m]));
  for (const e of F.events) {
    if (e.name === "handoff.changed") {
      const r = byId.get(e.run);
      (r.handoff ||= {})[e.attrs["vigil.handoff.state"]] ??= ms(e.t);
    }
  }

  const hhmm = (t) => new Date(t).toISOString().slice(11, 16);
  const span = (d) => (d < MIN ? `${Math.floor(d / 1000)} s`
    : d < 90 * MIN ? `${Math.floor(d / MIN)} min` : `${(d / 60 / MIN).toFixed(1)} h`);

  // ---------------------------------------------------------------- part 1: layout
  const asleepAt = (m, t) => m.sleeps.find((s) => s.from <= t && t < s.to);
  const WAIT = { permission: "waiting for permission", question: "asking a question", reply: "waiting on a reply" };
  const BRIEF = { permission: "asks permission", question: "asking", reply: "waiting" };
  const NEED = { permission: "Asks for permission", question: "Asks a question", reply: "Waiting on a reply", stalled: "Stalled, no events" };

  function status(r, t) {
    if (r.to !== null && r.to <= t) {
      if (r.kind === "main") return { key: "closed", text: `closed ${hhmm(r.to)}` };
      const taken = r.handoff?.taken;
      return { key: "closed", brief: taken && taken <= t ? `taken ${hhmm(taken)}` : undefined, text: `finished ${hhmm(r.to)}${taken && taken <= t ? `, taken ${hhmm(taken)}` : ""}` };
    }
    const seg = r.segs.find((s) => s.from <= t && t < s.to) || r.segs[r.segs.length - 1];
    let first = seg;
    for (let i = r.segs.indexOf(seg) - 1; i >= 0 && r.segs[i].state === seg.state && r.segs[i].on === seg.on; i--) first = r.segs[i];
    const word = seg.state === "requires_action" ? WAIT[seg.on] : seg.state === "unknown" ? "state unknown" : seg.state;
    if (asleepAt(machineOf.get(r.machine), t)) return { key: "asleep", text: `last known: ${word}`, brief: `last: ${BRIEF[seg.on] || word}` };
    const stall = needs.find((n) => n.run === r.id && n.reason === "stalled" && n.from <= t && (n.to === null || t < n.to));
    if (stall) return { key: "stalled", lit: "caution", guess: true, brief: `silent ${span(t - stall.from + 10 * MIN)}`, text: `no events for ${span(t - stall.from + 10 * MIN)}`, stall: stall.from };
    const clipped = first.from === START && r.clipped_start;
    const text = `${word} ${clipped ? "over " : ""}${span(t - first.from)}`;
    if (seg.state === "running") return { key: "running", lit: "clear", guess: seg.guess, text };
    if (seg.state === "idle") return { key: "idle", guess: seg.guess, text };
    if (seg.state === "unknown") return { key: "unknown", lit: "caution", guess: true, text, brief: `unknown ${span(t - first.from)}` };
    const brief = `${BRIEF[seg.on]} ${span(t - first.from)}`;
    return seg.guess ? { key: "reply", lit: "caution", guess: true, text, brief } : { key: "stop", lit: "stop", text, brief };
  }

  // Segments up to t, with the machine's sleep cut out of them.
  function pieces(r, t, st) {
    const out = [];
    let segs = r.segs.filter((s) => s.from < t).map((s) => ({ ...s, to: Math.min(s.to, t) }));
    if (st.stall) {
      segs = segs.flatMap((s) => (s.to <= st.stall ? [s]
        : [{ ...s, to: st.stall }, { ...s, from: Math.max(s.from, st.stall), guess: true }]));
    }
    for (const s of segs) {
      let parts = [s];
      for (const z of machineOf.get(r.machine).sleeps) {
        parts = parts.flatMap((p) => [
          { ...p, to: Math.min(p.to, z.from) }, { ...p, from: Math.max(p.from, z.to), cont: p.from < z.to },
        ].filter((q) => q.to > q.from));
      }
      parts.forEach((p, i) => out.push({ ...p, cont: i > 0 || p.cont, lit: s.to === t && r.to !== t ? st.lit : null }));
    }
    return out;
  }

  const over = (r, t) => r.to !== null && r.to <= t;
  const allOver = (r, t) => over(r, t) && r.kids.every((k) => k.from > t || allOver(k, t));
  const flat = (r, t) => [r, ...r.kids.filter((k) => k.from <= t).flatMap((k) => flat(k, t))];

  function layout(t, opened) {
    const groups = machines.map((m) => {
      const rows = [];
      const add = (r, depth) => {
        const st = status(r, t);
        const kids = r.kids.filter((k) => k.from <= t);
        // A hand-off keeps its own line. Any other finished child folds into its parent.
        const done = kids.filter((k) => k.kind !== "worker" && allOver(k, t));
        const folded = opened.has(r.id) ? [] : done.flatMap((k) => flat(k, t));
        rows.push({
          run: r, id: r.id, parent: r.parent, depth, st, closed: over(r, t), pieces: pieces(r, t, st),
          end: over(r, t) ? r.to : t, folded: folded.map((k) => ({ from: k.from, to: k.to })),
          doneCount: done.flatMap((k) => flat(k, t)).length, opened: opened.has(r.id),
        });
        // Latest start nearest the parent, so no branch crosses a sibling.
        kids.filter((k) => opened.has(r.id) || !done.includes(k))
          .sort((a, b) => b.from - a.from || a.id.localeCompare(b.id))
          .forEach((k) => add(k, depth + 1));
      };
      const mains = runs.filter((r) => r.machine === m.id && !r.parent && r.from <= t);
      mains.filter((r) => !over(r, t)).forEach((r) => add(r, 0));
      mains.filter((r) => over(r, t)).sort((a, b) => b.to - a.to).forEach((r) => add(r, 0));
      const sleeps = m.sleeps.filter((s) => s.from <= t).map((s) => ({ from: s.from, to: Math.min(s.to, t), on: t < s.to }));
      return { machine: m, rows, sleeps };
    });
    const items = needs.filter((n) => n.from <= t && (n.to === null || t < n.to))
      .map((n) => ({ ...n, known: !!n.last_known && ms(n.last_known.from) <= t && t < ms(n.last_known.to) }))
      .sort((a, b) => (a.certainty === "reported" ? 0 : 1) - (b.certainty === "reported" ? 0 : 1) || a.from - b.from);
    return { t, groups, items };
  }

  // ---------------------------------------------------------------- part 2: drawing
  const $ = (id) => document.getElementById(id);
  const NS = "http://www.w3.org/2000/svg";
  const svg = (name, attrs, parent, text) => {
    const n = document.createElementNS(NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text !== undefined) n.textContent = text;
    if (parent) parent.append(n);
    return n;
  };
  const el = (name, cls, parent) => {
    const n = document.createElement(name);
    if (cls) n.className = cls;
    if (parent) parent.append(n);
    return n;
  };
  const setText = (n, s) => { if (n.textContent !== s) n.textContent = s; };

  // Keep one element per key, so focus survives a redraw.
  function sync(box, items, key, make, update) {
    const old = box._keys || new Map();
    const now = new Map();
    let at = box.firstElementChild;
    for (const it of items) {
      const k = key(it);
      const n = old.get(k) || make(it);
      now.set(k, n);
      old.delete(k);
      if (n === at) at = at.nextElementSibling; else box.insertBefore(n, at);
      update(n, it);
    }
    for (const n of old.values()) n.remove();
    box._keys = now;
  }

  function lamp(g, key, guess, x, y, r = 8) {
    const cls = `lamp ${key}${guess ? " guess" : ""}`;
    if (key === "stop" || key === "reply") {
      svg("rect", { class: cls, x: x - r, y: y - r, width: 2 * r, height: 2 * r }, g);
      if (key === "stop") svg("path", { class: "glyph", d: `M${x} ${y - r / 2}V${y + r / 2}` }, g);
    } else if (key === "unknown") {
      svg("path", { class: cls, d: `M${x} ${y - r - 2}l${r + 2} ${r + 2}l${-r - 2} ${r + 2}l${-r - 2} ${-r - 2}z` }, g);
    } else if (key !== "closed") {
      svg("circle", { class: cls, cx: x, cy: y, r }, g);
    }
  }

  // One stretch of line. Width is the state; dashes are a guess; dots are unknown; two rails, a worker.
  function track(g, d, p, o) {
    const w = p.state === "running" ? 6 : p.state === "requires_action" ? 3.5 : p.state === "unknown" ? 5 : 2;
    const cls = `t ${p.lit ? `lit-${p.lit}` : o.closed ? "closed" : ""}`;
    const a = { class: cls, d, "stroke-width": o.worker ? w + 2 : w };
    if (p.state === "unknown") { a["stroke-dasharray"] = "0.1 8"; a["stroke-linecap"] = "round"; }
    else if (p.guess) a["stroke-dasharray"] = "9 5";
    svg("path", a, g);
    if (o.worker) svg("path", { class: "core", d, "stroke-width": w - 1.5 }, g);
    if (p.state === "requires_action" && !p.guess) svg("path", { class: cls, d, "stroke-width": 11, "stroke-dasharray": "2 6" }, g);
  }

  const opened = new Set();
  let now = END, playing = false, picked = null;
  const RATE = 120; // fixture seconds per second
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");

  function draw() {
    const L = layout(now, opened);
    const panel = $("panel");
    const W = panel.clientWidth;
    const phone = window.innerWidth <= 720;
    const side = phone ? 164 : 330;
    const plot = W - side;
    const recent = 30 * MIN;
    const left = phone ? 6 : 16;
    const lampX = plot + (phone ? 14 : 20);
    const wide = plot - left;

    // Two scales: the last minutes large, everything earlier squeezed into at most 38% (24% on a phone).
    const early = Math.max(0, now - recent - START);
    const joint = left + Math.min(wide * (phone ? 0.24 : 0.38), wide * early / (early + recent));
    const cut = now - recent;
    const X = (t) => (t >= cut ? joint + (plot - joint) * (t - cut) / recent
      : early ? left + (joint - left) * Math.max(0, t - START) / early : left);

    // Rows
    const H = phone ? { head: 66, machine: 30, main: 50, child: 34, closed: 36, loop: 8, pad: 6 }
      : { head: 64, machine: 36, main: 56, child: 27, closed: 30, loop: 16, pad: 12 };
    let y = H.head;
    const rows = [], heads = [];
    for (const G of L.groups) {
      G.top = y;
      heads.push({ G, y, h: H.machine });
      y += H.machine;
      for (const r of G.rows) {
        r.h = r.depth ? H.child : r.closed ? H.closed : H.main;
        const lift = r.folded.length && (r.depth || r.closed) ? H.loop : 0;
        r.top = y;
        r.h += lift;
        r.y = y + (r.h + lift) / 2 + (r.folded.length && !lift ? 4 : 0);
        rows.push(r);
        y += r.h;
      }
      y += H.pad;
      G.bottom = y;
    }
    const need = y;
    panel.style.minHeight = `${need + 4}px`;
    const tall = Math.max(need, panel.clientHeight);
    const rowOf = new Map(rows.map((r) => [r.id, r]));

    const art = $("art");
    art.setAttribute("width", W);
    art.setAttribute("height", tall);
    art.replaceChildren();
    const pat = svg("pattern", { id: "hatch", width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, svg("defs", {}, art));
    svg("path", { class: "hatch", d: "M0 0V7" }, pat);

    const pickRow = picked && rowOf.get(picked);
    if (pickRow) svg("rect", { class: "pick", x: 0, y: pickRow.top, width: W, height: pickRow.h }, art);

    // Time seams and their figures
    const taken = [plot];
    const figure = (x, s, force) => {
      if (!force && (x < left + 14 || taken.some((q) => Math.abs(q - x) < 48))) return;
      taken.push(x);
      svg("text", { x, y: H.head - 14, "text-anchor": "middle" }, art, s);
    };
    const seams = (a, b, pxPerMin) => {
      const step = [1, 5, 10, 15, 30, 60].find((s) => s * pxPerMin >= 60) || 60;
      for (let t = Math.ceil(a / step / MIN) * step * MIN; t < b; t += step * MIN) {
        svg("path", { class: "seam", d: `M${X(t)} ${H.head - 6}V${tall}` }, art);
        figure(X(t), hhmm(t));
      }
    };
    if (early > 0) {
      svg("path", { class: "joint", d: `M${joint - 2} ${H.head - 6}V${tall}M${joint + 2} ${H.head - 6}V${tall}` }, art);
      if (joint > left + 30) figure(joint, hhmm(cut), true);
    }
    seams(Math.max(cut, START), now, (plot - joint) / recent * MIN);
    if (early > 0) seams(START, cut, (joint - left) / early * MIN);
    if (early > 0 && joint - left > 150) svg("text", { x: left, y: 22 }, art, "Earlier, smaller scale");
    if (!phone || joint > 0) svg("text", { x: early > 0 ? joint : left, y: 22 }, art, "Last 30 min");

    L.groups.forEach((G, i) => {
      if (i) svg("path", { class: "sect", d: `M0 ${G.top}H${W}` }, art);
      for (const s of G.sleeps) {
        const x = X(s.from), w = Math.max(3, X(s.to) - x);
        const top = G.top + H.machine, h = G.bottom - H.pad - top;
        svg("rect", { fill: "url(#hatch)", x, y: top, width: w, height: h }, art);
      }
    });
    svg("path", { class: "nowline", d: `M${plot} ${H.head - 6}V${tall}` }, art);

    // Branches first, then lines over them, then marks
    const C = phone ? 5 : 8;
    // Branches of one parent that start within a few pixels share one riser.
    const riser = new Map(), headX = new Map();
    for (const r of [...rows].sort((a, b) => a.depth - b.depth || a.run.from - b.run.from)) {
      const x0 = X(r.run.from);
      if (!r.parent || !rowOf.has(r.parent)) { headX.set(r.id, x0); continue; }
      const up = rowOf.get(r.parent);
      let a = Math.max(x0 - C, headX.get(r.parent) + 3);
      if (up.lastRiser !== undefined && a - up.lastRiser < 7) a = up.lastRiser;
      up.lastRiser = a;
      riser.set(r.id, a);
      headX.set(r.id, Math.max(x0, a + 2 * C));
    }
    const under = svg("g", {}, art), lines = svg("g", {}, art), marks = svg("g", {}, art);
    for (const r of rows) {
      const worker = r.run.kind === "worker";
      const o = { closed: r.closed && !worker, worker };
      const up = r.parent && rowOf.get(r.parent);
      if (up) {
        const a = riser.get(r.id), b = a + C;
        const d = `M${a} ${up.y}L${b} ${up.y + C}V${r.y - C}L${b + C} ${r.y}H${headX.get(r.id)}`;
        const p = { state: worker ? "running" : "idle" };
        track(under, d, p, o);
        if (worker) {
          const k = playing && !calm.matches ? Math.min(1, (now - r.run.handoff.offered) / (RATE * 700)) : 1;
          if (k < 1) {
            const len = 2 * C * 1.414 + (r.y - up.y - 2 * C);
            for (const n of [...under.children].slice(-2)) n.setAttribute("stroke-dasharray", `${len * k} ${len}`);
          }
          svg("path", { class: "dia", d: `M${a} ${up.y - 8}l8 8l-8 8l-8 -8z` }, marks);
          const back = r.run.handoff.taken;
          if (r.closed && back && back <= now) {
            const xe = X(r.run.to), xb = Math.max(X(back), xe + 2 * C);
            track(under, `M${xe} ${r.y}H${xb - 2 * C}L${xb - C} ${r.y - C}V${up.y + C}L${xb} ${up.y}`, { state: "idle" }, o);
            svg("path", { class: "dia", d: `M${xb} ${up.y - 8}l8 8l-8 8l-8 -8z` }, marks);
          }
        }
      }
      const head = headX.get(r.id);
      r.pieces.forEach((p) => {
        const live = p.to === now && !r.closed;
        const a = Math.max(head, X(p.from)), b = Math.max(live ? lampX : X(p.to), a);
        track(lines, `M${a} ${r.y}H${b}`, p, o);
        if (p.state === "requires_action" && !p.cont) {
          svg("rect", { class: `sq ${p.lit ? `lit-${p.lit}` : r.closed ? "closed" : ""}`, x: a - 4.5, y: r.y - 4.5, width: 9, height: 9 }, marks);
        }
      });
      if (r.closed && !(worker && r.run.handoff?.taken <= now)) {
        const xe = Math.max(X(r.end), head);
        svg("path", { class: "t closed", "stroke-width": 3, d: `M${xe} ${r.y - 7}V${r.y + 7}` }, marks);
      }
      // Finished children: one passing loop above the line for each run of overlapping children
      const loops = [];
      for (const k of [...r.folded].sort((p, q) => p.from - q.from)) {
        const a = X(k.from), b = X(k.to), last = loops[loops.length - 1];
        if (last && a < Math.max(last.b, last.a + 22) + 6) { last.b = Math.max(last.b, b); last.n++; }
        else loops.push({ a, b, n: 1 });
      }
      for (const q of loops) {
        const lim = r.closed ? X(r.end) : plot;
        const b = Math.min(Math.max(q.b, q.a + 22), Math.max(lim, q.a + 22));
        svg("path", { class: `t ${r.closed ? "closed" : ""}`, "stroke-width": 2, d: `M${q.a} ${r.y}l9 -9H${b - 9}l9 9` }, under);
        svg("text", { x: (q.a + b) / 2, y: r.y - 13, "text-anchor": "middle" }, marks, String(q.n));
      }
      lamp(marks, r.st.key, r.st.guess, lampX, r.y, r.depth ? 6.5 : 8);
    }

    // Names, as HTML
    const clock = $("clock");
    setText(clock, hhmm(now));
    clock.style.left = `${plot + (phone ? 8 : 12)}px`;
    clock.style.top = phone ? "18px" : "16px";
    const list = [];
    for (const G of L.groups) { list.push(heads.find((h) => h.G === G)); list.push(...G.rows); }
    sync($("lanes"), list, (r) => (r.G ? `machine:${r.G.machine.id}` : r.id), (r) => {
      if (r.G) { const n = el("li", "machine"); n._nm = el("span", "", n); n._st = el("span", "st", n); return n; }
      const n = el("li", "run");
      const nm = el("span", "nm", n);
      n._nm = el("span", "", nm); n._tag = el("span", "tag", nm); n._st = el("span", "st", n);
      return n;
    }, (n, r) => {
      if (r.G) {
        n.style.top = `${r.y}px`; n.style.height = `${r.h}px`;
        setText(n._nm, r.G.machine.label);
        const z = r.G.sleeps[r.G.sleeps.length - 1];
        const open = r.G.rows.some((q) => !q.closed);
        setText(n._st, z?.on ? `asleep ${span(now - z.from)}, since ${hhmm(z.from)}`
          : [open || phone ? "" : "nothing open", z ? (phone ? `slept ${span(z.to - z.from)}` : `slept ${hhmm(z.from)} to ${hhmm(z.to)}`) : ""].filter(Boolean).join(", "));
        return;
      }
      n.className = `run ${r.depth ? "child" : "main"}${r.closed ? " closed" : ""}`;
      const lift = r.y - (r.top + r.h / 2);
      n.style.top = `${r.top + lift}px`; n.style.height = `${r.h}px`;
      n.style.left = `${lampX + (phone ? 14 : 18)}px`;
      setText(n._nm, r.run.label);
      setText(n._tag, r.depth ? r.id.split("-").pop() : r.id);
      setText(n._st, (phone && r.st.brief) || r.st.text);
      if (r.doneCount && !n._b) {
        n._b = el("button", "", n);
        n._b.type = "button";
        n._b.addEventListener("click", () => { opened.has(r.id) ? opened.delete(r.id) : opened.add(r.id); draw(); });
      }
      if (n._b) {
        n._b.hidden = !r.doneCount;
        n._b.setAttribute("aria-expanded", String(r.opened));
        n._b.setAttribute("aria-label", `${r.opened ? "Fold" : "Show"} ${r.doneCount} finished under ${r.run.label} ${r.id}`);
        setText(n._b, phone ? String(r.doneCount) : `${r.opened ? "Fold" : "Show"} ${r.doneCount}${r.depth ? "" : " finished"}`);
      }
    });

    // Needs you
    sync($("needs"), L.items, (n) => n.id, (n) => {
      const li = el("li"), b = el("button", n.certainty === "inferred" ? "guess" : "", li);
      b.type = "button";
      lamp(svg("svg", { viewBox: "0 0 22 22" }, b), n.certainty === "reported" ? "stop" : n.reason === "stalled" ? "stalled" : "reply", n.certainty === "inferred", 11, 11);
      li._who = el("span", "", b); li._why = el("span", "why", b);
      b.addEventListener("click", () => {
        picked = picked === n.run ? null : n.run;
        draw();
        const row = $("lanes")._keys.get(n.run);
        if (picked && row) row.scrollIntoView({ block: "center", behavior: calm.matches ? "auto" : "smooth" });
      });
      return li;
    }, (li, n) => {
      const r = byId.get(n.run);
      setText(li._who, `${NEED[n.reason]}: ${r.label} on ${machineOf.get(n.machine).label}`);
      const since = n.reason === "stalled" ? n.from - 10 * MIN : n.from;
      setText(li._why, `${n.known ? "Last known" : n.certainty === "reported" ? "Reported" : "Inferred"}, for ${span(now - since)}, since ${hhmm(since)}`);
    });
    $("needs").hidden = !L.items.length;
    $("needs-none").hidden = L.items.length > 0;
    setText($("announce"), L.items.length ? `${L.items.length} need you` : "");

    const count = (f) => rows.filter(f).length;
    const run = count((r) => r.st.key === "running"), idle = count((r) => r.st.key === "idle");
    const rest = [["stop", "asking"], ["reply", "waiting"], ["stalled", "stalled"], ["unknown", "unknown"], ["asleep", "asleep"]]
      .map(([k, w]) => [count((r) => r.st.key === k), w]).filter(([n]) => n).map(([n, w]) => `${n} ${w}`);
    setText($("summary"), [`${run} running`, `${idle} idle`, ...rest].join(", "));

    const sc = $("scrub");
    sc.value = (now - START) / 1000;
    sc.setAttribute("aria-valuetext", hhmm(now));
    setText($("shown"), hhmm(now));
    setText($("play"), playing ? "Pause" : "Play");
  }

  // Where the owner was needed, over the scrubber. Unlit: red is only for now.
  function drawMarks() {
    const box = $("marks"), w = box.clientWidth - 16;
    box.replaceChildren();
    for (const n of needs) {
      const x = 8 + w * (n.from - START) / (END - START);
      const x2 = 8 + w * ((n.to ?? END) - START) / (END - START);
      const sure = n.certainty === "reported";
      svg("path", { class: "t", "stroke-width": 4, ...(sure ? {} : { "stroke-dasharray": "5 3" }), d: `M${x} ${sure ? 9 : 3}H${Math.max(x2, x + 4)}` }, box);
    }
  }

  function drawKey() {
    const item = (text, f) => {
      const li = el("li", "", $("key"));
      f(svg("svg", { viewBox: "0 0 44 18" }, li));
      el("span", "", li).textContent = text;
    };
    const live = (state, lit, key, guess) => (g) => { track(g, "M0 9H32", { state, lit, guess }, {}); lamp(g, key, guess, 34, 9, 6.5); };
    item("Running", live("running", "clear", "running"));
    item("Idle", live("idle", null, "idle"));
    item("Needs you", live("requires_action", "stop", "stop"));
    item("Probably waiting on you", live("requires_action", "caution", "reply", true));
    item("Probably stalled", live("running", "caution", "stalled", true));
    item("Unknown", live("unknown", "caution", "unknown", true));
    item("Machine asleep", (g) => svg("rect", { x: 0, y: 2, width: 44, height: 14, fill: "url(#hatch)" }, g));
    item("Past running, past idle", (g) => { track(g, "M0 9H26", { state: "running" }, {}); track(g, "M26 9H44", { state: "idle" }, {}); });
    item("Handed to a worker", (g) => { track(g, "M8 9H44", { state: "running" }, { worker: true }); svg("path", { class: "dia", d: "M8 1l8 8l-8 8l-8 -8z" }, g); });
    item("Finished subagents, folded", (g) => { track(g, "M0 15H44", { state: "idle" }, {}); svg("path", { class: "t", "stroke-width": 2, d: "M6 15l9 -9H29l9 9" }, g); });
  }

  // ---------------------------------------------------------------- controls
  let last = 0;
  function tick(at) {
    if (!playing) return;
    const every = calm.matches ? 1000 : 33;
    if (at - last >= every) {
      const d = Math.min(at - last, every * 3);
      last = at;
      now = Math.min(END, now + (calm.matches ? MIN : d * RATE));
      if (now === END) playing = false;
      draw();
    }
    requestAnimationFrame(tick);
  }
  $("play").addEventListener("click", () => {
    playing = !playing;
    if (playing && now >= END) now = START;
    last = performance.now();
    draw();
    requestAnimationFrame(tick);
  });
  $("scrub").addEventListener("input", (e) => { playing = false; now = START + Number(e.target.value) * 1000; draw(); });

  const root = document.documentElement;
  const setTheme = (name) => { root.dataset.theme = name; $("theme").textContent = name === "dark" ? "Light" : "Dark"; };
  $("theme").addEventListener("click", () => setTheme(root.dataset.theme === "dark" ? "light" : "dark"));

  const q = new URLSearchParams(location.search);
  const want = q.get("theme");
  setTheme(want === "dark" || want === "light" ? want : window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  const at = /^(\d\d):(\d\d)$/.exec(q.get("t") || "");
  if (at) now = Math.min(END, Math.max(START, Date.parse(`${F.meta.window.start.slice(0, 10)}T${at[0]}:00Z`) || END));
  for (const id of (q.get("open") || "").split(",")) if (byId.has(id)) opened.add(id);

  $("scrub").min = 0;
  $("scrub").max = (END - START) / 1000;
  drawKey();
  new ResizeObserver(() => { draw(); drawMarks(); }).observe(document.body);
  draw();
  drawMarks();
})();
