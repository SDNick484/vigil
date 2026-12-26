// What the drawn pages share: words, times, and SVG.
//
// Text from the server reaches a page only as textContent, and never as the name of a class, an
// element, or an attribute.

export const MIN = 60_000;
const SVG = "http://www.w3.org/2000/svg";
export const byId = (id) => document.getElementById(id);

const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const dated = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
export const at = (time) => clock.format(time);
// With the date once the time alone could be taken for today's.
export const when = (time, now) => (now - time > 12 * 60 * MIN ? dated : clock).format(time);

// A name from a machine, without the characters that turn the direction of the text around them.
export const clean = (name) => String(name).replace(/[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, "");
// A name inside a sentence: its own direction, left or right, stays inside.
export const aside = (name) => `\u2068${name}\u2069`;

export function lasted(ms) {
  if (ms < MIN) return `${Math.max(0, Math.floor(ms / 1000))} s`;
  return ms < 90 * MIN ? `${Math.floor(ms / MIN)} min` : `${(ms / 60 / MIN).toFixed(1)} h`;
}

export const px = (value) => {
  const number = Number(value);
  return Number.isFinite(number) ? Math.round(number * 10) / 10 : 0;
};
// A path whose every number has been through px.
export const path = (parts, ...numbers) => String.raw({ raw: parts }, ...numbers.map(px));

export function svg(parent, name, attributes, text) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) {
    node.setAttribute(key, typeof value === "number" ? px(value) : value);
  }
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}

// Text no wider than `width`, cut short when it must be. Returns the width it takes.
export function fit(parent, attributes, text, width) {
  const node = svg(parent, "text", attributes, text);
  if (node.getComputedTextLength() > width) {
    const letters = [...text];
    let few = 0;
    let many = letters.length;
    while (few < many) {
      const half = Math.ceil((few + many) / 2);
      node.textContent = `${letters.slice(0, half).join("").trimEnd()}\u2026`;
      if (node.getComputedTextLength() > width) many = half - 1; else few = half;
    }
    node.textContent = few ? `${letters.slice(0, few).join("").trimEnd()}\u2026` : "";
    svg(node, "title", {}, text);
  }
  return node.getComputedTextLength();
}
