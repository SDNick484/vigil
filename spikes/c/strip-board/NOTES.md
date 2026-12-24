# Strip board: notes

Throwaway prototype for spike C. Open `index.html` from disk. Parameters: `?t=HH:MM` or `HH:MM:SS` (fixture time), `?theme=dark|light`, and `?open=s3,s4` (expand finished groups).

## Structure

- One strip per run, in four bays stacked top to bottom: needs you, working, resting, and done. The order is the same on a phone and on a desktop. On a desktop each strip is one line and its fields align across every bay.
- **A run that needs you leaves its lead.** The child or worker strip goes up into "Needs you" and leaves a marked slot under its lead. The lead keeps its own true state. Links run both ways.
- **Strips move on evidence, never on silence.** On a sleeping machine, or when the state is not known, a strip keeps its bay and last known state and is marked.
- Finished children collapse into one row with one mark per run, stacked where they overlapped. The worker stays as its own strip until its lead ends, because its result has to be taken back.
- The one motion is a strip sliding to its new bay. Play stops for a second at each move, so a 13 second question is not missed. Reduced motion turns the slide off.

## Tokens and type

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| Board | `#A9B9C3` | `#1D2C37` | Page |
| Paper | `#F8FAFB` | `#30434F` | A Claude Code strip |
| Canary | `#F7E59A` | `#5A4F1C` | A strip from another harness |
| Ink | `#13232F` | `#EDF3F6` | Text, and waits that are over |
| Cobalt | `#1C56A6` | `#2F68AE`, trace `#6EA6EA` | Running |
| Red | `#C4142F` | `#D42C45` | The owner is needed now. Nothing else |

- A reported state is solid; a guess is dashed and says "Guess". Diagonal hatching means asleep and nothing else. Dots in the trace mean not known.
- Shapes: triangle for running, bars for idle, diamond for needs you, question mark for unknown, and tick for finished.
- Type: Encode Sans, one variable file (weight and width axes, 286 KB, not subset), from `github.com/google/fonts/tree/main/ofl/encodesans`, SIL Open Font License 1.1, text in `OFL.txt`. Condensed widths carry the fields, wide ones the bay names.

## Best at

- "What needs me": the first thing on the page, with reason, wait, and certainty, on a phone without scrolling.
- The normal case. Empty bays shrink to one line, so one or two strips look finished, not lost.
- Comparing runs field by field: tokens, tools, and time in state line up.
- Phones. The peak (10 or 11 running) fits about one and a half screens at 390 px.

## Weak at

- **Time across runs.** Each lead's trace has its own scale, so equal lengths on two leads do not mean equal time. "What was going on at 15:10" needs the replay control.
- **Traces are coarse.** On a desktop a trace is about 180 px. In a three-hour run one pixel is a minute, and short states are drawn at a 2 px minimum, so they look longer than they were.
- **Hand-offs are a list of times, not a picture.** Who gave what to whom, and what the lead did meanwhile, is clearer in a drawing with joined lines.
- **Splitting a family.** When a worker needs you, it and its lead are in two places. The slot helps, but it is one more thing to learn.
- **Position is not stable.** Strips move, so the eye cannot learn where a run lives. With several leads changing state often, the board would jump. The slide marks only strips that change bay; the rest shift at once.
- **It is a list.** It scales by scrolling, and it has the least visual character of rhythm or flow.
- Two meanings of a count: "Working" counts agents, the other bays count strips.
- Yellow paper for another harness works for one other harness. A third and fourth would need more tints or only the name.
- At 320 px long child names are cut short.

## Data notes

- The laptop is awake at 17:00 in the fixture. `desktop-now.png` therefore shows its sleep as a hatched gap in a finished strip and as a time range in the header. `desktop-asleep.png` and `phone-asleep.png` (14:40) show the machine actually asleep.
- 15:18 has 10 running, because `s3` ended at 15:17:49. `?t=15:17` shows the peak of 11.
- Before a run ends, tool counts are estimates: the kept sample scaled to the true total. Token counts are exact and are output tokens only.
- The permission item says "run a command" from the tool kind. The fixture does not say the command was outside the workspace.

## Building it for real

- `layout.js` is already a pure function of data and time with no DOM. It becomes the server function behind `/api/v1/lanes`, in Python, tested in pytest. The response changes shape: bays holding ordered rows (strip, slot, finished group), not lanes and segments.
- The server decides bay, order, collapse, reason, certainty, trace bars in percent, and texts. Expanding a finished group needs either its rows in the payload or a second request.
- "9m" goes stale between events. Send `since` and let the browser format it, or refetch each minute.
- The browser keeps rows by run id, patches what changed, and slides a strip whose bay differs. Real use needs a rule for bursts: at most one reorder every second or two, and none while a finger or focus is on a strip.
- Still to design: an action on a "needs you" strip, more than one hub time zone, and how long "Done" keeps strips.

## Amount of JavaScript

- Prototype: `board.js` is about 225 lines (11 KB) and `layout.js` about 245 lines (14 KB), unminified, no library.
- For real: an estimated 200 to 250 lines in the browser, including the event stream and polling fallback, with the replay code mostly gone. The layout becomes roughly 250 to 300 lines of Python.

## Checked

Headless Firefox: no script errors, all 36 runs drawn at 17:00 with groups expanded, no sideways scroll at 320, 390, 768, 1000, and 1440 px, focus kept during playback, and text contrast of at least 4.5 to 1 on the main pairs in both themes. Not checked: a real phone, a screen reader, other browsers, and the reduced-motion setting (code only).
