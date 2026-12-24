/* The part the browser would own: scale time to x and rows to y, draw, and replay. */
(function () {
  'use strict';
  const MIN = 60000;
  const NS = 'http://www.w3.org/2000/svg';
  const $ = (id) => document.getElementById(id);
  const model = ScoreLayout.prepare(window.VIGIL_FIXTURE);
  const params = new URLSearchParams(location.search);
  const calm = matchMedia('(prefers-reduced-motion: reduce)');
  const narrow = () => innerWidth <= 760;

  const view = {
    t: parseTime(params.get('t')),
    span: Number(params.get('span')) || null, // null: pick by width
    opened: new Set((params.get('open') || '').split(',').filter(Boolean)),
    detail: params.get('run'),
  };

  function parseTime(text) {
    const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(text || '');
    if (!m) return model.end;
    const day = new Date(model.start).setUTCHours(+m[1], +m[2], +(m[3] || 0), 0);
    return Math.min(model.end, Math.max(model.start, day));
  }

  // ---------- small helpers ----------
  const clock = (t) => new Date(t).toISOString().slice(11, 16);
  function lasted(d) {
    if (d < MIN) return Math.max(1, Math.round(d / 1000)) + ' s';
    const m = Math.floor(d / MIN);
    return m < 60 ? m + ' min' : Math.floor(m / 60) + ' h' + (m % 60 ? ' ' + (m % 60) + ' min' : '');
  }
  function s(name, attrs, parent, text) {
    const el = document.createElementNS(NS, name);
    for (const k in attrs) el.setAttribute(k, attrs[k]);
    if (text !== undefined) el.textContent = text;
    if (parent) parent.append(el);
    return el;
  }
  function h(name, cls, parent, text) {
    const el = document.createElement(name);
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    if (parent) parent.append(el);
    return el;
  }
  const line = (p, x1, y1, x2, y2, cls) => s('line', { x1, y1, x2, y2, class: cls }, p);

  // ---------- state lamps: one shape per state ----------
  function lamp(p, x, y, st) {
    if (st.name === 'asleep' && isNeed(st)) st = st.was;
    const guess = st.inferred ? ' guess' : '';
    const g = s('g', { transform: `translate(${x} ${y})` }, p);
    const shape = (d, cls) => s('path', { d, class: 'lamp ' + cls + guess }, g);
    if (st.name === 'running') shape('M-4-5.5 6 0-4 5.5Z', 'running');
    else if (st.name === 'idle') s('circle', { r: 4.6, class: 'lamp idle' + guess }, g);
    else if (st.name === 'requires_action') shape('M0-7.5 7.5 0 0 7.5-7.5 0Z', 'owner');
    else if (st.name === 'stalled') shape('M-4-6.5 7 0-4 6.5Z', 'owner');
    else if (st.name === 'unknown') shape('M-8 2-4-3 0 3 4-3 8 2', 'unknown');
    else if (st.name === 'asleep') shape('M-5 6-1-6M1 6 5-6', 'asleep');
    else { shape('M-2-6V6', 'finished'); if (!st.inferred) shape('M2-6V6M3.5-6V6', 'finished'); }
  }
  function lampIcon(parent, st) {
    const svg = s('svg', { viewBox: '-10 -10 20 20', width: 18, height: 18, 'aria-hidden': 'true' }, parent);
    lamp(svg, 0, 0, st);
  }
  function stateText(st, t) {
    const d = (st.atLeast ? 'over ' : '') + lasted(t - st.since);
    if (st.name === 'finished') return 'finished ' + clock(st.since);
    if (st.name === 'requires_action') return (st.on || 'waiting') + ' ' + d;
    if (st.name === 'asleep' && isNeed(st)) return st.was.on + ', last known';
    if (st.name === 'stalled') return 'silent ' + d;
    return st.name + ' ' + d;
  }
  const isNeed = (st) => st.name === 'requires_action' || st.name === 'stalled'
    || (st.name === 'asleep' && st.was && st.was.name === 'requires_action');

  // ---------- marks: kind decides which line, and the shape ----------
  function mark(p, kind, x, w, y, g) {
    const r = (yy, hh, ww, cls) => s('rect', { x, y: yy, width: Math.max(w, ww), height: hh, class: cls }, p);
    if (kind === 'read') r(y - g * 0.62, g * 0.62, 2.4, 'ink'); // stands on the top line
    else if (kind === 'search') r(y - g * 0.62, g * 0.62, 5, 'hollow');
    else if (kind === 'edit') r(y + g * 0.52, g * 0.96, g * 0.6, 'ink'); // block on the middle line
    else if (kind === 'execute') r(y + 2 * g, g * 0.82, 2.4, 'ink'); // hangs from the bottom line
    else if (kind === 'agent') s('path', { d: `M${x} ${y + 3 * g + 1}l${g * 0.5} ${-g}h${-g}Z`, class: 'hollow' }, p);
    else s('circle', { cx: x, cy: y + g * 1.5, r: Math.min(2.2, g * 0.3), class: 'ink' }, p);
  }

  function wait(p, x1, x2, y, g, open, guess) {
    const mid = y + g;
    const cls = 'wait' + (open ? ' open' : '') + (guess ? ' guess' : '');
    const serif = open ? 3 : 2;
    if (x2 - x1 < 5) x2 = x1 + 5;
    s('rect', { x: x1, y: mid - g * 0.48, width: x2 - x1, height: g * 0.96, class: cls }, p);
    for (const x of [x1, x2 - serif]) s('rect', { x, y, width: serif, height: 2 * g, class: 'wait' + (open ? ' open' : ''), 'stroke-width': 0 }, p);
  }

  function segment(p, seg, x1, x2, y, g) {
    const guess = seg.inferred ? ' guess' : '';
    if (seg.state === 'running' || seg.state === 'stalled') {
      if (seg.state === 'running') s('rect', { x: x1, y, width: Math.max(1, x2 - x1), height: 2 * g, class: 'sound' }, p);
      for (let i = 0; i < 3; i++) line(p, x1, y + i * g, x2, y + i * g, 'stave ' + seg.state + guess);
    } else if (seg.state === 'requires_action') {
      wait(p, x1, x2, y, g, seg.open, seg.inferred);
    } else if (seg.state === 'unknown') {
      let d = `M${x1} ${y + g}`;
      for (let x = x1 + 4, up = true; x < x2; x += 7, up = !up) d += `L${x} ${y + g + (up ? -g : g) * 0.6}`;
      s('path', { d: d + `L${x2} ${y + g}`, class: 'unknown' }, p);
    } else line(p, x1, y + g, x2, y + g, 'idle' + guess);
  }

  // ---------- the score ----------
  const TOKEN_TOP = 14000; // tokens a minute at full height; square-root scale
  const SIZES = {
    main: { g: 9, dyn: 15, pad: 12 }, worker: { g: 8, dyn: 12, pad: 11 },
    child: { g: 5, dyn: 8, pad: 7 }, still: { g: 5, dyn: 0, pad: 7 },
  };
  const keep = new Map(); // row buttons survive redraws, so focus does too
  const host = $('score');
  let hostSvg = null;

  function rowButton(key, onclick) {
    let el = keep.get(key);
    if (!el) {
      el = h('button', 'row');
      el.type = 'button';
      el.nameEl = h('span', 'name', el);
      el.subEl = h('span', 'sub', el);
      el.addEventListener('click', onclick);
      keep.set(key, el);
    }
    return el;
  }

  function drawScore(lay) {
    const phone = narrow();
    const W = host.clientWidth;
    const left = phone ? 24 : 268; // the replay strip starts on the same line
    const right = W - (phone ? 16 : 196);
    const X = (t) => left + ((t - lay.from) / (lay.t - lay.from || 1)) * (right - left);
    const nameX = phone ? 24 : 40;
    const labelH = phone ? 20 : 0;

    // Give a quiet fleet taller staves: spread what there is over the free height.
    let units = 0;
    let fixed = 34;
    for (const sys of lay.systems) {
      fixed += 44;
      for (const r of sys.rows) {
        if (r.type === 'group') { fixed += 24 + labelH; continue; }
        const z = SIZES[r.size];
        units += 2.9 * z.g + z.dyn + 2 * z.pad;
        fixed += labelH;
      }
    }
    const free = innerHeight - document.querySelector('header').offsetHeight - document.querySelector('footer').offsetHeight;
    const k = Math.floor(Math.min(phone ? 1.25 : 1.9, Math.max(0.8, (free - fixed) / (units || 1))) * 20) / 20;

    const svg = s('svg', { width: W, 'aria-hidden': 'true' });
    const under = s('g', {}, svg);
    const mid = s('g', {}, svg);
    const top = s('g', {}, svg);
    const used = new Set();
    const extras = [];
    const pos = new Map();
    const place = (el, x, y, w) => {
      el.style.left = x + 'px';
      el.style.top = y + 'px';
      el.style.maxWidth = w ? w + 'px' : '';
      return el;
    };

    const step = [1, 5, 10, 15, 30].find((n) => ((right - left) * n * MIN) / (lay.t - lay.from || 1) > (phone ? 54 : 62)) || 30;
    const bars = [];
    for (let b = Math.ceil(lay.from / (step * MIN)) * step * MIN; b <= lay.t; b += step * MIN) bars.push(b);

    let y = 4;
    for (const b of bars) {
      if (X(b) > left + 14 && X(b) < right - 26 || b === lay.t) {
        extras.push(place(h('div', 'tick', null, clock(b)), Math.min(X(b), W - 20), y));
      }
    }
    y += 22;

    for (const sys of lay.systems) {
      const head = place(h('h2', 'system', null, sys.label), phone ? 14 : 28, y);
      head.style.margin = 0;
      const notes = [];
      if (sys.asleep) notes.push('asleep ' + lasted(lay.t - sys.asleep.from));
      if (sys.earlier.length) {
        const list = sys.earlier.map((e) => e.label + ' ' + clock(e.end)).join(', ');
        notes.push('finished earlier: ' + list);
      }
      if (!sys.rows.length && !sys.earlier.length) notes.push('no runs yet');
      if (notes.length) h('span', '', head, notes.join('; '));
      if (phone) head.style.whiteSpace = 'normal';
      extras.push(head);
      y += 28;
      if (!sys.rows.length) { y += 12; continue; }
      const y0 = y;
      const inSleep = (t) => sys.gaps.some((g) => t > g.from && t < g.to);

      for (const row of sys.rows) {
        const indent = nameX + (row.depth ? 14 * row.depth : 0);
        const btn = rowButton(row.id, () => {
          if (row.type === 'group') view.opened.has(row.root) ? view.opened.delete(row.root) : view.opened.add(row.root);
          else view.detail = view.detail === row.id ? null : row.id;
          draw();
        });
        used.add(row.id);
        if (btn.parentNode !== host) host.append(btn);

        if (row.type === 'group') {
          const rh = 24;
          btn.className = 'row child';
          btn.nameEl.textContent = row.count + ' finished';
          btn.subEl.textContent = row.open ? 'hide' : 'show';
          btn.setAttribute('aria-expanded', row.open);
          btn.setAttribute('aria-label', `${row.count} finished under ${row.label}`);
          place(btn, indent, y + (phone ? 0 : 3), left - indent - 12 + (phone ? 200 : 0));
          const gy = y + labelH + 4;
          for (const c of row.spans) {
            const ly = gy + c.lane * 3.5;
            line(mid, X(c.from), ly, Math.max(X(c.from) + 3, X(c.to)), ly, 'fold');
          }
          y += rh + labelH;
          continue;
        }

        const z = SIZES[row.size];
        const g = z.g * k;
        const dyn = z.dyn * k;
        const pad = z.pad * k;
        const waited = row.segs.some((q) => q.state === 'requires_action' && !q.open);
        const sy = y + labelH + pad + (phone && waited ? 13 : 0); // room for the wait's own label
        pos.set(row.id, { top: sy, mid: sy + g, bottom: sy + 2 * g });

        const run = model.runs.get(row.id);
        const tag = row.kind === 'main' ? run.model.replace(/^claude-/, '')
          : row.kind === 'worker' ? row.harness : row.id.replace(/^.*-(a\d+)$/, '$1');
        btn.className = 'row ' + row.size;
        btn.nameEl.textContent = row.label;
        btn.subEl.textContent = tag;
        const words = stateText(row.state, lay.t);
        btn.setAttribute('aria-expanded', view.detail === row.id);
        btn.setAttribute('aria-label', `${row.label} ${tag}, ${words}${row.state.inferred ? ', inferred' : ''}`);
        const ly = phone ? y + 1 : sy + g - 9;
        place(btn, indent, ly, phone ? right - indent - 150 : left - indent - 14);
        const st = h('div', 'state s-' + row.state.name + (isNeed(row.state) ? ' need' : ''));
        if (phone) lampIcon(st, row.state);
        st.append(words);
        st.setAttribute('aria-hidden', 'true');
        if (phone) { st.style.right = W - right + 'px'; st.style.top = ly + 'px'; } else place(st, right + 34, ly);
        extras.push(st);

        // Dynamics: output tokens per minute.
        const dy = sy + 2.9 * g;
        for (const { from, to, n } of row.minutes) {
          const a = X(from);
          const b = X(to);
          const hh = Math.min(1, Math.sqrt(n / TOKEN_TOP)) * dyn;
          if (b > a) s('rect', { x: a, y: dy + 1, width: b - a, height: hh, class: 'dyn' }, under);
        }
        for (const seg of row.segs) segment(mid, seg, X(seg.from), X(seg.to), sy, g);
        for (const m of row.marks) mark(mid, m.kind, X(m.from), X(m.to) - X(m.from), sy, g);
        for (const c of row.compactions) {
          s('path', { d: `M${X(c) - 5} ${sy - 10}h10l-5 7Z`, class: 'hollow' }, mid);
          if (!phone && X(MIN) - X(0) > 15) s('text', { x: X(c) + 9, y: sy - 3, class: 'note' }, top, 'compacted');
        }
        const named = new Set();
        for (const seg of row.segs) {
          if (seg.state !== 'requires_action' && seg.state !== 'unknown') continue;
          if (named.has(seg.whole) || (phone && seg.open)) continue;
          named.add(seg.whole);
          const text = (seg.on || seg.state) + ' ' + lasted(Math.min(seg.whole.to, lay.t) - seg.whole.from);
          const x = X(seg.from);
          const flip = x > right - 90;
          s('text', { x: flip ? Math.max(x, X(seg.to)) : x, y: sy - 5, class: 'note' + (seg.open ? ' open' : ''), 'text-anchor': flip ? 'end' : 'start' }, top, text);
        }
        if (row.enters !== null) line(mid, X(row.enters), sy, X(row.enters), sy + 2 * g, 'enter');
        if (row.leaves !== null) {
          const x = X(row.leaves);
          line(mid, x - 1, sy, x - 1, sy + 2 * g, 'enter' + (row.endInferred ? ' guess' : ''));
          if (!row.endInferred) line(mid, x + 3, sy, x + 3, sy + 2 * g, 'end-thick');
        }
        if (!phone) lamp(top, right + 18, sy + g, row.state);
        y = sy + 2.9 * g + dyn + pad;

        if (view.detail === row.id) {
          const tools = Object.entries(run.tools).map(([a, n]) => a + ' ' + n).join(', ');
          const d = h('div', 'detail', null, `Whole recording: ${tools}; ${run.tokens.output.toLocaleString('en')} tokens out; `
            + `${run.model}; ${run.clipped ? 'before ' : ''}${clock(run.start)} to ${run.end === null ? 'now' : clock(run.end)}`);
          extras.push(place(d, phone ? nameX : left, y - 4, right - (phone ? nameX : left)));
          y += phone ? 58 : 24;
        }
      }

      // Bar lines run through a whole system and stop where its machine slept.
      for (const b of bars) if (!inSleep(b)) line(under, X(b), y0, X(b), y, 'bar');
      line(top, phone ? 14 : 29, y0, phone ? 14 : 29, y, 'system-rule');
      for (const gap of sys.gaps) {
        for (const [edge, x] of [['in', X(gap.from)], ['out', X(gap.to)]]) {
          if (edge === 'in' && gap.from !== gap.whole.from) continue;
          if (edge === 'out' && gap.ongoing) continue;
          for (const r of sys.rows) {
            if (r.type === 'group') continue;
            const p = pos.get(r.id);
            for (const o of [0, 6]) line(top, x + o - 5, p.bottom + 4, x + o + 1, p.top - 4, 'sleep');
          }
        }
        const first = pos.get(sys.rows[0].id);
        const w = X(gap.to) - X(gap.from);
        if (w > 80) {
          s('text', { x: (X(gap.from) + X(gap.to)) / 2, y: first.mid + 4, class: 'note', 'text-anchor': 'middle' }, top,
            'asleep ' + lasted(gap.ongoing ? lay.t - gap.whole.from : gap.whole.to - gap.whole.from));
        }
      }
      y += 16;
    }

    for (const l of lay.links) {
      const a = pos.get(l.from);
      const b = pos.get(l.to);
      if (!a || !b) continue;
      const x = X(l.t);
      if (l.type === 'spawn') s('path', { d: `M${x} ${a.mid}V${b.mid}`, class: 'spawn' }, under);
      else if (l.type === 'offer') s('path', { d: `M${x - 7} ${a.bottom + 1}V${b.mid}H${x + 1}M${x - 5} ${b.mid - 4.5}L${x + 2} ${b.mid}L${x - 5} ${b.mid + 4.5}`, class: 'hand' }, top);
      else {
        line(top, X(Math.max(l.since, lay.from)) + 8, a.mid, x, a.mid, 'hand pending');
        s('path', { d: `M${x} ${a.mid}V${b.bottom + 3}M${x - 4.5} ${b.bottom + 9}L${x} ${b.bottom + 2}L${x + 4.5} ${b.bottom + 9}`, class: 'hand' }, top);
      }
    }

    svg.setAttribute('height', y);
    host.style.height = y + 'px';
    host.querySelectorAll(':scope > :not(button)').forEach((el) => el.remove());
    if (hostSvg) hostSvg.remove();
    hostSvg = svg;
    host.prepend(svg);
    host.append(...extras);
    for (const [id, el] of keep) if (!used.has(id)) { el.remove(); keep.delete(id); }
    // Keep tab order equal to reading order without moving a focused button.
    const order = [...used].map((id) => keep.get(id));
    if (order.some((el, i) => i && !(order[i - 1].compareDocumentPosition(el) & 4))) {
      const focused = document.activeElement;
      host.append(...order);
      if (order.includes(focused)) focused.focus({ preventScroll: true });
    }
  }

  // ---------- header ----------
  let needsSig = '';
  function drawHeader(lay) {
    $('clock').textContent = clock(lay.t);
    const names = ['running', 'idle', 'requires_action', 'stalled', 'unknown', 'asleep'];
    $('counts').textContent = names.filter((n) => lay.counts[n])
      .map((n) => lay.counts[n] + ' ' + (n === 'requires_action' ? 'waiting' : n)).join(', ') || 'Nothing running';
    const list = $('needs');
    const items = lay.needs.map((n) => ({
      n, what: `${n.label} ${n.reason} ${lasted(lay.t - n.since)}`,
      which: `${n.machine}, ${n.inferred ? 'inferred' : 'reported'}` + (n.lastKnown ? `, last known ${clock(n.lastKnown)}` : ''),
    }));
    const sig = JSON.stringify(items.map((i) => [i.n.id, i.what, i.which]));
    if (sig === needsSig) return;
    needsSig = sig;
    const focused = document.activeElement && document.activeElement.dataset.need;
    list.replaceChildren();
    if (!items.length) h('li', 'none', list, 'Nothing');
    for (const { n, what, which } of items) {
      const b = h('button', '', h('li', '', list));
      b.type = 'button';
      b.dataset.need = n.id;
      b.setAttribute('aria-label', what + ', ' + which);
      lampIcon(b, { name: n.reason === 'stalled' ? 'stalled' : 'requires_action', inferred: n.inferred });
      h('span', 'what', b, what);
      h('span', 'which', b, which);
      b.addEventListener('click', () => {
        const row = keep.get(n.run);
        if (row) { row.scrollIntoView({ block: 'center' }); row.focus(); }
      });
      if (focused === n.id) b.focus();
    }
  }

  // ---------- replay strip: every run in the recording ----------
  const strip = ScoreLayout.overview(model);
  let stripParts = null;
  function buildStrip() {
    const box = $('scrub');
    const old = box.querySelector('svg');
    if (old) old.remove();
    const W = box.clientWidth;
    const pitch = narrow() ? 3.5 : 4.5;
    const X = (t) => ((t - model.start) / (model.end - model.start)) * W;
    const svg = s('svg', { 'aria-hidden': 'true' });
    let y = 6;
    const waits = [];
    for (const m of strip) {
      const y0 = y;
      for (const r of m.lanes) {
        const ly = y0 + r.lane * pitch;
        for (const g of r.segs) {
          const el = line(svg, X(g.from), ly, Math.max(X(g.to), X(g.from) + 1.5), ly, 'o-' + g.state + (g.inferred ? ' guess' : ''));
          if (g.state === 'requires_action') waits.push([el, g]);
        }
      }
      y = y0 + m.height * pitch;
      for (const g of m.gaps) {
        s('text', { x: (X(g.from) + X(g.to)) / 2, y: y0 + 4, class: 'o-text', 'text-anchor': 'middle' }, svg,
          narrow() ? 'asleep' : `${m.label} asleep ${lasted(g.to - g.from)}`);
      }
      y += 8;
    }
    const H = y + 14;
    for (let t = model.start; t <= model.end; t += 30 * MIN) {
      if (narrow() && (t - model.start) % (60 * MIN)) continue;
      const anchor = t === model.start ? 'start' : t === model.end ? 'end' : 'middle';
      s('text', { x: X(t), y: H - 3, class: 'o-text', 'text-anchor': anchor }, svg, clock(t));
    }
    const future = s('rect', { y: 0, height: H - 15, class: 'future' }, svg);
    const seen = s('rect', { y: 0, height: H - 15, class: 'view' }, svg);
    const cursor = line(svg, 0, 0, 0, H - 15, 'cursor');
    svg.setAttribute('height', H);
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    box.prepend(svg);
    stripParts = { X, W, future, seen, cursor, waits };
  }
  function drawStrip(lay) {
    const { X, W, future, seen, cursor, waits } = stripParts;
    const x = Math.min(W - 1, Math.max(1, X(lay.t)));
    future.setAttribute('x', x);
    future.setAttribute('width', W - x);
    seen.setAttribute('x', X(lay.from));
    seen.setAttribute('width', x - X(lay.from));
    cursor.setAttribute('x1', x);
    cursor.setAttribute('x2', x);
    for (const [el, g] of waits) el.classList.toggle('open', g.from <= lay.t && (lay.t < g.to || (g.to === model.end && lay.t === model.end)));
  }

  function buildKey() {
    const box = $('key');
    const item = (text, w, paint) => {
      const el = h('span', '', box);
      paint(s('svg', { width: w, height: 20, viewBox: `0 0 ${w} 20`, 'aria-hidden': 'true' }, el));
      el.append(text);
    };
    for (const [kind, text] of [['read', 'read'], ['search', 'search'], ['edit', 'edit'], ['execute', 'run'], ['agent', 'agent'], ['other', 'other']]) {
      item(text, 18, (p) => {
        for (let i = 0; i < 3; i++) line(p, 0, 5 + i * 5, 18, 5 + i * 5, 'stave');
        mark(p, kind, 8, 0, 5, 5);
      });
    }
    for (const [name, text] of [['running', 'running'], ['idle', 'idle'], ['unknown', 'unknown'], ['asleep', 'asleep'], ['finished', 'finished']]) {
      item(text, 18, (p) => lamp(p, 9, 10, { name }));
    }
    item('waiting', 28, (p) => wait(p, 1, 27, 4, 6, false, false));
    item('inferred', 28, (p) => wait(p, 1, 27, 4, 6, false, true));
    item('needs you', 18, (p) => lamp(p, 9, 10, { name: 'requires_action' }));
    item('tokens out', 18, (p) => { s('rect', { x: 0, y: 4, width: 6, height: 5, class: 'dyn' }, p); s('rect', { x: 6, y: 4, width: 6, height: 12, class: 'dyn' }, p); s('rect', { x: 12, y: 4, width: 6, height: 8, class: 'dyn' }, p); });
    h('span', '', box, `${model.thinning.kept} of ${model.thinning.total} tool calls drawn`);
  }

  // ---------- control ----------
  const range = $('range');
  range.min = model.start / 1000;
  range.max = model.end / 1000;

  function draw() {
    const span = view.span || (narrow() ? 15 : 45);
    const lay = ScoreLayout.at(model, view.t, span, view.opened);
    drawHeader(lay);
    drawScore(lay);
    drawStrip(lay);
    range.value = Math.round(view.t / 1000);
    range.setAttribute('aria-valuetext', clock(view.t));
    document.querySelectorAll('[data-span]').forEach((b) => b.setAttribute('aria-pressed', Number(b.dataset.span) === span));
  }

  const SPEED = 120; // three hours in ninety seconds
  let playing = null;
  function stop() {
    cancelAnimationFrame(playing);
    playing = null;
    $('play').textContent = 'Play';
  }
  function play() {
    if (view.t >= model.end) view.t = model.start;
    $('play').textContent = 'Pause';
    let last = performance.now();
    const tick = (now) => {
      const gap = calm.matches ? 500 : 50; // reduced motion: one step a minute, no slide
      if (now - last >= gap) {
        view.t = Math.min(model.end, view.t + (calm.matches ? MIN : (now - last) * SPEED));
        last = now;
        draw();
        if (view.t >= model.end) { stop(); return; }
      }
      playing = requestAnimationFrame(tick);
    };
    playing = requestAnimationFrame(tick);
  }
  $('play').addEventListener('click', () => (playing ? stop() : play()));
  range.addEventListener('input', () => { stop(); view.t = Number(range.value) * 1000; draw(); });
  document.querySelectorAll('[data-span]').forEach((b) => b.addEventListener('click', () => { view.span = Number(b.dataset.span); draw(); }));

  const root = document.documentElement;
  function theme(name) {
    root.dataset.theme = name;
    $('theme').textContent = name === 'dark' ? 'Light' : 'Dark';
  }
  const asked = params.get('theme');
  theme(asked === 'dark' || asked === 'light' ? asked : matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  $('theme').addEventListener('click', () => theme(root.dataset.theme === 'dark' ? 'light' : 'dark'));

  buildKey();
  $('keybox').open = !narrow();
  let width = 0;
  function resize() {
    if (innerWidth !== width) { width = innerWidth; if (!narrow()) $('keybox').open = true; buildStrip(); }
    draw();
  }
  addEventListener('resize', resize);
  resize();
  document.fonts.ready.then(draw);
})();
