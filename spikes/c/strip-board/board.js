/* Draws what layout.js returns. Every string goes in through textContent. */
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const query = new URLSearchParams(location.search);
  if (["dark", "light"].includes(query.get("theme"))) document.documentElement.dataset.theme = query.get("theme");
  const data = VigilLayout.prepare(window.VIGIL_FIXTURE);
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const BAYS = [["needs", "Needs you"], ["working", "Working"], ["resting", "Resting"], ["done", "Done"]];
  const LOOK = { needs: "requires_action", working: "running", resting: "idle", done: "done" };
  const GLYPH = {
    running: "M4 2.5 14 8 4 13.5Z",
    idle: "M3.5 3h3v10h-3zM9.5 3h3v10h-3z",
    requires_action: "M8 .5 15.5 8 8 15.5.5 8Z",
    unknown: "M5 5.8C5 2.6 11 2.6 11 5.9 11 8.200 8 8 8 10.300M8 12.300v1.500",
    done: "M2.500 8.500 6.300 12.300 13.500 4",
  };
  const opened = new Set((query.get("open") || "").split(",").filter(Boolean)); // finished groups
  const detailed = new Set();
  const nodes = new Map();
  let now = data.end, seat = new Map(), timer = null, spoken = null;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function glyph(look) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 16 16");
    s.setAttribute("class", "glyph g-" + look);
    s.setAttribute("aria-hidden", "true");
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", GLYPH[look]);
    s.append(p);
    return s;
  }
  function bar(b, cls) {
    const e = el("i", cls);
    e.style.left = b.x.toFixed(2) + "%";
    e.style.width = b.w.toFixed(2) + "%";
    return e;
  }
  function field(cls, ...kids) { const f = el("div", "f " + cls); f.append(...kids); return f; }

  function drawStrip(root, v) {
    const holder = field("holder", glyph(v.look), el("b", "", v.time), el("span", "word", v.word));
    const name = root.querySelector(".name") || field("name", el("button"), el("span", "tail"));
    const button = name.firstChild;
    button.type = "button";
    button.dataset.detail = v.key;
    button.textContent = v.name;
    button.setAttribute("aria-expanded", String(detailed.has(v.key)));
    name.lastChild.textContent = v.tail;
    const who = field("who", ...(v.lead || v.other ? [el("span", "harness", v.harness), el("span", "", v.machine)] : []), el("span", "kind", v.kind));
    const trace = field("trace", ...v.bars.map((b) => bar(b, "t-" + b.look + (b.guess ? " guess" : "") + (b.now ? " cur" : ""))));
    const tools = field("tools", ...v.tools.map(([k, n]) => { const s = el("span", "", k + " "); s.append(el("b", "", String(n))); return s; }));
    if (v.more) tools.append(el("span", "", "+" + v.more));
    const tokens = field("tokens", el("b", "", v.tokens), el("span", "unit", " tokens"));
    const kids = field("kids", ...(v.kids ? [["live", " open"], ["done", " finished"]].filter(([k]) => v.kids[k]).map(([k, w]) => el("span", "", v.kids[k] + w)) : []));
    const parts = [holder, name, who, trace, tools, tokens, kids];
    if (v.reason) {
      const r = field("reason", el("strong", "", v.reason.text), el("span", "certainty", v.reason.certainty));
      parts.splice(1, 0, r);
    }
    if (v.from) { const a = el("button", "jump", v.from.text); a.type = "button"; a.dataset.jump = v.from.key; kids.append(a); }
    if (v.asleep) parts.push(field("sleepnote", el("span", "", v.asleep)));
    if (v.note) parts.push(field("note", el("span", "", v.note)));
    if (v.handoff) {
      const list = el("ol", "f handoff");
      list.setAttribute("aria-label", "Hand-off");
      for (const h of v.handoff) {
        const li = el("li", (h.at ? "hit" : "") + (h.now ? " cur" : "") + (h.need ? " need" : ""), h.text + " ");
        li.append(el("b", "", h.at || "–"));
        list.append(li);
      }
      parts.push(list);
    }
    if (detailed.has(v.key)) {
      const dl = el("dl", "f detail");
      for (const [k, x] of v.detail) dl.append(el("dt", "", k), el("dd", "", x));
      parts.push(dl);
    }
    root.dataset.kind = v.kind;
    root.className = ["strip", "s-" + v.look, v.full ? "full" : "slim", v.lead ? "lead" : "", v.guess ? "guess" : "", v.other ? "other" : "", v.asleep ? "asleep" : "", v.reason ? "asks" : ""].join(" ");
    // The name button stays in the document so that focus and clicks survive a redraw.
    for (const c of [...root.children]) if (c !== name) c.remove();
    if (!name.parentNode) root.append(name);
    const i = parts.indexOf(name);
    name.before(...parts.slice(0, i));
    name.after(...parts.slice(i + 1));
  }
  function drawSlot(root, v) {
    root.className = "slot";
    if (!root.firstChild) { const b = el("button", "jump"); b.type = "button"; root.append(b); }
    root.firstChild.dataset.jump = v.to;
    root.firstChild.textContent = v.name + " is up in Needs you";
  }
  function drawGone(root, v) {
    root.className = "gone";
    if (!root.firstChild) { const b = el("button", "more"); b.type = "button"; root.append(b, el("div", "marks"), el("span", "tokens")); }
    const [b, m, k] = root.children;
    b.dataset.gone = v.owner;
    b.setAttribute("aria-expanded", String(v.open));
    b.textContent = v.n + " finished";
    m.style.setProperty("--lanes", v.lanes);
    m.replaceChildren(...v.bars.map((x) => { const e = bar(x, x.worker ? "worker" : ""); e.style.setProperty("--y", x.y); return e; }));
    k.replaceChildren(el("b", "", v.tokens), el("span", "unit", " tokens"));
  }
  const DRAW = { strip: drawStrip, slot: drawSlot, gone: drawGone };

  const lists = {}, heads = {}, tabs = {};
  for (const [id, title] of BAYS) {
    const s = el("section", "bay b-" + id), h = el("h2"), n = el("span", "n");
    s.id = "bay-" + id;
    h.append(el("span", "", title + " "), n);
    lists[id] = el("ul", "rack");
    heads[id] = n;
    s.append(h, lists[id]);
    $("board").append(s);
    const a = el("a"), c = el("b");
    a.href = "#bay-" + id;
    a.className = "b-" + id;
    a.append(glyph(LOOK[id]), c, el("span", "", title));
    tabs[id] = c;
    $("tally").append(a);
  }

  function render(t, animate) {
    now = Math.max(data.start, Math.min(data.end, t));
    const view = VigilLayout.at(data, now, opened);
    const before = new Map();
    if (animate && !calm.matches) for (const [k, n] of nodes) if (n.type === "strip" && n.el.isConnected) before.set(k, n.el.getBoundingClientRect());
    const used = new Set(), seats = new Map();
    for (const [id] of BAYS) {
      const rows = view.bays[id], list = lists[id];
      rows.forEach((v, i) => {
        used.add(v.key);
        let n = nodes.get(v.key);
        if (!n) { n = { el: el("li"), sig: "", type: v.type }; n.el.id = "row-" + v.key; nodes.set(v.key, n); }
        const sig = JSON.stringify(v) + detailed.has(v.key);
        if (sig !== n.sig) { DRAW[v.type](n.el, v); n.el.style.setProperty("--depth", v.depth); n.sig = sig; }
        if (list.children[i] !== n.el) list.insertBefore(n.el, list.children[i] || null);
        if (v.type === "strip") seats.set(v.key, id);
      });
    }
    for (const [k, n] of nodes) if (!used.has(k)) { n.el.remove(); nodes.delete(k); }
    for (const [id, title] of BAYS) {
      const c = view.tally[id];
      heads[id].textContent = c || "none";
      tabs[id].textContent = c;
      $("bay-" + id).classList.toggle("empty", !view.bays[id].length);
      tabs[id].parentNode.classList.toggle("zero", !c);
      tabs[id].parentNode.setAttribute("aria-label", title + " " + c);
    }
    // The one motion: a strip that changed bay slides from its old place.
    for (const [k, r] of before) {
      if (!seats.has(k) || seat.get(k) === seats.get(k)) continue;
      const e = nodes.get(k).el, q = e.getBoundingClientRect();
      e.classList.add("moving");
      e.animate([{ transform: `translate(${r.left - q.left}px, ${r.top - q.top}px)` }, { transform: "none" }], { duration: 650, easing: "cubic-bezier(.3,.7,.2,1)" }).finished.then(() => e.classList.remove("moving"), () => {});
    }
    seat = seats;

    $("clock").textContent = view.clock;
    $("mode").textContent = now === data.end ? "now, UTC" : "replay, UTC";
    $("machines").replaceChildren(...view.machines.map((m) => {
      const li = el("li", m.asleep ? "asleep" : "");
      li.append(el("b", "", m.name), el("span", "", m.text));
      if (m.past) li.append(el("span", "past", m.past));
      return li;
    }));
    $("scrub").value = String(Math.round((now - data.start) / 1000));
    $("scrub").setAttribute("aria-valuetext", view.clock);
    document.title = (view.tally.needs ? view.tally.needs + (view.tally.needs === 1 ? " needs you, " : " need you, ") : "") + "vigil fleet";
    const say = view.bays.needs.filter((v) => v.reason).map((v) => v.name + ": " + v.reason.text).join(". ");
    if (say !== spoken) { if (spoken !== null) $("announce").textContent = say || "Nothing needs you"; spoken = say; }
  }

  // Playback runs at two minutes a second and stops for a beat at every move, so none is missed.
  function stop() { cancelAnimationFrame(timer); timer = null; $("play").textContent = "Play"; }
  function play() {
    if (now >= data.end) render(data.start, false);
    $("play").textContent = "Pause";
    let last = performance.now(), hold = 0;
    const tick = (at) => {
      const dt = Math.min(100, at - last);
      last = at;
      if (at >= hold) {
        const to = now + dt * 120, m = data.moves.find((x) => x > now && x <= to);
        render(m ?? to, true);
        if (m) hold = at + 1000;
      }
      if (now >= data.end) return stop();
      timer = requestAnimationFrame(tick);
    };
    timer = requestAnimationFrame(tick);
  }
  $("play").addEventListener("click", () => (timer === null ? play() : stop()));
  $("next").addEventListener("click", () => { stop(); render(data.moves.find((x) => x > now) ?? data.end, true); });
  $("prev").addEventListener("click", () => { stop(); render(data.moves.filter((x) => x < now).pop() ?? data.start, true); });
  $("now").addEventListener("click", () => { stop(); render(data.end, true); });
  $("scrub").addEventListener("input", (e) => { stop(); render(data.start + 1000 * Number(e.target.value), false); });

  document.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const flip = (set, k) => (set.has(k) ? set.delete(k) : set.add(k));
    if (b.dataset.detail) { flip(detailed, b.dataset.detail); render(now, false); }
    if (b.dataset.gone) { flip(opened, b.dataset.gone); render(now, false); }
    if (b.dataset.jump) {
      const to = document.getElementById("row-" + b.dataset.jump);
      if (to) { to.scrollIntoView({ block: "center", behavior: calm.matches ? "auto" : "smooth" }); to.querySelector("button[data-detail]").focus({ preventScroll: true }); }
    }
  });

  for (const n of data.needs) {
    const w = data.end - data.start;
    $("marks").append(bar({ x: (100 * (n.since - data.start)) / w, w: (100 * ((n.until ?? data.end) - n.since)) / w }, n.certainty === "inferred" ? "guess" : ""));
  }
  const m = /^(\d\d):(\d\d)(?::(\d\d))?$/.exec(query.get("t") || "");
  const day = data.start - (data.start % 86400000);
  render(m ? day + ((Number(m[1]) * 60 + Number(m[2])) * 60 + Number(m[3] || 0)) * 1000 : data.end, false);
})();
