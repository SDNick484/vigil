// The live page's own script (live.js), from the answers of a real vigil (tests/test_live_script.py
// writes them), in the browser of browser.mjs.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { browser } from "./browser.mjs";

const scenes = JSON.parse(readFileSync(new URL("./scenes.json", import.meta.url), "utf8"));
const LANES = "/api/v1/lanes";
const NEEDS = "/api/v1/needs-you";
let loaded = 0;

// The page as it is once it has read `scene`.
async function shown(scene, width) {
  const answers = scene === null ? { [LANES]: 404 } : { [LANES]: scenes[scene].lanes, [NEEDS]: scenes[scene].needs };
  const page = browser({ answers, width });
  await import(`./fleet/live.js?${loaded += 1}`); // a new one each time
  await page.pass(0);
  assert.equal(page.warned, undefined);
  page.streams[0]?.open();
  return page;
}
const texts = (page) => page.byId.art.all("text").map((node) => node.textContent);

test("an empty store says that nothing runs", async () => {
  const { byId } = await shown("none");
  assert.equal(byId.summary.textContent, "Nothing is running");
  assert.deepEqual([byId.panel.hidden, byId.empty.hidden, byId.needs.hidden], [false, false, true]);
  assert.equal(byId.key.children.length, 0);
});

test("a vigil without the live view says how to turn it on", async () => {
  const { byId } = await shown(null);
  assert.equal(byId.summary.textContent, "The live view is off");
  assert.deepEqual([byId.panel.hidden, byId.key.hidden], [true, true]);
});

test("one run has its line, its lamp, and its name", async () => {
  const page = await shown("one");
  assert.equal(page.byId.summary.textContent, "1 running");
  assert.equal(page.byId.empty.hidden, true);
  assert.equal(page.byId.art.all("circle").length, 1);
  assert.ok(texts(page).includes("demo"));
});

test("eleven runs at once all have a row, on a desktop and on a phone", async () => {
  for (const width of [1440, 390]) {
    const page = await shown("eleven", width);
    assert.equal(page.byId.art.all("circle").length, 11);
    assert.equal(page.byId.rows.children.length, 21); // and the ten that are folded, as text
    const [button] = page.byId.folds.children;
    assert.equal(button.textContent, width === 390 ? "12" : "Show 8 of 12");
  }
});

test("a button unfolds what is finished, and keeps the focus", async () => {
  const page = await shown("eleven");
  const [button] = page.byId.folds.children;
  const before = page.byId.art.all().length;
  button.focus();
  button.click();
  assert.deepEqual([button.textContent, button.getAttribute("aria-expanded")], ["Fold", "true"]);
  assert.ok(page.byId.art.all().length > before);
  await page.pass(30_000); // drawn again
  assert.equal(document.activeElement, button);
  assert.equal(page.byId.folds.children[0], button);
  button.click();
  assert.equal(button.getAttribute("aria-expanded"), "false");
  assert.equal(page.byId.art.all().length, before);
});

test("what needs a person is a card, and red on the panel", async () => {
  const { byId } = await shown("needs");
  assert.equal(byId.needs.hidden, false);
  assert.deepEqual(byId["needs-list"].children.map((card) => card.className), ["sure", "guess"]);
  assert.match(byId["needs-list"].children[0].textContent, /^Asks for permission/);
  const lamps = byId.art.all("rect").map((node) => node.className).filter((name) => name.startsWith("lamp"));
  assert.deepEqual(lamps.sort(), ["lamp maybe", "lamp stop"]);
});

test("nothing is red when nobody is needed", async () => {
  const { byId } = await shown("eleven");
  assert.deepEqual(byId.art.all().filter((node) => /\b(stop|maybe)\b/.test(node.className)), []);
});

test("a branch is one path, and the drawing grows no faster than the runs", async () => {
  const count = async (scene) => (await shown(scene)).byId.art.all().length;
  const [few, many] = [await count("fifty"), await count("hundred")];
  assert.ok(many - few <= 50 * 8, `${few} and ${many}`);
  const { byId } = await shown("hundred");
  const branches = byId.art.all("path").filter((node) => /^M[\d.]+ [\d.]+l[\d.]+ [\d.]+V/.test(node.getAttribute("d")));
  assert.equal(branches.length, 100);
});

test("a branch moves once, when its run first appears", async () => {
  const page = await shown("fifty");
  const fresh = () => page.byId.art.all("path").filter((node) => /\bfresh\b/.test(node.className)).length;
  assert.equal(fresh(), 0); // not on the first drawing
  page.answers[LANES] = scenes.hundred.lanes;
  await page.pass(30_000);
  assert.equal(fresh(), 50);
  await page.pass(30_000);
  assert.equal(fresh(), 0);
});

test("a machine's sleep is a gap in its lines", async () => {
  const page = await shown("asleep");
  const lines = page.byId.art.all("path").filter((node) => /^line clear/.test(node.className) && node.getAttribute("stroke-width") === "6");
  assert.equal(lines[0].getAttribute("d").match(/M/g).length, 2);
  assert.ok(texts(page).some((text) => text.startsWith("slept ")));
  assert.match(page.byId.rows.textContent, /slept /);
});

test("a name is text, whatever is in it", async () => {
  const scene = structuredClone(scenes.needs);
  const name = "<img src=x onerror=alert(1)>";
  for (const one of [...scene.lanes.lanes, ...scene.needs.items]) one.label = name;
  scenes.markup = scene;
  const page = await shown("markup");
  const tags = new Set(Object.values(page.byId).flatMap((node) => node.all()).map((node) => node.tag));
  assert.equal(tags.has("img"), false);
  assert.ok(page.byId["needs-list"].textContent.includes(name));
});

test("when vigil stops answering, the page says so and what it shows is old", async () => {
  const page = await shown("needs");
  page.answers[LANES] = undefined;
  await page.pass(30_000);
  assert.match(page.byId.notice.textContent, /^Cannot reach vigil\. This is what it last said, at /);
  assert.ok(page.byId.panel.classList.contains("stale") && page.byId.needs.classList.contains("stale"));
});
