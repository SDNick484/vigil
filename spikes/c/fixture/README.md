# Spike C fixture

One recorded three-hour window, content removed, plus a marked synthetic overlay.

- `fixture.json`: the data (about 392 KB).
- `fixture.js`: the same object as `window.VIGIL_FIXTURE`, for pages opened from disk.
- `build_fixture.py`: the script that made both. The real window is an argument and is not recorded here.

## Window (fixture time, UTC, 2026-01-15)

14:00:00 to 17:00:00. One continuous window, not spliced. Treat 17:00:00 as "now".

| Time | What happens |
| --- | --- |
| 14:00 to 15:18 | `s3`: 18 child runs in waves, 10 of them workflow agents. `s1` and `s2` were already open and mostly idle |
| 14:05 to 15:12 | Laptop session `syn-s1` (synthetic), asleep 14:24 to 15:04 |
| 15:10 to 15:29 | `s4` overlaps `s3`, then fans out to 9 concurrent subagents, 5 of them nested (depth 2, under `s4-a04`) |
| 15:38 to 16:21 | Quiet stretch: only `s4` has any activity. `s2` is still open and idle. A synthetic failed probe is at 15:58 |
| 16:22 to 17:00 | `s5`, with the synthetic worker `syn-w1`, and one real background subagent |
| 16:48 to 17:00 | `s4` busy again. The synthetic subagent `syn-a1` is stalled. `s5` is waiting on a question |

## Counts

| | Total | Of which synthetic |
| --- | --- | --- |
| Machines | 2 | 1 |
| Runs | 36 (6 main, 19 subagent, 10 workflow, 1 worker) | 3 |
| Events | 1,142 | 72 |
| `needs_you` items | 7 | 3 |

Peak at 15:16:43: 12 open runs, 11 of them `running`. That is 9 subagents plus 3 main runs, all real.

## Schema

All times are ISO 8601 UTC strings with milliseconds, so they sort as text. `null` means "none" or "still open". A record with `"synthetic": true` was made up; real records have no such key.

### `meta`

| Field | Meaning |
| --- | --- |
| `schema`, `semconv` | Fixture format version, and the attribute-name mapping version |
| `window.start`, `window.end` | The window |
| `spliced` | `false` |
| `counts` | Machines, sessions, runs, events, by kind and by name |
| `peak_concurrent` | `open_runs` (between start and end), `open_runs_real_only`, `running_runs` (state `running`), `child_runs_real_only`; each has `count` and `at` |
| `thinning` | Tool calls in the window, and how many were kept as events |
| `usage_rollup` | Messages covered by the usage events |
| `synthetic` | Every synthetic id: machine, runs, events, tool calls, hand-off, permission, policy, and `needs_you` items. The synthetic segment in a real run is listed as `<run>#segment@<from>` |

### `machines[]`

`id`, `label`, and `silent[]` with `from`, `to`, and `kind` (`asleep`).

### `runs[]` (sorted by start)

| Field | Meaning |
| --- | --- |
| `id` | `s3` for a main run (same as its session), `s3-a07` for a child, `syn-*` for synthetic |
| `parent` | Parent run id, or `null` for a main run |
| `session`, `machine`, `harness` | Where it belongs |
| `label` | Main run: project placeholder. Child: agent type. Not unique |
| `kind` | `main`, `subagent`, `workflow`, or `worker` |
| `depth` | 0 for main, 1 or 2 for children |
| `model` | Most used model in the run |
| `start`, `end` | `end` is `null` if still open at the window's end |
| `clipped_start` | `true` if the run began before the window; `start` is then the window start |
| `background` | Children only: launched in the background |
| `segments[]` | `from`, `to`, `state`, `waiting_on`, `source`, and an optional `pending_background` count (no turn in this window ended with background work, so it never appears). They are contiguous from `start` to `end`, or to the window's end |
| `tools_by_kind` | All tool calls in the window, before thinning |
| `tokens` | `input`, `output`, `cache_read`, `cache_write` in the window, each message counted once |

`state` is `running`, `idle`, `requires_action`, or `unknown`. `waiting_on` is `permission`, `question`, `reply`, or `null`. `source: "inferred"` marks a guess and must look different.

### `needs_you[]` (sorted by `since`)

`id`, `run`, `session`, `machine`, `reason` (`permission`, `question`, `reply`, `stalled`), `since`, `until` (`null` if open now), and `certainty` (`reported` or `inferred`). `last_known` (`from`, `to`) is the time the machine was silent, when the item should read "last known". Two items are open at 17:00: a real question on `s5` and the synthetic stall. `n2` lasts only 13 seconds.

### `events[]` (sorted by `t`)

`id`, `name`, `t` (the design's `observed_at`), `machine`, `harness`, `harness_version`, `session`, `run`, `parent_run`, `source`, and `attrs`, with the names in design section 6. Two differences:

- `usage.recorded` is counted once per message id, then summed into one event per run per minute. `attrs["fixture.messages"]` is how many messages it covers (757 in all). Synthetic usage events are not rolled up.
- Tool events are thinned evenly within each run: 376 of 850 real calls are kept. Agent-kind and question calls are all kept. Do not derive stalls from gaps in real tool events.

`machine.resumed` has `null` session and run. The last hand-off event (`taken`) comes after the worker's `end`.

## What is synthetic

1. The `laptop` machine and session `syn-s1`: a turn ends on a question at 14:22 (inferred), the machine sleeps 14:24 to 15:04, the reply comes at 15:06, and the session ends at 15:12:40. It also holds the only `context.compacted` event, because the real window has none.
2. The worker `syn-w1` (harness `antigravity`), child of the real run `s5`: offered 16:22:55, running 16:23:00, waiting on permission 16:31:00 to 16:34:05, finished 16:41:00, taken 16:44:00. Its model and version are placeholders.
3. A failed probe on the real run `s4`: state `unknown` from 15:58:00 to 16:00:30. It replaces 150 seconds of real `idle`.
4. The subagent `syn-a1`, child of the real run `s4`: last event at 16:48:00, then `running` in silence to 17:00:00. It enters `needs_you` at 16:58, the 10 minute mark.

## Limits of the real data

- States come from transcripts, not the live registry. A turn that ends on a question mark with nothing in the background is `requires_action`, `reply`, `inferred`; the text was tested in memory only.
- `session.ended` on real runs is `inferred` from there being no later record. Transcripts do not record a session's end. The workflow agents' finish is `inferred` for the same reason.
- Real permission prompts leave no trace while open, so none appear.
- Runs that began before the window have no start event.
