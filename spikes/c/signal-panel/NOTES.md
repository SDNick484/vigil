# Signal panel: notes

Open `index.html` from disk. `?t=HH:MM`, `?theme=dark|light`, and (extra) `?open=s3,s4` to show folded subagents.

## Final tokens

| Token | Light | Dark | Change from the start |
| --- | --- | --- | --- |
| Panel | `#DDE4DA` | `#172022` | None |
| Desk (page around the panel) | `#CBD4C9` | `#0F1618` | Added, so the panel reads as one object |
| Line | `#27373A` | `#D5DDD3` | Dark value added |
| Quiet text | `#4F6266` | `#9FB0B0` | Added for ids, figures, and closed runs (4.9:1 and 7.4:1 on the panel) |
| Stop | `#C9302B` | `#E5484D` | Lightened in dark: the original is 3.1:1 there, now 4.2:1 |
| Caution, lamps | `#D99A12` | `#D99A12` | None, but every lamp has a Line-colored rim |
| Caution, lines | `#9A6700` | `#D99A12` | The original is 1.9:1 on the pale panel, too faint for a thin line. Now 3.8:1 |
| Clear | `#26804E` | `#3AA76B` | Darkened and lightened: the original is 3.2:1 on the pale panel |
| Possession | `#5F707C` | `#8797A3` | The original is 2.6:1 on the pale panel. Now 4.0:1 |

So "the same lamps in both themes" did not survive measurement. The hues do, the values do not.

Three rules added to the plan:

- **Only the present is lit.** Color is used for the current state and nowhere else. Past stretches are drawn in Line by
  width and pattern. Otherwise a wait answered an hour ago would still be red.
- **Two time scales.** The last 30 minutes are large. Everything earlier is squeezed to the left of a double seam. One even
  scale could not show both a 3 minute fan-out and a 40 minute sleep.
- **Below is live, above is finished.** Live subagents branch down. Finished ones fold into a numbered loop above the parent's line.
  A worker hand-off never folds while its parent is on the panel.

Type: B612 Regular only, from <https://github.com/google/fonts/tree/main/ofl/b612>, SIL Open Font License 1.1
(`B612-OFL.txt`, 150 KB as TTF). Sizes 34, 20, 16, 14, 13, and 12 px, with 11 px state text on phones. No bold: size and
the quiet color carry rank.

## How state reads without color

| State | Line | Lamp |
| --- | --- | --- |
| Running | Thick | Disc |
| Idle | Thin | Ring |
| Needs the owner, reported | Crossbars, with a square where it began | Square with a bar |
| Waiting on a reply, inferred | Dashed, with a square where it began | Square, dashed rim |
| Stalled, inferred | Thick dashed | Disc, dashed rim |
| Unknown | Dotted | Diamond, dashed rim |
| Machine asleep | No line, hatching in the gap | Hatched disc |
| Worker | Two rails, diamond at the hand-off and at the return | As above |

## Best at

- Who came from whom. The fan-out of 9, 5 of them nested, reads as a shape, and so does the hand-off out and back.
- Whether to act now: a panel with no red needs nothing that is certain.
- Sleep. The gap has a different texture from any state.
- One or two runs. An almost empty panel still looks intentional.

## Weak at

- **The branch point is not exact.** The 45 degree corners take 16 px, about 45 seconds at desktop scale and nearly 2 minutes on a phone.
  Branches less than 7 px apart share one riser. Two subagents started 20 seconds apart look simultaneous.
- **Not true 45 degree diagonals.** Only the corners are at 45 degrees; the risers are vertical. Nine true diagonals
  would have pushed the last subagent's start about 11 minutes to the right.
- **The scale break has to be learned.** A stretch left of the seam looks shorter than the same stretch right of it, by about 8 times at 17:00.
  Lines also shrink as they cross it.
- **Phones.** Names take almost half the width. At 15:18 the nested subagents are stubs a few pixels long, so the phone view is mostly the
  lamps and names. A strip board would beat it there.
- **Vertical room.** Unfolding 18 subagents makes a tall, mostly empty panel. With about 20 live runs a 900 px screen would scroll.
- **Little about effort.** No tool calls, tokens, model, or cost. A run that is busy and one that is looping look the same.
- **Many marks to learn.** The key has 10 entries. That is a lot for a page meant to be read at a glance.
- **Crossings.** Ordering by start time prevents crossings between branches going down. A worker returning late can still cross a sibling that
  started before the return. The fixture has no such case.
- **Loops overstate short runs.** A loop is at least 22 px wide, and neighbors merge, so its ends are approximate at the small scale.
- Closed sessions stay for the whole window. A real day would need a cutoff.

## Data notes

- At 15:18 the fixture has 10 running, not 11: `s3` closed at 15:17:49. The peak of 11 is at 15:16:43, so scrub to 15:17 to see it.
- The stall is lit from 16:58, when the 10 minute rule admits it. The line before that is still drawn as reported running.
- An inferred wait is amber, even in "Needs you". Red is kept for reported needs.

## Building it for real

- `panel.js` is already split. Part 1 (`layout`) takes data, a time, and the opened parents, and returns
  rows, pieces, folded children, sleeps, and items, with no pixels in it. It moves to Python as the pure function behind `/api/v1/lanes`,
  about 100 to 150 lines plus tests.
- The browser keeps time to pixels, row heights, risers, and loop merging, because they depend on width. Section 10 says the browser
  "only draws", so this is a small stretch of it. The alternative is to send a width and have the server place everything.
- The lane response must carry the hand-off times (offered, taken), the stall start, `clipped_start`, and the last-known flag.
- "Which parents are open" is view state. Send folded children always, and let the browser unfold them without a request.
- Between messages the browser must advance "now" by itself, or lines freeze. It must also stop when the stream is lost.
- Still to do: a WOFF2 subset of the font, a way to answer from "Needs you", local time instead of UTC, and a screen-reader pass.
  The drawing is hidden from screen readers; the HTML list beside it has every name and state, but not the parent of each run or the history.

## JavaScript

This prototype: 489 lines, 25 KB, 8 KB gzipped, no dependencies. About 80 lines are layout and 30 are data parsing, which leave for
the server, and about 40 are replay. Estimate for the real view: 400 to 500 lines, including the event stream, polling fallback, and reconnection.
A full redraw takes about 1.2 ms in headless Firefox on the desktop, so no diffing is needed.

## Checked

- Firefox 161 only, headless. No horizontal overflow at 390, 720, 721, 1024, and 1440 px, sampled every 5 minutes of the window.
- Mouse: play advances the clock. Tab reaches every control with a solid 3 px outline (computed style, both themes), and focus stays on a
  button after it unfolds a parent. Arrow keys move the scrubber.
- Not checked: Space and Enter on the buttons (the headless window did not hold focus, and a plain test page failed the same way; they are native
  buttons), reduced motion (written, not exercised), Chrome, Safari, a real phone, and color-blind simulation.
