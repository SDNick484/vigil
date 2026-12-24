# The score: notes

Open `index.html` from disk. `?t=HH:MM` sets the time, `?theme=dark|light` the theme. Also `?span=15|45|180`
(minutes shown), `?open=s3` (unfold finished children), and `?run=s3` (show a run's totals).

## How to read it

- A machine is a system, an agent is a stave, and bar lines fall on round clock times. The right edge is the time shown.
- The stave's three lines are read (top), edit (middle), and run (bottom). Reads stand on the top line, searches are
  hollow there, edits are blocks on the middle line, commands hang below the bottom line, and spawn calls are hollow
  triangles. A mark is as wide as the call lasted, with a minimum width.
- Shaded stave: running. One thin line: idle. Thick bar with end stops: waiting on someone. Zigzag: unknown.
  No line at all between two slashes: the machine slept. Double bar: finished.
- Dashed always means inferred, including an inferred finish.
- Red is only for what needs the owner at the time shown. A settled wait keeps its shape and turns to ink.
- Gray under the stave is output tokens per minute, on a square-root scale shared by all runs.
- A finished child folds into one line under its session after 2 minutes. A hand-off to a worker keeps its stave while in view.
- The replay strip draws all 36 runs, so it is also the map of the whole recording.

## Tokens and type

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| Paper | `#e9ebf5` | `#23244a` | Background |
| Ink | `#272755` | `#e0e2f7` | Text, marks, settled waits |
| Rest | `#62648c` | `#a3a6cf` | Idle, asleep, finished, secondary text |
| Rule | `#c3c7de` | `#42446f` | Bar lines |
| Sounding | `#14705f` | `#72d0b4` | Running |
| Owner | `#c4202f` | `#ff7f7a` | Needs the owner, nothing else |
| Doubt | `#8c5c00` | `#ecb954` | State unknown |

The palette is the diazo print once used to copy orchestral parts: violet-blue ink on pale coated paper, with the
negative as the dark theme. All text colors measure at least 4.7:1 on their paper.

Type: Commissioner, flared cut (`FLAR` 100), one family, weights 400 to 700, sizes 12, 13, 14, 15, 18, and 46 px.
Font file: Google Fonts, Commissioner v24, Latin subset, 48 KB. SIL Open Font License 1.1, in `commissioner-OFL.txt`.

## Best at

- Where the time went: long commands, bursts of short ones, idle stretches, and waits look different without reading.
- Waits. A 15 minute question is 15 minutes long on the page, beside what else ran in that time.
- The hand-off as one shape: out, work, permission wait, more work, a gap before the lead took the result, back.
- Sleep, which reads as absence because everything else is a line.

## Weak at

- A burst is squeezed. At 45 minutes, the 15:18 peak puts nine children in the last tenth of the width and leaves most
  of the page empty. 15 minutes fixes that and loses the history. No one scale suits both; compare `desktop-peak.png`
  with `desktop-peak-15min.png`.
- It needs learning. Six mark kinds and the line positions rely on the key. States also have words; marks do not.
- At the peak a child stave is 8 to 12 px tall. You can see that it is busy, not reliably whether it reads or edits.
- This data is mostly commands (707 of 850 real calls), so many staves look alike. The position code earns less than hoped.
- "Who needs me" is answered by the list at the top, not by the score. The strip board should win there.
- Fan-out is legible but not its strength. Stems at nearly the same time crowd together, and they cross rows between.
- On a phone it works but scrolls: about 860 px of score at the peak. The 15 minute default also hides older hand-offs
  (at 17:00 the worker is folded under "2 finished").
- Marks can mislead. The fixture keeps 376 of 850 real calls, so gaps between marks are not silence. The key says so.
  Minimum widths also make very short calls look longer than they were.
- Rows jump when children enter or fold, and all staves rescale to fit. During fast replay this is visible.
- The strip shows the recording's future, faded. That is right for replay and would be absent live.
- When the laptop is awake or asleep with no open run in view, its system is only a heading.

## Building it for real

The split is already made. `layout.js` has no pixels: it takes data, a time, a span, and the unfolded sessions, and
returns systems, rows, cut segments, marks, links, counts, and needs. It would become the Python function behind
`GET /api/v1/lanes`, with pytest cases for sleep cuts, folding, linger, stalls, and nesting.

- The `lanes` answer needs more than lanes, segments, and links: tool marks with kind and times, and tokens per minute
  per run. This is the heaviest payload of the three candidates. Marks closer than a pixel should be merged on the
  server, which needs the client to send its width or a time resolution.
- `lanes` needs `span` and the unfolded ids, or it should always send finished children and let the browser fold them.
- The server must know a call's end. A call with no end is drawn to the current time.
- Live motion: the browser slides the time axis from its own clock between fetches, and must stop doing so when the
  stream is lost, or silence would be drawn as running.
- A wide span needs a rule for choosing it. A manual switch is what is here; an automatic one was not tried.
- Under a strict content security policy: there is no inline script or style attribute in the HTML. Row positions are
  set through `element.style`, which the policy allows.

## Amount of JavaScript

| Part | Lines now | For real |
| --- | --- | --- |
| Layout (`layout.js`) | 226 | 0 in the browser, about 300 lines of Python |
| Drawing, header, strip, key, controls (`score.js`) | 525 (24 KB, 8 KB gzipped) | about 550 |
| Stream, polling fallback, reconnect, errors | none | about 120 to 150 |

About 700 lines in the browser. The last column is an estimate.

## Checked

Headless Firefox 161 only. Every 30 seconds of the recording was drawn at 1440 and 390 px with no script error and no
sideways scrolling, and the score never exceeded 650 px at 1440 px wide. A redraw took about 3.4 ms. Tab order, arrow
keys on the scrubber, and focus surviving replay were exercised by script. Not checked: Chrome, Safari, a real phone,
or a screen reader.
