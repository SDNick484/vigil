// The little of a browser that the live page's script uses, with a clock that only moves when it is
// told to. No text is measured: every letter is half as wide as it is tall.

class Style {}

class Element {
  constructor(tag) {
    Object.assign(this, { tag, attributes: {}, children: [], parent: null, style: new Style(), hidden: false, listeners: {}, words: "" });
    this.clientWidth = 1390;
    this.clientHeight = 600;
  }
  get textContent() { return this.words + this.children.map((child) => (typeof child === "string" ? child : child.textContent)).join(""); }
  set textContent(text) { this.children = []; this.words = String(text); }
  set innerHTML(_) { throw new Error("markup"); }
  get className() { return this.attributes.class ?? ""; }
  set className(name) { this.attributes.class = name; }
  get classList() {
    const names = new Set(this.className.split(" ").filter(Boolean));
    return {
      contains: (name) => names.has(name),
      toggle: (name, on) => { if (on) names.add(name); else names.delete(name); this.className = [...names].join(" "); },
    };
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  get elements() { return this.children.filter((child) => child instanceof Element); }
  get firstElementChild() { return this.elements[0] ?? null; }
  get nextElementSibling() { return this.parent.elements[this.parent.elements.indexOf(this) + 1] ?? null; }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter((child) => child !== this);
    this.parent = null;
    if (document.activeElement === this) document.activeElement = document.body;
  }
  insertBefore(child, next) {
    child.remove();
    this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, child);
    child.parent = this;
  }
  append(...children) {
    for (const child of children) {
      if (child instanceof Element) this.insertBefore(child, null); else this.children.push(String(child));
    }
  }
  replaceChildren(...children) { this.words = ""; this.children = []; this.append(...children); }
  addEventListener(name, listener) { this.listeners[name] = listener; }
  click() { this.listeners.click(); }
  focus() { document.activeElement = this; }
  get size() { return Number(/\bt(\d+)\b/.exec(this.className)?.[1] ?? 12); }
  getComputedTextLength() { return ([...this.textContent].length * this.size) / 2; }
  get offsetWidth() { return this.textContent.length * 6 + 18; }
  all(tag) { return this.elements.flatMap((child) => [...(tag === undefined || child.tag === tag ? [child] : []), ...child.all(tag)]); }
}

const IDS = ["summary", "notice", "needs", "needs-list", "panel", "art", "folds", "empty", "rows", "key"];

// Puts a browser in place. `answers` maps a path to what is there, as JSON or as a status.
export function browser({ width = 1440, answers = {} } = {}) {
  let now = 0;
  let last = 0;
  const timers = new Map();
  const later = (every) => (call, delay = 0) => {
    timers.set(last += 1, { call, due: now + delay, every: every ? delay : null });
    return last;
  };
  const forget = (id) => timers.delete(id);
  const settle = async () => { for (let i = 0; i < 5; i += 1) await new Promise((done) => { setImmediate(done); }); };
  const page = {
    answers, asked: [], streams: [], byId: Object.fromEntries(IDS.map((id) => [id, new Element(id)])),
    async pass(ms) {
      const until = now + ms;
      await settle();
      for (;;) {
        const [id, timer] = [...timers].sort((a, b) => a[1].due - b[1].due)[0] ?? [];
        if (!timer || timer.due > until) break;
        now = Math.max(now, timer.due);
        if (timer.every === null) timers.delete(id); else timer.due += timer.every;
        timer.call();
        await settle();
      }
      now = until;
    },
    asks: (path) => page.asked.filter((url) => url.startsWith(path)).length,
  };

  class EventSource {
    static CLOSED = 2;
    constructor(url) { Object.assign(this, { url, readyState: 0 }); page.streams.push(this); }
    close() { this.readyState = 2; }
    open() { this.readyState = 1; this.onopen(); }
    tell(cursor) { this.onmessage({ lastEventId: String(cursor) }); }
  }

  const put = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  const body = new Element("body");
  put("window", { innerWidth: width });
  put("document", {
    body, activeElement: body, hidden: false, addEventListener() {}, getElementById: (id) => page.byId[id],
    createElement: (tag) => new Element(tag), createElementNS: (_, tag) => new Element(tag),
    fonts: { load: async () => [] },
  });
  put("ResizeObserver", class { observe() {} });
  put("EventSource", EventSource);
  put("performance", { now: () => now });
  put("setTimeout", later(false));
  put("setInterval", later(true));
  put("clearTimeout", forget);
  put("clearInterval", forget);
  put("AbortSignal", { timeout: () => undefined });
  put("console", { ...console, warn: (...words) => (page.warned ??= []).push(words.map(String).join(" ")) });
  put("fetch", async (url) => {
    page.asked.push(url);
    const answer = page.answers[url.split("?")[0]];
    if (answer === undefined) throw new Error("no answer");
    if (typeof answer === "number") return { ok: false, status: answer };
    return { ok: true, status: 200, json: async () => structuredClone(answer) };
  });
  return page;
}
