// Keeps a drawn page up to date: it reads the page's answer when the change stream has news, and now
// and then without any. When the stream does not reach the page, it asks for the cursor instead.

import { MIN } from "./panel.js";

const GAP = 250; // the least time between two reads
const IDLE = 30_000; // read this often with no news, so that the time moves on
const RETRY = 5_000;
const OFF = 60_000;
const POLL = 5_000;

// The stream can fail without a word: a proxy may hold back all it sends, or all but its start.
const MAX_ERRORS = 3;
const OPEN_WITHIN = 10_000;
const TOLD_WITHIN = 5_000;
const STREAM_AGAIN = 5 * MIN;

// Whether a read found news that the stream has not told of.
export const isBehind = (told, found) => found > told;

// Whether to give up on the stream and poll: it is closed for good, it keeps failing, it has been
// `opening` for too long, or it is open and has been `behind` for too long. Both are times in
// milliseconds, and null when it is not so.
export const givesUp = ({ closed, errors, opening, behind }) => closed || errors >= MAX_ERRORS
  || (opening !== null && opening >= OPEN_WITHIN) || (behind !== null && behind >= TOLD_WITHIN);

// Whether a page that polls should try the stream again, `since` milliseconds after it gave up.
export const triesAgain = (since) => since >= STREAM_AGAIN;

// Where that try starts: one before the last news, so that a stream that works tells it at once.
export const tryFrom = (cursor) => Math.max(0, cursor - 1);

// `url()` is what to read. `take(raw)` keeps an answer, or returns a promise of having done so, and
// `cursor()` is the one in it, or null with none. Then one of these shows it: `live()`; `stale(say)`,
// when vigil does not answer, with `say(last)` for a sentence that has `last` in it; `off()`, when
// there is nothing here to follow; or `broken(error)`, when one of the others failed. `gap` is the
// least time between two reads. `news` is the change stream, and `newest` answers with its cursor.
// Returns a function that reads again now.
export function follow({
  url, take, cursor, live, stale, off, broken, gap = GAP, news = "/api/v1/stream", newest = "/api/v1/fleet/cursor",
}) {
  // There is nothing here. Everything stops but a read once a minute, which starts it again.
  function stopped() {
    stopStream();
    stopPolling();
    off();
    due = Infinity;
    loadIn(OFF);
  }

  // Reads the answer and shows it. Returns how long to wait before the next time.
  async function load() {
    let answer;
    try {
      answer = await fetch(url(), { cache: "no-store", signal: AbortSignal.timeout(15_000) });
      if (answer.ok) await take(await answer.json());
    } catch (error) {
      console.warn("vigil: could not read the answer:", error);
      answer = null;
    }
    if (answer?.ok) {
      if (!source && !polls) listen(cursor());
      compare();
      live();
      return IDLE;
    }
    if (answer?.status === 404) {
      stopped();
      return OFF;
    }
    stale(answer?.status === 401
      ? (last) => `You are signed out. Reload the page to sign in.${last}`
      : (last) => `Cannot reach vigil.${last} Trying again every few seconds. If this goes on, reload the page.`);
    return RETRY;
  }

  let timer = 0;
  let due = Infinity;
  let loading = false;
  let again = false;

  function loadIn(delay) {
    if (performance.now() + delay >= due) return;
    clearTimeout(timer);
    due = performance.now() + delay;
    timer = setTimeout(reload, delay);
  }

  async function reload() {
    clearTimeout(timer);
    due = Infinity;
    if (loading) { again = true; return; }
    loading = true;
    again = false;
    let next = RETRY;
    try {
      next = await load();
    } catch (error) {
      broken(error);
    } finally {
      loading = false;
      loadIn(again ? gap : next);
    }
  }

  let source = null;
  let stream = null; // of `source`: the last cursor it told, its errors, and since when it is opening or behind
  let polls = 0;
  let gaveUp = 0;

  function listen(after) {
    source = new EventSource(`${news}?after=${after}`);
    stream = { told: after, errors: 0, opening: performance.now(), behind: null };
    source.onopen = () => { stream.opening = null; compare(); };
    source.onmessage = (event) => {
      stream.told = Number(event.lastEventId);
      stream.errors = 0;
      compare();
      stopPolling(); // It delivers, so nothing else is needed.
      loadIn(gap);
    };
    source.onerror = () => {
      stream.errors += 1;
      stream.opening ??= performance.now();
      stream.behind = null;
      watch();
    };
  }

  // Notes since when the stream is behind, once it is open.
  function compare() {
    if (!source || cursor() === null) return;
    const behind = stream.opening === null && isBehind(stream.told, cursor());
    stream.behind = behind ? stream.behind ?? performance.now() : null;
  }

  function watch() {
    const now = performance.now();
    const since = (time) => (time === null ? null : now - time);
    if (source) {
      const closed = source.readyState === EventSource.CLOSED;
      if (!givesUp({ closed, errors: stream.errors, opening: since(stream.opening), behind: since(stream.behind) })) return;
      stopStream();
      gaveUp = now;
      polls ||= setInterval(poll, POLL);
    } else if (polls && cursor() !== null && triesAgain(now - gaveUp)) {
      listen(tryFrom(cursor()));
    }
  }

  function stopStream() {
    source?.close();
    source = null;
  }

  function stopPolling() {
    clearInterval(polls);
    polls = 0;
  }

  // The stream does not reach this page, so ask for the cursor instead.
  async function poll() {
    try {
      const answer = await fetch(newest, { cache: "no-store", signal: AbortSignal.timeout(POLL) });
      if (answer.status === 404) stopped();
      else if (answer.ok && (await answer.json()).cursor !== cursor()) loadIn(gap);
    } catch {
      loadIn(gap); // which says what is wrong
    }
  }

  setInterval(watch, 1_000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadIn(0); });
  reload();
  return () => loadIn(0);
}
