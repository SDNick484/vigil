// When the live page falls back to polling, and when it returns to the stream (feed.js).

import assert from "node:assert/strict";
import { test } from "node:test";

import { browser } from "./browser.mjs";
import { follow, givesUp, isBehind, triesAgain, tryFrom } from "./fleet/feed.js";

const well = { closed: false, errors: 0, opening: null, behind: null };

test("a stream that works is kept, however long it is quiet", () => {
  assert.equal(givesUp(well), false);
  assert.equal(givesUp({ ...well, errors: 2, opening: 9_999 }), false);
  assert.equal(givesUp({ ...well, behind: 4_999 }), false);
});

test("a stream that does not work is given up", () => {
  for (const wrong of [{ closed: true }, { errors: 3 }, { opening: 10_000 }, { behind: 5_000 }]) {
    assert.equal(givesUp({ ...well, ...wrong }), true, JSON.stringify(wrong));
  }
});

test("the stream is behind when a read found more than it told", () => {
  assert.deepEqual([isBehind(4, 5), isBehind(5, 5), isBehind(6, 5)], [true, false, false]);
});

test("the stream is tried again after five minutes, from just before the last news", () => {
  assert.deepEqual([triesAgain(299_999), triesAgain(300_000)], [false, true]);
  assert.deepEqual([tryFrom(7), tryFrom(0)], [6, 0]);
});

const LANES = "/api/v1/lanes";
const CURSOR = "/api/v1/fleet/cursor";

// A page that follows, with its stream open.
async function followed() {
  const page = browser({ answers: { [LANES]: { cursor: 5 }, [CURSOR]: { cursor: 5 } } });
  let cursor = null;
  page.shown = [];
  follow({
    url: () => LANES, take: (raw) => { cursor = raw.cursor; }, cursor: () => cursor,
    live: () => page.shown.push("live"), stale: (say) => page.shown.push(say(" Last.")),
    off: () => page.shown.push("off"), broken: (error) => { throw error; },
  });
  await page.pass(0);
  assert.equal(page.streams[0].url, "/api/v1/stream?after=5");
  page.streams[0].open();
  return page;
}

test("a quiet service keeps its stream", async () => {
  const page = await followed();
  await page.pass(600_000);
  assert.equal(page.streams.length, 1);
  assert.equal(page.streams[0].readyState, 1);
  assert.equal(page.asks(CURSOR), 0);
  assert.equal(page.asks(LANES), 21); // the first, and one every 30 s, so that the time moves on
});

test("news on the stream is read at once", async () => {
  const page = await followed();
  page.answers[LANES] = { cursor: 6 };
  page.streams[0].tell(6);
  await page.pass(250);
  assert.equal(page.asks(LANES), 2);
});

test("a stream that opened and went silent is replaced by polling, and tried again", async () => {
  const page = await followed();
  page.answers[LANES] = page.answers[CURSOR] = { cursor: 9 }; // and the stream says nothing
  await page.pass(30_000); // the next read finds the news
  assert.equal(page.streams[0].readyState, 1);
  await page.pass(6_000);
  assert.equal(page.streams[0].readyState, 2);
  await page.pass(10_000);
  assert.equal(page.asks(CURSOR), 2);
  await page.pass(292_000);
  assert.equal(page.streams.length, 2);
  assert.equal(page.streams[1].url, "/api/v1/stream?after=8");
  page.streams[1].open();
  page.streams[1].tell(9); // it delivers, so the polling ends
  const asked = page.asks(CURSOR);
  await page.pass(60_000);
  assert.equal(page.asks(CURSOR), asked);
});

test("a stream that never opens is given up after ten seconds", async () => {
  const page = browser({ answers: { [LANES]: { cursor: 5 }, [CURSOR]: { cursor: 5 } } });
  follow({ url: () => LANES, take() {}, cursor: () => 5, live() {}, stale() {}, off() {}, broken() {} });
  await page.pass(9_000);
  assert.equal(page.streams[0].readyState, 0);
  await page.pass(2_000);
  assert.equal(page.streams[0].readyState, 2);
});

test("what vigil answers decides what is shown", async () => {
  const page = await followed();
  page.answers[LANES] = 401;
  await page.pass(30_000);
  assert.match(page.shown.at(-1), /^You are signed out\. .* Last\.$/);
  delete page.answers[LANES];
  await page.pass(5_000);
  assert.match(page.shown.at(-1), /^Cannot reach vigil\. Last\. Trying again/);
  page.answers[LANES] = 404;
  await page.pass(5_000);
  assert.equal(page.shown.at(-1), "off");
  assert.equal(page.streams.at(-1).readyState, 2);
});
