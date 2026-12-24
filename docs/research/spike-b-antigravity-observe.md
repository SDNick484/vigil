# Spike B: observing Antigravity CLI from files

Run on 2026-12-23 (local time) under WSL2, with the Antigravity home on a Windows drive (9p).
`agy` is signed in. The first run used 1.6.3. **`agy` then updated itself to 1.6.4**, and every
later run used 1.6.4. Anything marked UNVERIFIED was not confirmed.

## Verdict

**An observe adapter is worth shipping in v1.** Transcripts and presence files give reliable
history, tools, usage, subagent links, and "is it running". They cannot tell waiting from working.

**A waiting signal does exist on disk**, which the design and ADR 0014 assume it does not.
`conversation_summaries.db` has a `has_waiting_steps` column. It was set in all five waits that
were recorded with it, it cleared after each answer, and it stayed 0 while a 9 second command ran. It can be read without a write under the harness home and without a copy on disk.

| Fact | From JSONL and presence only (design today) | With the summaries database |
| --- | --- | --- |
| History, tool names, failed tools | Yes | Same |
| Usage per model response | Yes, no deduplication | Same |
| Subagent parent, type, and depth | Yes | Same |
| A process has the conversation open | Yes, for a root conversation | Same |
| Waiting on a permission or a question | **Unknown** | Yes. Which of the two is inferred from the pending tool name |
| Working or idle | **Unknown**, or inferred | Yes |
| Permission denied, as opposed to tool failed | Unknown: both are `ERROR` | Unknown |
| End of a background command | Unknown | Partly: `not_fully_idle` clears for the whole conversation |
| Exact end time of a step | No | No |

**Drift risk: medium for transcripts, high for the database.** Neither has a published schema, there
is no source to compare, and the program replaced itself during this spike. Read the database as an
optional extra, and fall back to `unknown` if the columns are missing.

**Recommendation.** Ship JSONL, presence, and subagent link files as the base. Ask the owner to allow
the summaries database as an in-memory, optional source for state. This changes the adapter rule in
section 7 of the design and point 2 of ADR 0014, so it needs approval.

## What was run

| Label | Kind | What it did |
| --- | --- | --- |
| h1 | Headless, 1.6.3 | One reply |
| h2 | Headless, accept-edits | Wrote a file, edited it, then had a shell command denied |
| h3 | Headless, accept-edits | Spawned one subagent, whose shell command was denied |
| h4 | Headless | Resumed the h1 conversation |
| h5 | Headless, auto | Ran a 10 second command in the background |
| i1 | Terminal | Stopped at the trust prompt. No conversation was made |
| i2 | Terminal, auto (the default mode) | Shell command, approved automatically |
| i3 | Terminal, accept-edits | Shell command, waited 42 seconds for approval, approved |
| i4 | Terminal, accept-edits | Approval, a 9 second command, a question, and a subagent that waited. Killed with SIGKILL during that wait |
| i5 | Terminal, accept-edits | Approval, answered with No |
| i6 | Terminal, accept-edits | A waiting subagent, used to test the prototype live |

The default interactive mode is now `auto`, and it ran a harmless shell command without asking. The
waits were therefore produced in `accept-edits` mode, not in the default mode as the task asked. The
folder was trusted with a session-only `--settings` value, so `settings.json` did not change (same
checksum before and after).

A recorder polled the transcripts every 20 ms and private copies of the databases every 300 ms, and
logged structure only.

## Evidence

### Transcripts

- One row per step, appended when the step **ends**. No partial line, rewritten prefix, duplicate
  index, or out-of-order index was seen.
- Row latency against the matching stream-json event (13 steps): median 15 ms, range -10 to 49 ms.
  The 20 ms poll is part of that. The first event of a live tool is the response row that asks for
  it, and a tool that is running or waiting has no row at all.
- `created_at` is when the step **started**, to the second. The row for the 42 second wait carries
  the time the wait began. `observed_at` for an end needs the next row's time or the file's mtime.
- A command sent to the background gets one row with status `RUNNING`. **That row is never
  updated.** Completion shows up as a `SYSTEM_MESSAGE` row with no structured link to the step.
- Tool results are typed `GENERIC` with no tool name or call id. They take the step indexes right
  after the response that asked for them. This held for every tool call in these runs, all of which
  were single calls. Several calls in one response are UNVERIFIED.
- Resuming appended to the same file and continued the index.
- `logs/chunks/transcript/00000000.jsonl` had the same content as `transcript.jsonl` in the three
  conversations compared. What happens at a second chunk, and after compaction, is UNVERIFIED.

### Waiting against working

| Moment | JSONL | `steps.status` | `has_waiting_steps` |
| --- | --- | --- | --- |
| Model responding | Nothing yet | 8 near the end, or no row | 0 |
| Approval open (i3, i4, i5) | Request row only | **9** | **1** (i3 by one snapshot) |
| Question open (i4) | Request row only | **9** | **1** |
| Approved, 9 second command running (i4) | Request row only, identical | 2 | 0 |
| Finished, failed or denied | Result row | 3, 7 | 0 |
| Subagent waiting (i4, i6) | Child request row only | 9 in the child | 1 on the child, **0 on the parent** |
| Killed with SIGKILL while waiting (i4) | Nothing | 9, stale | 1, stale |

- The hypothesis holds: `steps.status` has a waiting value, 9. The binary also contains the name
  `CORTEX_STEP_STATUS_WAITING`. The number-to-name mapping is inferred from behavior.
- `has_waiting_steps` appeared within 0.75 seconds of status 9, and cleared 0.5 to 1.0 seconds
  after the answer, with 300 ms polling. 387 copies of the database and its WAL were taken in i4, and
  all passed SQLite's quick check.
- **Always combine it with the presence lock.** A killed process leaves the flag set.
- A headless child showed status 9 for about 0.6 seconds before its automatic denial. The design's
  2 second debounce covers this.
- The parent reads `IDLE` with `not_fully_idle = 1` while a child waits. "Needs you" must look at
  children.
- Many older rows in the summaries table have an empty status. Treat empty as `unknown`.
- Privacy: this database also holds titles, previews, and message text for search. A copy on disk
  would break vigil's rule against copying transcripts. The prototype reads the bytes, applies the
  WAL in memory, and opens the result with `deserialize`. No file is written.

### Presence

- An open root conversation has `presence/<id>.lock` with a POSIX write lock. `/proc/locks` shows it,
  and its device and inode match `stat`. `F_GETLK` on a read-only descriptor agrees.
- `/proc/locks` is the better query. It opens nothing under the harness home, and it gives the PID.
- The lock went away on normal exit and on SIGKILL. The empty file stays, so **the file alone means
  nothing**.
- A subagent has no presence file. Its liveness is its root's.
- An interactive session has no conversation and no lock until the first prompt.
- The conversations made by spike D over ACP had no presence file when the folder was listed. This
  was noticed in passing and is UNVERIFIED. Spike D should confirm it.
- A lock held from Windows, or from another PID namespace, is UNVERIFIED.

### Subagents

`brain/<parent>/.system_generated/subagents/<child>.json` holds `conversationId`, `state`,
`spawnStepIndex`, `workspaceUris`, and `subagentDescriptor` (`typeName` and `role`). The folder names
the parent. It appeared before the child's first row in the run that recorded it. `state` was `ALIVE`
in every reading, including after the h3 run had exited, so it does not show completion.

The summaries table agrees (`parent_conversation_id` and `nesting_depth`). The
`conversation_parents` table was empty. Nesting deeper than one level is UNVERIFIED.

### Usage

- Each `PLANNER_RESPONSE` row has `input_tokens`, `cache_read_tokens`, `output_tokens`, and `model`.
  All 19 such rows in the first eight conversations had them. No deduplication is needed.
- The rows add up exactly to the headless `result` for h2 (17,875 input and 427 output). After a
  resume, `result` covers the **whole conversation**, so a runner must not add results together.
- A parent's `result` leaves out its children.
- `input_tokens` **excludes** cached tokens. Check this against the meaning chosen for
  `gen_ai.usage.input_tokens` before comparing harnesses.
- Thinking tokens are inside `output_tokens` and are not listed apart. There is no cache write count.

### File watching on the Windows drive

**Poll.** inotify watches were accepted on `presence/` and on each `logs/` folder, but delivered no
events in ten recorded runs, even for files that `agy` created and appended to inside the same WSL2
system. (h1 did not record whether its watches were accepted.) The same call on ext4 delivered events
at once. The cause is UNVERIFIED.

Polling is not free there: for 18 conversations, finding the files took 150 to 270 ms and `stat` took
64 to 106 ms. List `brain/` rarely, and check only live conversations often.

## Prototype

`spikes/b/agy_adapter.py` prints design section 6 events as JSON lines, with no content.

| Check | Result |
| --- | --- |
| Second parse of the fixture | 36 events, the same ids in the same order, no duplicate id |
| Second run with saved offsets | 0 events |
| Live conversation read in three steps, against one full read | Same 17 ids |
| i6 with a waiting subagent, presence only | `unknown` for parent and child |
| i6 with `--summaries` | Parent `idle`, child `requires_action` and `permission` |
| Files under the harness home after a `--summaries` read | Same listing |
| All conversations on the machine | No drift reported |
| Fixture with one made-up row added | Unknown type, status, and field, and the missing field, each counted |

Known gaps: WAL checksums are not verified, and a state
event's id uses the state and step count, so a state that recurs within one step would be dropped as a
duplicate. The collector should number state changes itself.

## Changes to consider in the design

1. Section 7 and ADR 0014: waiting is not unknowable. Decide whether to allow the summaries database.
2. Section 7: add subagent link files to the files the adapter reads.
3. Section 6: `adapter.drift` has no kind for an unknown **field**. The prototype uses
   `unknown_field`.
4. Section 6: `observed_at` for the end of a tool or turn is an estimate for this harness.
5. Section 7: `verified` will be out of date most days, because `agy` updates itself.
6. `vigil.project` is not in the transcript as a structured field. Sources are the lock holder's
   working directory, `history.jsonl` (interactive only), or the summaries database. The prototype
   leaves it out.

## Fixture

`spikes/b/fixtures/agy-1.6.4/` holds four conversations from 1.6.4: a terminal session, its subagent,
a denied command, and a background command. All text, arguments, paths, and ids are placeholders.
Step order, token counts, tool names, and times are real.

## Leftovers

- 12 conversations under `~/.gemini/antigravity-cli/` (9 started here and 3 subagents), with their
  databases, logs, history lines, and presence files. They were left because the spike may not delete
  there.
- `agy` updated itself to 1.6.4 and left the old binary beside the new one as `agy.<number>.old`.
- Scratch folders named `vigil-spike-b-*`, recorder scripts, and structure-only logs in the session
  scratch directory. Database copies and screen captures were deleted.
- Before the recorder filtered by working directory, it briefly logged structure from two spike D
  conversations. Those rows and copies were removed and are not used as evidence here.
- Every process this spike started has ended.
