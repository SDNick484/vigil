# Spike C: three live views from one recorded window

Run on 2026-12-23. Three prototypes, each built by a separate agent from the same fixture, each a
static page with vanilla JavaScript and SVG. Checked in headless Firefox only: no script errors and
no sideways scrolling from 390 to 1440 px. Not checked: other browsers, a real phone, a screen
reader, or the reduced-motion setting.

## Verdict

**The owner picks.** The recommendation is the signal panel for the live page, with the strip
board's "needs you" card at phone width. The score asks the most of the server for the least gain
at a glance.

## The fixture

One continuous three-hour window of real Claude Code sessions on one machine, reduced to the
design's event shapes, with every name replaced by a placeholder: 36 runs, 1,142 events, and 7
"needs you" items. The peak is 12 open runs with 11 running at once, 5 of them nested two deep.

Real history had no permission events, hand-offs, sleeps, unknown states, or compactions in that
window, so a marked synthetic overlay adds them: a laptop that sleeps for 40 minutes, an
Antigravity worker that waits 3 minutes for the owner, a stalled subagent, and a 150 second
unknown state. 72 events and 3 runs are synthetic, and the fixture says which.

Tool calls are thinned (376 of 850 kept) and usage is summed per run per minute. Run totals are
exact.

## The three

| | Signal panel | Score | Strip board |
| --- | --- | --- | --- |
| Structure | One line per run on a shared time axis. Children branch off and fold back. Lamps show the current state | One stave per run. Tool calls are marks, waits have length, tokens run underneath | No time axis. One strip per run, sorted into bays: needs you, working, resting, done |
| Best at | Fan-out, nesting, and the hand-off as shapes. Sleep looks unlike any agent state. Good with one or two runs | Where the time and the work went. A 15 minute wait is 15 minutes long | What needs the owner, why, for how long, and how certain, at the top of a phone |
| Weak at | No tool calls or tokens. A key to learn. On a phone at the peak, nested lines are stubs | Child staves too small at the peak. "Who needs me" comes from the list. Most real calls are commands, so staves look alike | Time does not compare across leads. A hand-off is a list of times. Strips can jump when busy |
| Needs from the server | Lanes, segments, and links: what the layout function already returns | The same, plus tool marks and tokens per minute. The heaviest payload | Runs with current state and a small state ribbon. The lightest |
| Browser code, estimated | 400 to 500 lines | About 700 lines | 200 to 250 lines |
| Type | B612 | Commissioner | Encode Sans |

All three keep red for "the owner is needed" and nothing else, draw a guessed state differently
from a reported one, and show a sleeping machine as its own condition.

## What the bake-off taught, whichever wins

- Only the current state should be lit. With the past drawn quietly, red always means now.
- Recent time needs more room than old time. Two prototypes changed scale for the last 30 to 45
  minutes.
- Finished children fold into a count on the parent. All three did this and none missed it.
- A worker that needs the owner is easy to lose under its lead. The strip board moves it to the top
  and leaves a marked slot behind, which is worth copying.
- At 390 px no time axis survives a peak of 11. A phone needs the list first and the picture second.
- The starting palette failed contrast in places and was adjusted per theme. The tokens in the
  design are a starting point.

## Where the prototypes are

On the branch `claude/vigil-fleet-spikes`, under `spikes/c/`, with the fixture, each prototype's
`NOTES.md`, and screenshots. They are throwaway and are not merged. Open an `index.html` from disk.
`?t=HH:MM` sets the moment shown and `?theme=dark` the theme. `?t=15:17` is the peak, `?t=16:33`
the worker waiting, and `?t=14:40` the sleeping laptop.

Whether server-sent events pass the tunnel and the access proxy was not tested here. It stays on
the design's UNVERIFIED list until the hub is deployed.
