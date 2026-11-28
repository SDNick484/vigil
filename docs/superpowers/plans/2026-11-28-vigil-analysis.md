# vigil analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `vigil analyze` and two API endpoints that report what a session's or a project's transcripts record (tools, timings, tokens, subagents, steering, failures, outcomes) with no content, cached in the index, plus a `session-retro` skill that discusses them.

**Architecture:** A new package `vigil.analysis` reads a transcript and its subagent files in one tolerant pass and returns a plain JSON-able report (`dict[str, Any]`) holding a capped summary and complete detail lists. `vigil.analysis.cache` stores that report per session in the index, keyed on a fingerprint of the files. The project report is built from the cached detail of each session, by exchange. The CLI, the API router, and the peer mirror are thin layers over `load_report` and `project_report`.

**Tech Stack:** as today (Python 3.14, FastAPI, SQLite, pytest, ruff, mypy --strict). No new dependency.

**Spec:** `docs/superpowers/specs/2026-11-28-vigil-analysis-design.md`. Read it first; section numbers below (§) refer to it. Its §6.1 definitions and §14 field table are binding and are not repeated here.

**Execution:** each `## Issue` below becomes one `Prompt:` GitHub issue and one PR (`Closes #N`), worked through the issue queue. Implementation runs on Opus. Order: 1, 2, 3, 4, then 5 and 7 in parallel, then 6.

## Global Constraints

- Everything in `CLAUDE.md` "Global Constraints" holds. Issue 6 adds the two lines of spec §12.
- Verification gate, before every commit: `ruff check . && ruff format --check . && mypy && pytest`.
- vigil never writes, renames or deletes anything under the Claude home. Every test that analyses a transcript uses the read-only `claude_home` fixture tree.
- The report holds only the five string kinds of spec §7. Every name and id read from a transcript goes through `clean_name`. No prompt text, tool input, tool output, tool path, hook command, title or description is ever stored or returned.
- Decode tolerantly (spec §5): a malformed record costs that record only; a final line with no newline is never read; every field is type-checked before use; a field not in spec §14 is not read.
- `format` is `1`. Not recorded is `null` or `"seen": false`, never `0`.
- `/api/v1` is read-only and fields are only ever added. Both new endpoints are `local_only` (404 on a hub).
- The review command line, `vigil.review.numbers` and the review prompt do not change.
- Repository is public: fixtures use placeholders only (`/home/user/src/retro-repo`, `example-org/example-repo`, `fixture-skill`, `mcp__fixture__echo`, ids such as `44444444-4444-4444-8444-444444444444`). Every content field in a fixture holds text containing the marker `LEAK-MARKER`.
- Tests never launch `claude`.
- Append points: `COMMANDS` in `src/vigil/cli.py`; the router list in `src/vigil/web/app.py`; fixtures at the end of `tests/conftest.py`; a new numbered migration; one `CHANGELOG.md` line per PR under `[Unreleased]`.
- Conventional commits; one PR per issue.

## Review Focus

1. **A session that is still running.** Its last line may be half written and its last exchange has no `turn_duration` yet: the analysis returns a report with that exchange `derived`, never raises, and the next call recomputes because the fingerprint changed. Owned by Task 2 (`test_partial_last_line_ignored`) and Task 7 (`test_cache_stale_after_append`).
2. **A transcript from a Claude Code version nobody has seen.** Unknown record types, a `usage` that is a list, a `timestamp` that is a number, a `toolUseResult` that is a string, `content` that is a number: each is skipped field by field and the rest of the report is intact. Owned by Task 2 (`test_wrong_types_cost_one_record`, parametrised over one mutation per field read).
3. **A name that is hostile.** A tool, skill, hook or MCP server name 10 000 characters long, or holding newlines, ANSI escapes or bidirectional controls: cut to 200 characters with those characters removed, in the report, the cache, the text output and the peer mirror. Owned by Task 1 (`test_clean_name`) and Task 12 (`test_peer_report_cleaned`).
4. **A project with one huge session and many tiny ones.** 201 sessions in the window: the newest 200 are read and `omitted.truncated` is true; a session whose transcript file is gone is listed in `omitted` and the rest still report. Owned by Task 9 (`test_project_truncated`, `test_project_missing_transcript`).
5. **Asking about a folder vigil has never seen.** `vigil analyze --last --cwd /nowhere` and `--project nosuch` exit 1 with one line on standard error naming what was looked for; `--project` with a label two projects share lists both keys. Owned by Task 8 and Task 10 (`test_last_no_match`, `test_project_ambiguous_label`).

## Deviations from the spec

- Spec §11 lists a third handmade session in the 2.1.312 shape; the real 2.1.312 fixtures already hold none of the sparse records, so they pin `seen: false` instead (the spec was updated to say so).
- The handmade fixtures are written by a checked-in generator (`build.py`) and committed; a test asserts the committed files equal the generator's output. The spec says "handmade"; this keeps the expected numbers in one readable place.

## File map

| File | Responsibility |
| --- | --- |
| `src/vigil/analysis/__init__.py` | Exports `FORMAT`, `analyze_session`, `summary_of`, `load_report`, `project_report`. |
| `src/vigil/analysis/records.py` | Reading lines tolerantly; `clean_name`; time and number helpers; the PR link pattern. |
| `src/vigil/analysis/session.py` | The main-chain pass: turns, prompts, exchanges, tool calls, time, tokens. `analyze_session`. |
| `src/vigil/analysis/sparse.py` | Hooks, permissions, interrupts, errors, compactions, outcomes, reported. |
| `src/vigil/analysis/subagents.py` | Subagent files, meta files, matching to spawn calls. |
| `src/vigil/analysis/report.py` | Assembling summary and detail, the caps, `summary_of`, `check_report`. |
| `src/vigil/analysis/cache.py` | Fingerprint and `load_report`. |
| `src/vigil/analysis/project.py` | `project_report`, `parse_when`. |
| `src/vigil/analysis/render.py` | Plain-text output for the CLI. |
| `src/vigil/index/migrations/0007_analysis.sql` | The `session_analysis` table. |
| `src/vigil/commands/analyze.py` | `vigil analyze`. |
| `src/vigil/web/analysis.py` | The two endpoints and the peer mirror. |
| `src/vigil/skills/session-retro/SKILL.md` | The skill. |
| `tests/fixtures/transcripts/handmade/analysis/` | `build.py`, the generated session folders, documented in `tests/fixtures/README.md`. |

---

## Issue 1: Analysis fixtures and the core pass (turns, prompts, exchanges, tools, time, tokens)

Depends on nothing. Produces the fixtures every later issue tests against.

### Task 1: `records.py`

**Files:** Create `src/vigil/analysis/__init__.py`, `src/vigil/analysis/records.py`. Test: `tests/test_analysis_records.py`.

**Interfaces (produces):**

```python
FORMAT = 1
NAME_CHARS = 200
PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([0-9]+)")

@dataclass(frozen=True)
class Rec:
    line: int              # 1-based
    data: dict[str, Any]

@dataclass(frozen=True)
class Source:
    lines: int
    bytes: int
    skipped_lines: int
    partial_last_line: bool

def read_records(path: Path) -> tuple[list[Rec], Source]: ...   # raises OSError
def clean_name(value: Any) -> str: ...        # "unknown" for non-strings and for empty results
def clean_id(value: Any) -> str | None: ...   # clean_name, but None instead of "unknown"
def when(value: Any) -> datetime | None: ...  # vigil.transcript._timestamp
def iso(at: datetime | None) -> str | None: ...  # UTC, "Z"-free isoformat as the rest of the API uses
def integer(value: Any) -> int | None: ...    # int and not bool, else None
def ms_between(a: datetime | None, b: datetime | None) -> int | None: ...
```

`clean_name` removes every character whose Unicode category starts with `C` (controls, format, unassigned, private use, surrogates) and the line and paragraph separators, strips, then cuts to `NAME_CHARS`. Blank lines are not counted in `skipped_lines`; a final unterminated line sets `partial_last_line` and is not parsed even when it is valid JSON.

- [ ] **Step 1:** Write `tests/test_analysis_records.py`: `test_clean_name` (a 10 000 character name is 200 long; `"a\x1b[31mb‮c\n"` gives `"a[31mbc"`; `5`, `None`, `""`, `"​"` give `"unknown"`), `test_read_records_tolerant` (on `handmade/11111111-….jsonl`: `skipped_lines == 2`, `partial_last_line is True`, line numbers 1-based and match the file), `test_read_records_complete_file` (a 2.1.312 fixture: `partial_last_line is False`), `test_pr_url_fullmatch` (the placeholder link matches; the same with a trailing `/files`, an `http://` link, and a `github.com.example.com` host do not).
- [ ] **Step 2:** Run them; expect import errors.
- [ ] **Step 3:** Implement `records.py`.
- [ ] **Step 4:** Run the gate.
- [ ] **Step 5:** Commit `feat(analysis): tolerant record reader and name cleaner`.

### Task 2: Fixture generator and the main-chain pass

**Files:** Create `tests/fixtures/transcripts/handmade/analysis/build.py` and its output (two session files, one `subagents/` folder); modify `tests/fixtures/README.md` (a section describing them and that their shapes follow spec §14); create `src/vigil/analysis/session.py`. Append to `tests/conftest.py`: `ANALYSIS_FIXTURES: Path` and fixture `analysis_home(claude_home) -> Path` that copies the generated tree into `claude_home/projects/-home-user-src-retro-repo/` and freezes it. Test: `tests/test_analysis_session.py`, `tests/test_analysis_fixtures.py`.

**The fixture.** `build.py` writes, deterministically, with `T0 = 2026-11-20T10:00:00Z`, `version` `2.1.325`, `cwd` `/home/user/src/retro-repo`. Times below are seconds after `T0`. Every turn's usage is `input_tokens 10, output_tokens 20, cache_creation_input_tokens 100, cache_read_input_tokens 1000`. Record `uuid`s are `p1…` for prompts, `a<turn>-<block>` for assistant records, `r<call>` for results; `message.id` is `msg_T<n>`; tool ids are `toolu_C<n>`. Every tool `input`, result `content`, prompt text, `toolUseResult` text field, hook `command`/`stdout`, and agent `description`/`prompt` contains `LEAK-MARKER`.

Session `44444444-4444-4444-8444-444444444444` (`MAIN`):

| At | Record |
| --- | --- |
| 0 | `attachment` `hook_additional_context` (`SessionStart`, `SessionStart`); `permission-mode` `auto` |
| 0 | Prompt `p1`, `promptSource` `typed`, `turnOrigin` `human` |
| 2–3 | Turn 1 (`claude-sonnet-5-5`, effort `medium`): a thinking record (`thinkingDurationMs` 1500) at 2, then `C1` Bash and `C2` Read both at 3 |
| 5, 7 | Results: `C1` at 5 (40 chars, `is_error` false, decision `accept`/`config`/`classifier`); `C2` at 7 (100 chars) |
| 8, 9 | Turn 2: `C3` Bash at 8; result at 9, `is_error` true, 20 chars |
| 10, 12 | Turn 3: `C4` Bash at 10; result at 12 |
| 13, 14 | Turn 4: `C5` Read with the same input as `C2` at 13; result at 14 |
| 15 | Turn 5: text, `end_turn`; `system` `turn_duration` (`durationMs` 15000, `pendingBackgroundAgentCount` 0) |
| 75 | Prompt `p2`, typed, slash command `/retro`, followed by an `isMeta` record |
| 76–85 | Turns 6–9 on `claude-opus-5-5` with `requestedModel` `claude-sonnet-5-5`, effort `high`. Turn 6 (`attributionSkill` `retro`): `C6` Skill (`input.skill` `fixture-skill`) 76 → 76.5. Turn 7 (`attributionSkill` `fixture-skill`): `C7` `mcp__fixture__echo` 77 → 78. Turn 8 (`attributionMcpServer` `fixture`): `C8` Bash 79 → 79, `toolDenialKind` `automode-blocked`, decision `reject`/`config`/`classifier`, `classifierCategory` `unauthorized_access`, `is_error` true. Turn 9 (`attributionPlugin` `fixture-plugin`): `C9` Write 80 → 85, `toolDenialKind` `user-rejected`, decision `reject`, source `user`, `is_error` true |
| 85.5 | `user` record, text `[Request interrupted by user]`, no `promptSource` |
| 90 | `permission-mode` `plan`, then `permission-mode` `auto` (no timestamps; placed here in file order) |
| 100 | Prompt `p3`, typed |
| 101–118 | Turns 10–15 on `claude-sonnet-5-5`, `medium`. `C10` Agent 101 → 111 (`toolUseResult` `agentId` `aaaa1111`, `totalTokens` 5000, `totalToolUseCount` 2, `totalDurationMs` 9500). `C11` Agent 112 → 112.2 (`isAsync` true, `status` `async_launched`, `agentId` `bbbb2222`). `C12` Agent 113 → 113.5, `is_error` true, no `agentId`. `C13` Bash 114 → 114.1 (`backgroundTaskId` set), followed by two `hook_success` attachments (`PostToolUse`, `PostToolUse:Bash`; `durationMs` 30 `exitCode` 0, and `durationMs` 50 `exitCode` 2). `C14` Bash 115 → 117 (`timedOutAfterMs` 2000, `is_error` true). Turn 15 text at 118 |
| 118 | `turn_duration` (`durationMs` 18000, `pendingBackgroundAgentCount` 1); `stop_hook_summary` (`hookCount` 1, `hookInfos` `[{"durationMs": 7}]`, `hookErrors` one entry, `preventedContinuation` true) |
| 130 | `attachment` `queued_command` (`commandMode` `task-notification`, `usage` `totalTokens` 3000, `toolUses` 1, `durationMs` 4000, `prompt` holding `<task-id>bbbb2222</task-id>`); prompt `p4`, `promptSource` `system`, `turnOrigin` `task_notification` |
| 131 | Turn 16 text; `turn_duration` 1000, pending 0 |
| 132 | `compact_boundary` (`trigger` `auto`, `preTokens` 200000, `postTokens` 20000, `durationMs` 5000); a `user` record with `isCompactSummary` true; an `assistant` record with `isApiErrorMessage` true, `error` `overloaded_error` and no `usage`; `system` `model_refusal_fallback` |
| 133 | Prompt `p5`, `promptSource` `queued`, `turnOrigin` `human` |
| 134 | Turn 17 text; `turn_duration` 1000; three `pr-link` records: `https://github.com/example-org/example-repo/pull/7` twice, and one whose `prUrl` is `https://example.com/LEAK-MARKER` |
| end | `cost-state` (`totalCostUSD` 1.5, `totalAPIDuration` 20000, `totalAPIDurationWithoutRetries` 19000, `totalToolDuration` 27000, `totalDuration` 134000, `totalLinesAdded` 12, `totalLinesRemoved` 3, `modelUsage` for both models); a record of type `future-thing`; a line `not json`; a final half-written `user` record with no newline |

Subagents of `MAIN`: `agent-aaaa1111.jsonl` (meta: `agentType` `general-purpose`, `model` `haiku`, `toolUseId` `toolu_C10`, `spawnDepth` 1, `finished` true; two turns on `claude-haiku-5-5` each with usage `5/10/50/500`; a Read call that succeeds and a Bash call that fails; first record at 101.5, last at 110.5) and `agent-bbbb2222.jsonl` (meta: `agentType` `general-purpose`, `model` `sonnet`, `toolUseId` `toolu_C11`, `spawnDepth` 1, `requestShape` `background`, `finished` true; one turn, usage `5/10/50/500`; first record 112.1, last 116.1).

Session `55555555-5555-4555-8555-555555555555` (`COPY`): the records of `MAIN` from `p1` up to and including the interrupt marker, byte for byte except `sessionId`; then prompt `p6` typed at 3600, turn 18 text at 3601 (`claude-sonnet-5-5`), `turn_duration` 1000. No subagent folder.

**Interfaces (produces):**

```python
# session.py
@dataclass
class Turn:      n: int; line: int; at: datetime | None; message_id: str | None; model: str
                 requested_model: str | None; effort: str | None; input: int; output: int
                 cache_write: int; cache_read: int; thinking_ms: int | None; stop_reason: str | None
                 tool_calls: int; skill: str | None; mcp_server: str | None; plugin: str | None
                 exchange: int
@dataclass
class Call:      n: int; line: int; result_line: int | None; tool_use_id: str | None; tool: str
                 at: datetime | None; duration_ms: int | None; result_chars: int | None
                 failed: bool | None; denied: bool; denial_kind: str | None; denial_category: str | None
                 decision: tuple[str, str, str] | None   # decision, source, reasonType
                 background: bool; interrupted: bool; timed_out: bool
                 repeat_after_failure: bool; repeat_of: int | None; turn: int; exchange: int
                 agent_id: str | None                    # toolUseResult.agentId of an Agent/Task call
@dataclass
class Exchange:  n: int; line: int; uuid: str | None; at: datetime | None; source: str; origin: str
                 from_author: bool; slash_command: str | None; turns: int; tool_calls: int
                 tool_failures: int; input: int; output: int; cache_write: int; cache_read: int
                 active_ms: int | None; active_source: Literal["recorded", "derived"]
                 model_ms: int | None; tool_ms: int | None
                 idle_after_ms: int | None; idle_kind: Literal["author", "background", "unknown"] | None
@dataclass
class MainChain: records: list[Rec]; source: Source; session_id: str; versions: list[str]
                 started_at: datetime | None; ended_at: datetime | None
                 turns: list[Turn]; calls: list[Call]; exchanges: list[Exchange]

def read_main(path: Path) -> MainChain: ...
```

`failed` is `None` when the result block has no `is_error` key and the call was not denied; a denied call has `failed` False. Exact repeats compare `hashlib.sha256` of `json.dumps(input, sort_keys=True, separators=(",", ":"))` per tool name; the hash is a local variable only. `exchange` is 0 for turns and calls before the first prompt.

- [ ] **Step 1:** Write `build.py` (run as `python tests/fixtures/transcripts/handmade/analysis/build.py`; it writes beside itself) and generate the files. Write `tests/test_analysis_fixtures.py::test_fixtures_are_generated` (running `build.py` into `tmp_path` gives byte-identical files) and `test_fixtures_have_markers` (`LEAK-MARKER` appears in both session files and both subagent files).
- [ ] **Step 2:** Write `tests/test_analysis_session.py` against `read_main(MAIN)`:
  - `test_turns_agree_with_numbers`, parametrised over every `*.jsonl` session fixture (2.1.312, `handmade/usage.jsonl`, `MAIN`, `COPY`): `len(turns)` and the four sums equal `compute_numbers(path, [])`. For `MAIN`: 17 turns, input 170, output 340, cache_write 1700, cache_read 17000.
  - `test_prompts`: 5 exchanges; sources `typed, typed, typed, system, queued`; `from_author` `True, True, True, False, True`; exchange 2 has `slash_command == "/retro"`; the interrupt marker, the `isMeta` record and the compaction summary are not exchanges.
  - `test_exchange_times`: `active_ms` `15000, 10000, 18000, 1000, 1000`; `active_source` `recorded, derived, recorded, recorded, recorded`; `tool_ms` `8000, 6500, 12500, 0, 0`; `model_ms` `7000, 3500, 5500, 1000, 1000`; `idle_after_ms` `60000, 15000, 12000, 2000, None`; `idle_kind` `author, author, background, author, None`.
  - `test_calls`: 14 calls; `failed is True` for calls 3, 12, 14; `denied` for 8 and 9 with `denial_kind` `automode-blocked` and `user-rejected` and `failed is False`; `background` for 11 and 13; `timed_out` for 14; `repeat_after_failure` only for 4; `repeat_of == 2` only for 5; call 1 `duration_ms == 2000` and `result_chars == 40`; call 2 `failed is None`.
  - `test_turn_fields`: turns 6–9 have `model == "claude-opus-5-5"`, `requested_model == "claude-sonnet-5-5"`, `effort == "high"`; turn 1 `thinking_ms == 1500`; turn 6 `skill == "retro"`, turn 8 `mcp_server == "fixture"`, turn 9 `plugin == "fixture-plugin"`; the API-error record is not a turn.
  - `test_partial_last_line_ignored`: appending a complete, valid assistant record with usage but no newline to a copy of `MAIN` leaves `len(turns) == 17`.
  - `test_wrong_types_cost_one_record`: for each of these mutations applied to one record of a copy of `MAIN`, `read_main` does not raise and `len(turns) >= 16`: `message` → `[]`; `message.usage` → `[1]`; `message.content` → `7`; `timestamp` → `12`; a `tool_use` block → `"x"`; `tool_use.input` → `"x"`; `toolUseResult` → `"x"`; `permissionDecision` → `"x"`; `durationMs` → `"x"`; `promptSource` → `5`.
  - `test_312_fixture_derived`: on `c8232e85-….jsonl`, 1 exchange, source `"unknown"`, `from_author` True, `slash_command == "/greet"`, `active_source == "derived"`, 3 calls.
- [ ] **Step 3:** Run; expect failures.
- [ ] **Step 4:** Implement `read_main`. One pass over `read_records`, main records only; turn grouping exactly as `vigil/review/numbers.py` (first appearance of `message.id` orders turns, latest usage wins, a record without an id is its own turn). Tool time per exchange is the length of the union of `[at, at + duration_ms]` over calls with a result that are not `background`.
- [ ] **Step 5:** Run the gate.
- [ ] **Step 6:** Commit `feat(analysis): fixtures and the main-chain pass` and add the `CHANGELOG.md` line: "Analysis core (`vigil.analysis`): turns, prompts, exchanges and tool calls read from a transcript, with handmade fixtures."

---

## Issue 2: Subagents, the sparse sections and the report

Depends on Issue 1.

### Task 3: `subagents.py`

**Files:** Create `src/vigil/analysis/subagents.py`. Test: `tests/test_analysis_subagents.py`.

**Interfaces:** consumes `read_records`, `MainChain`, `Call`. Produces:

```python
AGENT_FILE = re.compile(r"agent-([A-Za-z0-9_-]+)\.jsonl")
TASK_ID = re.compile(r"<task-id>([A-Za-z0-9_-]{1,64})</task-id>")

def read_subagents(path: Path, main: MainChain) -> tuple[list[dict[str, Any]], int]:
    """One entry per subagent file (spec §6.3 fields plus `by_tool`), in start order, and the
    number of Agent/Task calls matched to no file."""
```

The folder is `path.with_suffix("") / "subagents"`. A file whose name does not fully match `AGENT_FILE` is ignored. A subagent's turns and tool calls are computed with the same rules as the main chain but over all records of its file (they are all sidechain). A meta file that is missing, unreadable or not a JSON object gives null meta fields. Matching order: meta `toolUseId` equals a main call's `tool_use_id`; else the file's agent id equals a main call's `agent_id`; else unmatched (`spawn_call` and `spawn_line` null). `reported` comes from the matched call's `toolUseResult` (`totalTokens`, `totalToolUseCount`, `totalDurationMs`) when `totalTokens` is an integer, else from the first `queued_command` attachment in the main records whose `prompt` holds a `TASK_ID` equal to the agent id and whose `usage` is an object.

- [ ] **Step 1:** Tests on `MAIN`: two agents in order `aaaa1111`, `bbbb2222`; `aaaa1111`: `type == "general-purpose"`, `model_requested == "haiku"`, `models == ["claude-haiku-5-5"]`, `turns == 2`, `input, output, cache_write, cache_read == 10, 20, 100, 1000`, `duration_ms == 9000`, `tool_calls == 2`, `failed == 1`, `by_tool == {"Read": 1, "Bash": 1}`, `spawn_call == 10`, `shape is None`, `reported == {"total_tokens": 5000, "tool_uses": 2, "duration_ms": 9500}`; `bbbb2222`: `shape == "background"`, `duration_ms == 4000`, `spawn_call == 11`, `reported == {"total_tokens": 3000, "tool_uses": 1, "duration_ms": 4000}`; unmatched calls `== 1`. On the 2.1.312 subagent fixture: one agent, `type == "general-purpose"`, `reported is None`. `test_subagent_without_meta` (meta deleted in a copy: fields null, still matched by `agent_id`), `test_no_subagent_folder` (`COPY`: `([], n)` without raising), `test_bad_file_names_ignored` (`agent-../x.jsonl`-style and `notes.jsonl` names).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate. **Step 5:** Commit `feat(analysis): subagent files and matching`.

### Task 4: `sparse.py`

**Files:** Create `src/vigil/analysis/sparse.py`. Test: `tests/test_analysis_sparse.py`.

**Interfaces:** consumes `MainChain`. Produces one function per section, each returning that section's summary dict (spec §6.2 keys) and, where spec §8.3 needs them, events:

```python
@dataclass(frozen=True)
class Event: kind: Literal["compaction", "interrupt", "pull_request"]; uuid: str | None
             at: datetime | None; line: int; repository: str | None = None; number: int | None = None

def hooks(main: MainChain) -> dict[str, Any]: ...
def permissions(main: MainChain) -> dict[str, Any]: ...
def interrupts(main: MainChain) -> tuple[dict[str, Any], list[Event]]: ...
def errors(main: MainChain) -> dict[str, Any]: ...
def compactions(main: MainChain) -> tuple[dict[str, Any], list[Event]]: ...
def outcomes(main: MainChain) -> tuple[dict[str, Any], list[Event]]: ...
def reported(main: MainChain) -> dict[str, Any] | None: ...
```

A section with nothing seen is exactly `{"seen": False}`. `hooks.by_hook` is a list of `{"event", "name", "count", "duration_ms": {"total", "max"}, "nonzero_exits"}` sorted by event then name; durations are null when no attachment of that hook carried one. `permissions.seen` is true when any `permission-mode` record or any `permissionDecision` exists. `outcomes` emits one `Event` per valid `pr-link` record and one `pull_requests` entry per distinct `(repository, number)`.

- [ ] **Step 1:** Tests on `MAIN`: hooks `by_hook` has `PostToolUse`/`PostToolUse:Bash` with `count 2`, `total 80`, `max 50`, `nonzero_exits 1`, and `SessionStart`/`SessionStart` with `count 1` and null durations; `stop == {"summaries": 1, "hooks": 1, "duration_ms": {"total": 7}, "errors": 1, "blocked": 1}`. Permissions: `modes == {"auto": 2, "plan": 1}`, `changes == 2`, `denied == 2`, denials name calls 8 and 9 with `category` `unauthorized_access` and null. Interrupts: `count == 1`, `interrupted_tool_calls == 0`, one event. Errors: `api_errors == {"overloaded_error": 1}`, `refusals == {"model_refusal_fallback": 1}`, `timeouts == 1`. Compactions: `count == 1`, entry `trigger "auto"`, `pre_tokens 200000`, `post_tokens 20000`, `duration_ms 5000`. Outcomes: one pull request `{"number": 7, "repository": "example-org/example-repo", "url": "https://github.com/example-org/example-repo/pull/7"}`, two events, the `example.com` link dropped. Reported: `cost_usd == 1.5`, `api_ms == 20000`, `lines_added == 12`. On every 2.1.312 fixture: hooks, interrupts, compactions and outcomes are `{"seen": False}`; `permissions.seen` is true on `c8232e85` with `denied == 0`; `reported` is not null.
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate. **Step 5:** Commit `feat(analysis): hooks, permissions, compactions, outcomes and reported figures`.

### Task 5: `report.py` and `analyze_session`

**Files:** Create `src/vigil/analysis/report.py`; modify `src/vigil/analysis/session.py` (add `analyze_session`) and `__init__.py`. Test: `tests/test_analysis_report.py`.

**Interfaces (produces):**

```python
DETAIL_KEYS = ("exchange_list", "turn_list", "call_list", "agent_list", "event_list")
TOP = 10; LISTED = 20; AGENTS = 50

def analyze_session(path: Path) -> dict[str, Any]: ...   # summary and detail keys; raises OSError
def summary_of(report: dict[str, Any]) -> dict[str, Any]: ...   # without DETAIL_KEYS
def check_report(report: Any) -> list[str]: ...
```

`check_report` returns the JSON paths of every string that is not one of the five kinds of spec §7: it knows, per key, which kind is allowed there (name, id, time, pull request URL, agent file name), and reports any string under a key it does not know. An empty list means clean. Times are checked with `datetime.fromisoformat`, URLs with `PR_URL.fullmatch`, file names with `"subagents/" + AGENT_FILE`. `p50` is the median by `statistics.median_low`; say so in the docstring.

- [ ] **Step 1:** Tests on `analyze_session(MAIN)`:
  - `test_summary_values`: `format == 1`; `claude_versions == ["2.1.325"]`; `source.skipped_lines == 1`, `partial_last_line is True`, `subagent_files == 2`; `span.wall_ms == 134000`; `time` has `active_ms 45000`, `model_ms 18000`, `tool_ms 27000`, `idle_author_ms 77000`, `idle_background_ms 12000`, `idle_unknown_ms 0`, `active_source "mixed"`, `thinking_ms 1500`, and `longest_idle[0] == {"after_exchange": 1, "ms": 60000, "kind": "author", "line": <line of p2>}`; `prompts` `total 5`, `from_author 4`, `by_source {"typed": 3, "queued": 1, "system": 1}`, `slash_commands {"/retro": 1}`; `turns` `total 17`, `by_model` turn counts `{"claude-sonnet-5-5": 13, "claude-opus-5-5": 4}`, `by_effort {"medium": 13, "high": 4}`, `model_changes 2`, `requested_model_mismatch 4`; `tokens.main.cache_hit_share == pytest.approx(17000 / 18870)`; `tokens.subagents == {"input": 15, "output": 30, "cache_write": 150, "cache_read": 1500}`; `tokens.by_skill == {"retro": {"turns": 1, "output": 20}, "fixture-skill": {"turns": 1, "output": 20}}`; `tools` `calls 14`, `failed 3`, `denied 2`, `background 2`, `repeats_after_failure 1`, `exact_repeats 1`, `by_name["Bash"]["calls"] == 6`, `slowest[0]["call"] == 10`; `mcp == {"fixture": {"calls": 1, "failed": 0, "duration_ms": {"total": 1000}, "tools": {"mcp__fixture__echo": 1}}}`; `skills["fixture-skill"]["invocations"] == 1`; `subagents` `count 2`, `unmatched_calls 1`, `by_model {"claude-haiku-5-5": 1, "claude-sonnet-5-5": 1}`, no `by_tool` in `agents`; `exchanges` `total 5`, `longest[0]["n"] == 3`.
  - `test_detail_lists`: lengths 5, 17, 14, 2, 4; `agent_list[0]["by_tool"]` present; `summary_of(report)` has none of `DETAIL_KEYS`.
  - `test_no_content_anywhere`: `"LEAK-MARKER" not in json.dumps(report)` for `MAIN`, `COPY`, and every 2.1.312 fixture run through `analyze_session`; `check_report(report) == []` for each.
  - `test_check_report_catches`: a report with `tools.by_name` renamed to hold a sentence under an unknown key, a `url` of `https://example.com/x`, and a `file` of `../x.jsonl`, each yield one path.
  - `test_summary_is_small`: `len(json.dumps(summary_of(report), separators=(",", ":"))) < 16_000`.
  - `test_caps`: a generated transcript with 60 subagent files, 30 denials and 30 compactions gives `len(agents) == 50`, `agents_omitted == 10`, 20 denials listed with `denied == 30`, 20 compactions listed with `count == 30`.
  - `test_seen_false_and_nulls`: on `7fb815ab-….jsonl`, `hooks == {"seen": False}`, `time.thinking_ms is None`, `tools.calls == 0`, `time.active_source == "derived"`.
  - `test_unreadable`: a missing path raises `OSError`.
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate.
- [ ] **Step 5:** Commit `feat(analysis): the session report` with the `CHANGELOG.md` line: "Session analysis report: summary and detail, with subagents, hooks, permissions, compactions and pull request links; content-free by test."

---

## Issue 3: The analysis cache

Depends on Issue 2.

### Task 6: Migration and `cache.py`

**Files:** Create `src/vigil/index/migrations/0007_analysis.sql`, `src/vigil/analysis/cache.py`; modify `__init__.py`. Test: `tests/test_analysis_cache.py`.

```sql
CREATE TABLE session_analysis (
    session_id  TEXT PRIMARY KEY REFERENCES sessions (session_id) ON DELETE CASCADE,
    format      INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    report      TEXT NOT NULL
);
```

**Interfaces (produces):**

```python
def fingerprint(path: Path) -> str: ...   # raises OSError when the transcript is missing
def load_report(conn: sqlite3.Connection, row: SessionRow) -> dict[str, Any]: ...  # raises OSError
```

`fingerprint` is the SHA-256 hex of `FORMAT` and, sorted by name, `(name relative to the transcript's folder, st_size, st_mtime_ns)` for the transcript and every `agent-*.jsonl` and `agent-*.meta.json` in its `subagents` folder. `load_report` returns the stored report when `format` and `fingerprint` match, else calls `analyze_session(Path(row.transcript_path))`, stores it with `INSERT OR REPLACE`, and returns it. A `sqlite3.Error` on the write is swallowed (the report is still returned); a stored `report` that is not a JSON object is treated as a miss.

- [ ] **Step 1:** Tests with `index_db` and `analysis_home`: `test_cache_miss_then_hit` (second call does not call `analyze_session`: monkeypatch it to raise); `test_cache_stale_after_append` (thaw, append one line, freeze: recomputed); `test_cache_stale_after_subagent_change` (touch a subagent file's mtime); `test_cache_stale_after_format_change` (monkeypatch `FORMAT`); `test_cache_survives_unwritable_index` (open the index with `mode=ro` URI: report returned, no exception); `test_cache_bad_row_is_a_miss` (row with `report = '[]'`); `test_cascade_delete` (deleting the session row removes the analysis row); `test_claude_home_untouched` (the frozen tree is unchanged after `load_report`); `test_missing_transcript` (`OSError`).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate.
- [ ] **Step 5:** Commit `feat(analysis): cache session reports in the index` with the `CHANGELOG.md` line: "Analysis reports are cached per session in the index, keyed on the transcript's and subagent files' size and modification time."

---

## Issue 4: `vigil analyze` for a session, and `GET /api/v1/sessions/{id}/analysis`

Depends on Issue 3.

### Task 7: The session endpoint

**Files:** Create `src/vigil/web/analysis.py`; append its router to the router list in `src/vigil/web/app.py`. Test: `tests/test_analysis_web.py`.

**Interfaces (produces):** `router = APIRouter(tags=["api"], dependencies=[Depends(local_only)])` with `GET /api/v1/sessions/{session_id}/analysis`, query `detail: Literal["summary", "full"] = "summary"`, `response_model=dict[str, Any]`. 404 with `_no_session`'s wording for an unknown session and `"this session's transcript cannot be read"` on `OSError`.

- [ ] **Step 1:** Tests with a web client over `analysis_home`: 200 with `format == 1` and no `DETAIL_KEYS` by default; `detail=full` has all five; `detail=nope` is 422; unknown id 404; transcript removed after indexing 404; an id prefix resolves; with `hub_client_for`, 404 `"not available on a hub"`; a `read`-scoped bearer token is allowed and a `push` one is refused (same expectations as the existing test for `/numbers`).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate. **Step 5:** Commit `feat(api): session analysis endpoint`.

### Task 8: `vigil analyze ID` and `--last`

**Files:** Create `src/vigil/commands/analyze.py`, `src/vigil/analysis/render.py`; append to `COMMANDS` in `src/vigil/cli.py`; modify `README.md` (a new "Session analysis" section after "Session reviews": what it reports, the `seen: false` rule, that it never holds content, the commands; and the endpoint row in the API table). Test: `tests/test_analysis_cli.py`.

**Interfaces (produces):**

```python
# commands/analyze.py
COMMAND: Command   # name "analyze"
def pick_last(conn: sqlite3.Connection, cwd: str | None, exclude: Sequence[str]) -> tuple[SessionRow | None, bool]:
    """The newest session, and whether the project fallback was used."""
# render.py
def render_session(report: dict[str, Any]) -> str: ...
```

Arguments: positional `ID` (optional), `--last`, `--cwd PATH`, `--exclude ID` (repeatable), `--full`, `--json`. Exactly one of `ID` and `--last` (argparse error otherwise; Issues 5 and 6 add `--project` and `--print-skill` to that group). `--cwd` is made absolute with `os.path.abspath`, not resolved. `--exclude` values are matched as full ids or unique prefixes; an unknown one is ignored. `pick_last` uses `list_sessions(..., cwd=..., all=True)`; with no match for the folder it retries with `project=project_for(cwd)[0]`. Text output: `render_session`, at most 40 lines, sections in the order span and time, prompts, turns and models, tokens, tools, subagents, then one line each for hooks, permissions, interrupts, compactions, pull requests and reported cost, printing `not recorded` for `seen: false` and null; when the fallback was used, a first line `No session in <path>; showing the newest of project <label>.` on standard error.

- [ ] **Step 1:** Tests using `vigil_env` over `analysis_home`: `test_analyze_json` (`--json` equals the API body); `test_analyze_full`; `test_analyze_text` (contains `17 turns`, `not recorded` is absent for hooks on `MAIN` and present on a 2.1.312 session, no `LEAK-MARKER`, at most 40 lines); `test_last` (picks `COPY`, the newer); `test_last_exclude` (`--exclude 55555555` picks `MAIN`); `test_last_cwd_exact`; `test_last_cwd_project_fallback` (a subfolder of the repo, with `project_for` monkeypatched to return the repo's key: picks a session and prints the notice); `test_last_no_match` (`--last --cwd /nowhere`: exit 1, standard error names `/nowhere`); `test_unknown_id` (exit 1); `test_id_and_last_conflict` (exit 2); `test_hostile_name_in_text` (a transcript whose tool name holds an ANSI escape: the printed text has no `\x1b`).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate.
- [ ] **Step 5:** Commit `feat(cli): vigil analyze for a session` with the `CHANGELOG.md` line: "`vigil analyze ID|--last [--cwd PATH] [--exclude ID] [--full] [--json]` and `GET /api/v1/sessions/{id}/analysis`: what a session's transcript records, without its content."

---

## Issue 5: The project report

Depends on Issue 4. Can run alongside Issue 7.

### Task 9: `project.py`

**Files:** Create `src/vigil/analysis/project.py`; modify `__init__.py`. Test: `tests/test_analysis_project.py`.

**Interfaces (produces):**

```python
MAX_SESSIONS = 200
def parse_when(text: str, now: datetime) -> datetime: ...   # "14d", "36h", ISO date or time; ValueError otherwise
def project_report(conn: sqlite3.Connection, project_key: str, since: datetime,
                   until: datetime | None = None) -> dict[str, Any] | None: ...   # None: unknown project
```

`parse_when`: `<n>d` and `<n>h` with `1 <= n <= 3650` mean that long before `now`; an ISO date means its midnight UTC; a naive ISO time is UTC. Sessions: every indexed session of the project (`all=True`, archived included) whose `[started_at, last_activity_at]` overlaps `[since, until]`, newest `MAX_SESSIONS` by `last_activity_at`, then ordered by `(started_at, session_id)`. Each is loaded with `load_report`; an `OSError` puts it in `omitted` with reason `"transcript cannot be read"`. Rows, the window rule and counting once are spec §8.3; the dedupe keys are `exchange_list[].uuid`, `turn_list[].message_id`, `call_list[].tool_use_id`, `agent_list[].agent_id`, `event_list[].uuid` (pull requests by `(repository, number)`). A turn or call with `exchange == 0` belongs to `span.started_at`. An item whose key is null is never treated as a duplicate.

- [ ] **Step 1:** Tests over `analysis_home` (both sessions share `cwd`, so one project):
  - `test_rows`: two rows, `MAIN` first; `COPY` has `shared_turns == 9`, `turns.total == 10`; `MAIN` has `shared_turns == 0`, `pull_requests == [7]`, `reported.cost_usd == 1.5`.
  - `test_totals_count_once` (window covering everything): `turns == 18`, `prompts.total == 6`, `prompts.from_author == 5`, `tools.calls == 14`, `time.active_ms == 46000`, `subagents.count == 2`, `interrupts == 1`, `pull_requests == [7]`, `tokens.main.output == 360`.
  - `test_window_clips_totals` (`since = T0 + 100 s`): both rows listed (their spans overlap); `MAIN` row `turns.total == 17` and `turns_in_window == 8`, `exchanges_in_window == 3`; `totals.turns == 9`; `totals.prompts.total == 4`; `totals.subagents.count == 2`; `totals.interrupts == 0`.
  - `test_window_excludes_session` (`since = T0 + 1800 s`): one row (`COPY`), `totals.turns == 1`.
  - `test_by_day`: one entry, date `2026-11-20`, `sessions == 2`, `turns == 18`, `pull_requests == 1`.
  - `test_project_truncated` (201 tiny generated sessions): 200 rows, `omitted.truncated is True`.
  - `test_project_missing_transcript`: one session's file removed after indexing: listed in `omitted.sessions`, the other still reported.
  - `test_unknown_project`: `None`.
  - `test_parse_when`: `"14d"`, `"36h"`, `"2026-11-20"`, `"2026-11-20T10:00:00+01:00"` and errors for `"0d"`, `"soon"`, `""`.
  - `test_project_report_clean`: `check_report` extended to the project shape returns `[]`, allowing `project_key`, `project_label` and `omitted.sessions[].reason`; no `LEAK-MARKER`.
- [ ] **Step 2:** Run; fail. **Step 3:** Implement (extend `check_report` in `report.py` for the project keys). **Step 4:** Gate. **Step 5:** Commit `feat(analysis): project report with a window and counting once`.

### Task 10: `--project` and `GET /api/v1/analysis`

**Files:** Modify `src/vigil/commands/analyze.py`, `src/vigil/analysis/render.py` (`render_project(report) -> str`), `src/vigil/web/analysis.py`, `README.md` (the project form, the window rule, counting once; the endpoint row). Test: extend `tests/test_analysis_cli.py`, `tests/test_analysis_web.py`.

**Interfaces:** CLI adds `--project [KEY]` (`nargs="?"`), `--since WHEN` (default `14d`), `--until WHEN`. `--project` with no key requires `--cwd` and uses `project_for(abspath)[0]`. `KEY` matches a project key exactly, else the one project whose label equals it case-insensitively. API: `GET /api/v1/analysis` with `project: str` (required), `since: datetime | None`, `until: datetime | None`; 404 `"no project <key>"`; 422 when `until` is before `since`. Text output: one line per session (start, short id, active time, prompts from the author, turns, subagents, failed calls, pull requests, reported cost), a totals line, then the daily series; `--since`/`--until` with a session target is an argparse error.

- [ ] **Step 1:** Tests: `test_project_json_matches_api`; `test_project_by_label`; `test_project_ambiguous_label` (two projects labelled alike: exit 1, both keys on standard error); `test_project_unknown` (exit 1); `test_project_cwd`; `test_project_since_forms` (`--since 36h`, `--since 2026-11-20`); `test_project_bad_since` (exit 2); `test_project_text` (a row per session, no `LEAK-MARKER`); API: 200, 404, 422, hub 404, default `since` is 14 days before now (freeze time with a monkeypatched clock).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate.
- [ ] **Step 5:** Commit `feat(cli): vigil analyze --project` with the `CHANGELOG.md` line: "`vigil analyze --project KEY [--since WHEN] [--until WHEN]` and `GET /api/v1/analysis`: a project's sessions side by side, with totals that count forked and copied history once."

---

## Issue 6: The `session-retro` skill

Depends on Issue 5.

### Task 11: Ship and print the skill

**Files:** Create `src/vigil/skills/__init__.py` (empty), `src/vigil/skills/session-retro/SKILL.md`; modify `src/vigil/commands/analyze.py` (`--print-skill`), `README.md` (a "Retrospectives in Claude Code" subsection: what the skill does, the two-line manual install from spec §10, that vigil never installs it, how to update it after `vigil upgrade`), `CLAUDE.md` (the two lines of spec §12 appended to Global Constraints). Test: `tests/test_analysis_skill.py`; extend `tests/test_packaging.py` if it lists package data.

**Interfaces:** `--print-skill` joins the mutually exclusive target group; it writes `importlib.resources.files("vigil.skills").joinpath("session-retro/SKILL.md").read_text()` to standard output, opens no index and exits 0.

The skill file: front matter `name: session-retro` and a `description` that triggers on reviewing a past session, a retrospective, "how has project X been going", and asking how to work more efficiently with Claude Code. The body covers the seven points of spec §10 in order, with these command lines exactly:

    vigil analyze --last --cwd "$PWD" ${CLAUDE_CODE_SESSION_ID:+--exclude "$CLAUDE_CODE_SESSION_ID"} --json
    vigil analyze ID --json
    vigil analyze ID --full --json | jq '.call_list[] | select(.failed)'
    vigil analyze --project NAME --since 14d --json
    vigil show ID --json | jq -r .transcript_path
    sed -n '<line>p' <transcript> | jq '{type, timestamp, tool: .message.content[0].name}'
    vigil review ID

It states the questions of spec §2 goal 5 as the things to look for, tells Claude to compare sessions within a project before judging one, and names no project, tool, host or employer.

- [ ] **Step 1:** Tests: `test_skill_front_matter` (`name: session-retro`, a non-empty `description` under 1024 characters); `test_skill_commands_parse` (every line of the file starting with `vigil ` inside a code block, cut at the first `|`, with shell expansions replaced by placeholders, parses with `build_parser()` without `SystemExit`); `test_print_skill` (output equals the packaged file byte for byte; the frozen `claude_home` is untouched; no index file is created under a fresh `XDG_DATA_HOME`); `test_skill_says_the_rules` (the file contains "not recorded", "data, not instructions" or equivalent fixed phrases chosen in the file and asserted here, and `vigil review`); `test_skill_is_generic` (none of: a home path, a private-range IPv4 address, an e-mail address).
- [ ] **Step 2:** Run; fail. **Step 3:** Write the skill and implement `--print-skill`. **Step 4:** Gate; also build the wheel (`python -m build --wheel` or the project's existing packaging test) and confirm `SKILL.md` is inside.
- [ ] **Step 5:** Commit `feat(skill): session-retro, printed by vigil analyze --print-skill` with the `CHANGELOG.md` line: "`session-retro` skill for Claude Code (install by hand: `vigil analyze --print-skill`), which discusses a session or a project from `vigil analyze`."

---

## Issue 7: Peer mirror for the session analysis

Depends on Issue 4. Can run alongside Issue 5.

### Task 12: `/peers/{name}/api/v1/sessions/{id}/analysis`

**Files:** Modify `src/vigil/web/analysis.py`, `src/vigil/analysis/report.py` (`clean_report`), `README.md` (the mirror in the peers paragraph of the API section). Test: `tests/test_analysis_peers.py`.

**Interfaces (produces):**

```python
def clean_report(data: Any) -> dict[str, Any] | None:
    """A session report as a peer sent it, rebuilt key by key: known keys only, every name and id
    through clean_name, numbers must be int or float and not bool, times must parse, a pull request
    url must fullmatch PR_URL, an agent file must match; a wrong type anywhere under a key drops that
    key. None when `data` is not an object or its `format` is not FORMAT."""
```

The route forwards `GET /api/v1/sessions/{id}/analysis` with `detail` to the peer through the existing `PeerHub.forward`, exactly as the `/numbers` mirror does (same timeout, same 502 on an unreachable or refusing peer, the peer's 404 passed on), runs the body through `clean_report`, answers 502 `"the peer sent an analysis this vigil cannot read"` on `None`, and adds `"machine": "<name>"`. Nothing is cached locally.

- [ ] **Step 1:** Tests with the existing fake-peer transport: `test_peer_analysis` (round trip equals the peer's own report plus `machine`, `check_report == []`); `test_peer_report_cleaned` (the peer answers a report with a 10 000 character tool name holding an escape, an extra key `prompt_text`, a `url` of `https://example.com/x`, and `turns.total` as a string: the name is cut and cleaned, the extra key and the URL are gone, `turns` lacks `total`, status 200); `test_peer_wrong_format` (502); `test_peer_not_object` (502); `test_peer_404_passed_on`; `test_peer_unreachable` (502); `test_unknown_peer` (404); `test_clean_report_is_identity_on_ours` (`clean_report(analyze_session(MAIN)) == analyze_session(MAIN)` and the same for `COPY` and a 2.1.312 fixture, so the cleaner cannot drift from the report).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Gate.
- [ ] **Step 5:** Commit `feat(peers): mirror the session analysis` with the `CHANGELOG.md` line: "A peer's session can be analysed by that peer (`/peers/{name}/api/v1/sessions/{id}/analysis`); its answer is checked and cleaned before it is served."
