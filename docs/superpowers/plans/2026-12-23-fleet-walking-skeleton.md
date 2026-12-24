# Fleet Walking Skeleton Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One thin end-to-end slice of the fleet design: a collector on one dev machine turns Claude Code activity into content-free events, sends them to the hub through an outbox, and one live page draws them.

**Architecture:** A new package `vigil.fleet` holds the event type, one SQLite schema used by both the collector and the hub (`fleet.db`), the outbox sender, and a pure layout function. A new package `vigil.harness.claude` reads transcripts and the session registry into events. Existing modules are not moved or changed in behavior; the collector is off unless `[fleet] enabled = true`.

**Tech Stack:** Python 3.14, FastAPI, SQLite (standard library), httpx, Jinja2, one vendored ES module with SVG. No new dependency.

**Spec:** `docs/design.md` (sections 6 to 10 and 15), with `docs/adr/0003` to `0007`. This plan covers migration steps 6, 7, and 8 as a thin slice. It does not cover retention on either side, the scrubber, sleep detection, `adapter.drift` events (drift is counted but not sent), "needs you", the `observe` scope, Antigravity, or delegation. Each of those is a later issue.

## Global Constraints

- Verification gate before every commit: `ruff check . && ruff format --check . && mypy && pytest`.
- `requires-python = ">=3.14"`. No new runtime dependency.
- vigil never writes, renames, or deletes anything under the Claude home. Tests use the read-only `claude_home` fixture tree (`freeze_tree`).
- Hub mode must start and serve without `claude` or a Claude home, and never runs it.
- Ingest accepts only `push` credentials, each bound to one machine name.
- Events carry names, ids, counts, kinds, and times only: no prompt, reply, tool argument, tool result, file path, or command.
- A failed or missing probe yields the state `unknown`, never `idle`.
- The repository is public: fixtures and examples use placeholders only (`/home/user`, `example.com`, `desk`, `laptop`).
- Every pull request adds one line per change to `CHANGELOG.md` under `[Unreleased]`.
- Append points: `COMMANDS` in `src/vigil/cli.py`, the end of `tests/conftest.py`, `ROUTERS` in `src/vigil/web/app.py`, and numbered migrations that are never edited once applied.
- Conventional commit messages. Commit identity `Nick Andrade <SDNick484@users.noreply.github.com>`.
- Prose in docs and commit messages: Oxford comma, no en dashes or em dashes.
- New pages contain no inline script and send a strict content security policy.

## Review Focus

1. A transcript that shrinks or is replaced (stored offset beyond the file's size): the collector starts that file again from 0, and no event is stored twice. Test in Task 5.
2. One record larger than 1 MiB, and a last line with no newline yet: the large record is parsed, the partial line is left for the next read. Test in Task 3.
3. A machine whose clock is far ahead or behind: events are stored as sent, and the layout clamps every segment to the window and never fails. Test in Task 7.
4. A hub that answers 404 (an older hub) or 500: the sender keeps its cursor, backs off, and raises nothing into the loop. Test in Task 6.
5. An event whose attributes hold text that looks like content (an unknown key, a long string, a control character): the collector drops it and the hub refuses it. Tests in Task 1 and Task 6.

---

## File Structure

| File | Responsibility |
| --- | --- |
| `src/vigil/fleet/__init__.py` | Package marker and docstring |
| `src/vigil/fleet/events.py` | `Event`, names, the attribute allow-list, stable ids, and the wire format |
| `src/vigil/fleet/migrations/0001_fleet.sql` | Schema of `fleet.db`, the same on a collector and a hub |
| `src/vigil/fleet/store.py` | Append and read events, derive `runs`, cursors, and source offsets |
| `src/vigil/fleet/feed.py` | `FleetFeed`: wakes stream subscribers when the store changes |
| `src/vigil/fleet/outbox.py` | `EventSender`: batches to the hub, the hub's cursor, and back-off |
| `src/vigil/fleet/collector.py` | One collection pass and the loop that repeats it |
| `src/vigil/fleet/lanes.py` | The pure layout function |
| `src/vigil/harness/__init__.py`, `src/vigil/harness/claude/__init__.py` | Package markers |
| `src/vigil/harness/claude/events.py` | Transcript and subagent files to events |
| `src/vigil/harness/claude/live.py` | Registry files to state events |
| `src/vigil/web/fleet.py` | `/api/v1/lanes`, `/api/v1/fleet/cursor`, `/api/v1/stream`, and `/live` |
| `src/vigil/web/templates/live.html`, `src/vigil/web/static/fleet/live.js`, `live.css` | The live page |
| Modified: `src/vigil/index/db.py`, `paths.py`, `config.py`, `push.py`, `web/__init__.py`, `web/app.py`, `web/ingest.py`, `web/security.py`, `web/templates/base.html` | Small, named changes in the tasks below |

---

### Task 1: Event type and wire format

**Files:**
- Create: `src/vigil/fleet/__init__.py`, `src/vigil/fleet/events.py`
- Test: `tests/test_fleet_events.py`

**Interfaces:**
- Produces:

```python
SEMCONV = "genai-0.1.0"
STATES = ("running", "idle", "requires_action", "unknown")
SOURCES = frozenset({"registry", "transcript", "meta", "hook", "acp", "runner", "inferred"})
EVENT_NAMES: frozenset[str]  # the 16 names in docs/design.md section 6
ATTRS: Mapping[str, AttrKind]  # every attribute key in section 6, plus "vigil.run.kind"
type AttrValue = str | int | bool


class EventError(ValueError): ...


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    name: str
    observed_at: datetime  # aware, UTC
    machine: str
    harness: str
    harness_version: str | None
    session: str
    run: str
    parent_run: str | None
    source: str
    attrs: Mapping[str, AttrValue]


def event_id(machine: str, harness: str, source_key: str, record_key: str, name: str) -> str: ...
def clean_attrs(attrs: Mapping[str, object]) -> dict[str, AttrValue]: ...
def to_wire(event: Event) -> dict[str, Any]: ...
def parse_event(data: object, machine: str) -> Event: ...
```

- `AttrKind` is one of: `Name(max_len=120)` (a string with no control characters), `Count()` (an int from 0 to 2**53), `Flag()`, or `Choice(values)`. `vigil.state` is `Choice(STATES)`; `vigil.waiting_on` is `Choice({"permission", "question", "reply", "other"})`; `vigil.run.kind` is `Choice({"main", "subagent", "workflow", "worker"})`; `vigil.tool.kind` is `Choice({"read", "edit", "execute", "search", "fetch", "agent", "other"})`; token, duration, depth, and count keys are `Count()`; ids, model, tool, agent, and project names are `Name()`.
- `event_id` is the first 32 hex digits of SHA-256 over the five arguments joined with `\x1f`.
- `clean_attrs` (the collector's side) drops any key not in `ATTRS` and any value that fails its kind. `parse_event` (the hub's side) raises `EventError` for those, and for an unknown `source`, a `name` that does not match `^[a-z]+(\.[a-z_]+)+$`, a missing field, an `id` that is not 32 hex digits, or a string over 200 characters. A well-formed `name` that is not in `EVENT_NAMES` is accepted, so a newer machine does not break an older hub.
- Wire keys: `id`, `name`, `t` (ISO 8601 UTC), `harness`, `harness_version`, `session`, `run`, `parent_run`, `source`, `semconv`, `attrs`. `machine` is not on the wire; the hub takes it from the URL.

- [ ] **Step 1: Write the failing tests**

```python
def test_event_id_is_stable_and_depends_on_every_part():
    a = event_id("desk", "claude-code", "f1", "r1", "tool.started")
    assert a == event_id("desk", "claude-code", "f1", "r1", "tool.started")
    assert len(a) == 32 and int(a, 16) >= 0
    assert a != event_id("desk", "claude-code", "f1", "r2", "tool.started")
    assert a != event_id("laptop", "claude-code", "f1", "r1", "tool.started")


def test_clean_attrs_keeps_only_listed_keys_with_valid_values():
    kept = clean_attrs(
        {
            "gen_ai.tool.name": "Bash",
            "vigil.tool.kind": "execute",
            "gen_ai.usage.input_tokens": 12,
            "command": "rm -rf /",  # not a listed key
            "vigil.state": "sleeping",  # not a listed choice
            "gen_ai.agent.name": "x" * 121,  # too long
            "gen_ai.request.model": "a\nb",  # control character
        }
    )
    assert kept == {
        "gen_ai.tool.name": "Bash",
        "vigil.tool.kind": "execute",
        "gen_ai.usage.input_tokens": 12,
    }


def test_wire_round_trip():
    event = make_event(attrs={"gen_ai.tool.name": "Read", "vigil.tool.kind": "read"})
    assert parse_event(to_wire(event), event.machine) == event


@pytest.mark.parametrize(
    "change",
    [
        {"attrs": {"command": "ls"}},
        {"attrs": {"gen_ai.tool.name": "x" * 121}},
        {"source": "guess"},
        {"name": "Tool Started"},
        {"id": "short"},
        {"t": "yesterday"},
    ],
)
def test_parse_event_refuses(change):
    with pytest.raises(EventError):
        parse_event({**to_wire(make_event()), **change}, "desk")


def test_parse_event_accepts_an_unknown_well_formed_name():
    data = {**to_wire(make_event()), "name": "future.thing"}
    assert parse_event(data, "desk").name == "future.thing"
```

`make_event(**overrides) -> Event` is a helper added at the end of `tests/conftest.py`: machine `desk`, harness `claude-code`, version `2.1.312`, session and run `s1`, source `transcript`, name `tool.started`, time `2026-11-20T10:00:00Z`, and an id from `event_id`.

- [ ] **Step 2: Run** `pytest tests/test_fleet_events.py -q`. Expected: import error.
- [ ] **Step 3: Implement `src/vigil/fleet/events.py`** with the interface above.
- [ ] **Step 4: Run** `pytest tests/test_fleet_events.py -q`. Expected: pass.
- [ ] **Step 5: Commit** `feat(fleet): event type, attribute allow-list, and wire format`.

---

### Task 2: The store

**Files:**
- Modify: `src/vigil/index/db.py` (`connect` and `migrations` take `package: str = "vigil.index"`), `src/vigil/paths.py` (add `fleet_path()`)
- Create: `src/vigil/fleet/migrations/0001_fleet.sql`, `src/vigil/fleet/store.py`
- Test: `tests/test_fleet_store.py`

**Interfaces:**
- Consumes: `Event`, `to_wire`, `parse_event` from Task 1.
- Produces:

```python
# vigil/paths.py
def fleet_path() -> Path: ...  # data_dir() / "fleet.db"


# vigil/fleet/store.py
@dataclass(frozen=True, slots=True)
class RunRow:
    machine: str
    run: str
    session: str
    parent_run: str | None
    harness: str
    label: str | None
    kind: str
    depth: int
    model: str | None
    started_at: datetime
    ended_at: datetime | None
    last_event_at: datetime
    state: str
    waiting_on: str | None
    state_source: str
    state_at: datetime


@dataclass(frozen=True, slots=True)
class StateChange:
    machine: str
    run: str
    at: datetime
    state: str
    waiting_on: str | None
    source: str


def open_store(path: Path) -> sqlite3.Connection: ...
def epoch(conn: sqlite3.Connection) -> str: ...
def append(conn, events: Iterable[Event], *, received_at: datetime | None = None) -> int: ...
def batch_after(
    conn, seq: int, *, limit: int = 500, max_bytes: int = 262_144
) -> list[tuple[int, Event]]: ...
def last_seq(conn) -> int: ...
def get_cursor(conn, machine: str, epoch: str) -> int: ...
def set_cursor(conn, machine: str, epoch: str, seq: int) -> None: ...
def ingest(
    conn,
    machine: str,
    epoch: str,
    first_seq: int,
    events: Sequence[Event],
    *,
    received_at: datetime,
) -> int: ...
def get_source(conn, key: str) -> tuple[int, int, int] | None: ...  # size, mtime_ns, offset
def set_source(conn, key: str, size: int, mtime_ns: int, offset: int) -> None: ...
def runs_between(conn, start: datetime, end: datetime) -> list[RunRow]: ...
def state_changes(conn, start: datetime, end: datetime) -> list[StateChange]: ...
```

- Schema (`0001_fleet.sql`): `meta(key PRIMARY KEY, value)`; `events(seq INTEGER PRIMARY KEY AUTOINCREMENT, machine, id, name, observed_at, received_at, harness, harness_version, session, run, parent_run, source, semconv, attrs, UNIQUE(machine, id))` with an index on `observed_at`; `runs` with the columns of `RunRow` and `PRIMARY KEY(machine, run)`; `cursors(machine, epoch, seq, updated_at, PRIMARY KEY(machine, epoch))`; `sources(key PRIMARY KEY, size, mtime_ns, offset)`.
- `open_store` is `vigil.index.db.connect(path, package="vigil.fleet")`, then `PRAGMA cache_size = -8192`, then creates the epoch (16 random hex digits in `meta`) if absent.
- `append` inserts with `INSERT OR IGNORE`, returns how many rows were new, and updates `runs` for each new row in the same transaction:
  - `session.started`: a run with `kind` from `vigil.run.kind` (default `main`), `label` from `vigil.project`.
  - `agent.started`: a run with `label` from `gen_ai.agent.name`, `model`, `depth`, and `kind` (default `subagent`).
  - `agent.finished` and `session.ended`: set `ended_at`.
  - `session.state_changed`: set `state`, `waiting_on`, `state_source`, and `state_at` when the event is newer than `state_at`.
  - Any event for a run with no row creates one: `kind` is `main` when `run == session`, else `subagent`; state `unknown`, source `inferred`.
  - `started_at` is the earliest and `last_event_at` the latest `observed_at` seen, so order of arrival does not matter.
- `ingest` (the hub's side) calls `append`, then moves the cursor: with `acked = get_cursor(...)`, if `first_seq <= acked + 1` the cursor becomes `max(acked, first_seq + len(events) - 1)`; otherwise it stays. It returns the cursor. The cursor row is separate from the event rows by design.
- `runs_between` returns runs that overlap the window (`started_at <= end` and (`ended_at` is null or `ended_at >= start`)). `state_changes` returns the last change before `start` for each run, then every change in the window, ordered by time then `seq`.

- [ ] **Step 1: Write the failing tests**

```python
def test_append_ignores_a_repeated_event(fleet_db):
    event = make_event()
    assert append(fleet_db, [event]) == 1
    assert append(fleet_db, [event]) == 0
    assert last_seq(fleet_db) == 1


def test_epoch_is_stable_for_one_file_and_new_for_another(tmp_path):
    first = open_store(tmp_path / "a.db")
    assert epoch(first) == epoch(open_store(tmp_path / "a.db"))
    assert epoch(first) != epoch(open_store(tmp_path / "b.db"))


def test_runs_do_not_depend_on_arrival_order(fleet_db):
    started = make_event(
        name="agent.started",
        run="a1",
        parent_run="s1",
        at=T0,
        attrs={"gen_ai.agent.name": "Explore", "vigil.agent.depth": 1},
    )
    tool = make_event(name="tool.started", run="a1", parent_run="s1", at=T0 + timedelta(seconds=5))
    append(fleet_db, [tool, started])
    (row,) = [r for r in runs_between(fleet_db, T0, T0 + timedelta(hours=1)) if r.run == "a1"]
    assert (row.label, row.kind, row.depth, row.started_at) == ("Explore", "subagent", 1, T0)
    assert row.last_event_at == T0 + timedelta(seconds=5)


def test_ingest_cursor_rules(fleet_db):
    events = [make_event(record=str(i)) for i in range(5)]
    assert ingest(fleet_db, "desk", "e1", 1, events[:3], received_at=T0) == 3
    assert ingest(fleet_db, "desk", "e1", 1, events[:3], received_at=T0) == 3  # a repeat
    assert ingest(fleet_db, "desk", "e1", 7, events[3:], received_at=T0) == 3  # a gap: not moved
    assert ingest(fleet_db, "desk", "e1", 4, events[3:], received_at=T0) == 5
    assert ingest(fleet_db, "desk", "e2", 1, events[:1], received_at=T0) == 1  # a new epoch
    assert last_seq(fleet_db) == 5  # nothing stored twice


def test_batch_after_respects_limit_and_bytes(fleet_db):
    append(fleet_db, [make_event(record=str(i)) for i in range(10)])
    assert [seq for seq, _ in batch_after(fleet_db, 4, limit=3)] == [5, 6, 7]
    assert len(batch_after(fleet_db, 0, max_bytes=1)) == 1  # always at least one


def test_state_changes_include_the_last_one_before_the_window(fleet_db):
    append(
        fleet_db,
        [
            state_event("s1", T0, "running"),
            state_event(
                "s1", T0 + timedelta(minutes=30), "requires_action", waiting_on="permission"
            ),
        ],
    )
    changes = state_changes(fleet_db, T0 + timedelta(minutes=10), T0 + timedelta(hours=1))
    assert [(c.state, c.waiting_on) for c in changes] == [
        ("running", None),
        ("requires_action", "permission"),
    ]
```

Add to the end of `tests/conftest.py`: the `fleet_db` fixture (`open_store(tmp_path / "fleet.db")`, closed after), `state_event(run, at, state, *, waiting_on=None, source="registry", machine="desk")`, and `make_event` keyword arguments `at`, `record`, `run`, `parent_run`, `machine`, and `session`.

- [ ] **Step 2: Run** `pytest tests/test_fleet_store.py -q`. Expected: import error.
- [ ] **Step 3: Implement** the `package` parameter in `vigil/index/db.py` (default unchanged), `fleet_path`, the migration, and `store.py`.
- [ ] **Step 4: Run** `pytest tests/test_fleet_store.py tests/test_index_db.py -q` (use the existing index test file's real name). Expected: pass.
- [ ] **Step 5: Commit** `feat(fleet): event store with derived runs, cursors, and source offsets`.

---

### Task 3: Claude Code transcripts to events

**Files:**
- Create: `src/vigil/harness/__init__.py`, `src/vigil/harness/claude/__init__.py`, `src/vigil/harness/claude/events.py`
- Create: `tests/fixtures/fleet/claude-code/2.1.312/events.json` (golden output, written by the test's `--update` path described below)
- Test: `tests/test_harness_claude_events.py`

**Interfaces:**
- Consumes: `Event`, `event_id`, `clean_attrs` from Task 1.
- Produces:

```python
HARNESS = "claude-code"


@dataclass(frozen=True, slots=True)
class SourceFile:
    key: str  # path relative to the Claude home, the stable source identity
    path: Path
    session: str
    run: str  # the session id for a main transcript, else the agent id
    parent_run: str | None
    kind: str  # "main", "subagent", or "workflow"
    label: str | None  # meta agentType, for a subagent
    model: str | None
    depth: int
    finished: bool  # meta "finished", for a subagent


@dataclass(frozen=True, slots=True)
class Parsed:
    events: list[Event]
    offset: int
    drift: Counter[str]


def discover(claude_home: Path) -> list[SourceFile]: ...
def discover_session(claude_home: Path, project_dir: Path, session: str) -> list[SourceFile]: ...
def parse_source(source: SourceFile, offset: int, *, machine: str) -> Parsed: ...
def finish_event(source: SourceFile, *, machine: str, at: datetime) -> Event: ...
def tool_kind(name: str) -> str: ...
```

- `discover` returns main transcripts (`projects/*/*.jsonl`, skipping names that start with `.`), subagents (`projects/*/<session>/subagents/agent-*.jsonl`), and workflow agents (`.../subagents/workflows/wf_*/agent-*.jsonl`), reading each `agent-*.meta.json` beside its transcript: `agentType`, `model`, `spawnDepth` (default 1), `parentAgentId`, and `finished`. A subagent's `parent_run` is `parentAgentId` when present, else the session id. A missing or unreadable meta file gives a subagent with no label. `discover_session` returns the sources of one session (its main transcript and the agent files under `<project_dir>/<session>/subagents/`), and `discover` is built on it.
- `parse_source` reads complete lines from `offset` (a line without `\n` at the end is not consumed), with no cap on line length, and emits:

| Record | Event | Attributes |
| --- | --- | --- |
| First record of a main file at offset 0 | `session.started` | `vigil.project` (last component of the record's `cwd`), `vigil.session.origin` = `new`, `vigil.run.kind` = `main` |
| First record of a subagent file at offset 0 | `agent.started` | `gen_ai.agent.name`, `gen_ai.request.model`, `vigil.agent.depth`, `vigil.run.kind` |
| `assistant`, first time a `message.id` is seen in this read, with `usage`, and `message.model` is not `<synthetic>` | `usage.recorded` (record key: the message id) | the four token counts, mapped from Claude Code's keys |
| `assistant`, each `tool_use` block | `tool.started` (record key: the block's `id`) | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `vigil.tool.kind` |
| `user`, each `tool_result` block | `tool.finished` (record key: `tool_use_id`) | `gen_ai.tool.call.id`, `vigil.tool.status` (`cancelled` when the record has `toolDenialKind` and the allow-list has that value, else `failed` when `is_error`, else `completed`) |
| `system` with subtype `turn_duration` | `turn.finished` | `vigil.duration_ms`, `vigil.pending_background` |
| `system` with subtype `compact_boundary` | `context.compacted` | none |

- **Forks (spike A).** A forked session's file starts with copies of its source's records. An `assistant` record whose `requestSessionId` is present and differs from the file's session id is a copy: it emits nothing. Copied `user` records are not marked, so the ids of `usage.recorded`, `tool.started`, and `tool.finished` use the empty string as their source key and the message id or call id as their record key: the same call seen in two files is one event, and the store keeps the first. Every other event uses `SourceFile.key` as its source key. What remains: a copied tool result whose original file is gone is counted for the fork.
- Every event's `harness_version` is the record's `version`, `source` is `transcript`, and the time is the record's `timestamp`; a record with none takes the last timestamp seen in this read, or the file's modification time if there is none yet. The record key is the record's `uuid`, or `"@<byte offset>"` when it has none.
- A tool name starting with `mcp__` is sent as `mcp__<n>` where `<n>` is the first 8 hex digits of SHA-256 of the full name, so server names never leave the machine. Built-in names are sent as they are.
- `tool_kind`: `Read`, `NotebookRead` are `read`; `Edit`, `Write`, `NotebookEdit` are `edit`; `Bash` is `execute`; `Grep`, `Glob`, `ToolSearch` are `search`; `WebFetch`, `WebSearch` are `fetch`; `Agent`, `Task`, `Workflow` are `agent`; everything else is `other`.
- `drift` counts `unknown_record:<type>` for a record `type` outside the set the audit lists (`user`, `assistant`, `system`, `custom-title`, `attachment`, `permission-mode`, `pr-link`, `cost-state`, `summary`, `queue-operation`, `file-history-snapshot`, `declined-call`), and `bad_line` for a complete line that is not a JSON object. Drift is by name only.
- `finish_event` is `agent.finished` with source `meta` and record key `"finished"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_discover_finds_main_and_subagent_files(claude_home):
    install_fixture_transcripts(claude_home)
    sources = discover(claude_home)
    kinds = Counter(s.kind for s in sources)
    assert kinds["main"] >= 6 and kinds["subagent"] == 1
    (sub,) = [s for s in sources if s.kind == "subagent"]
    assert sub.parent_run == sub.session == "7bf4d32d-3526-48a2-9532-46c8ec375e87"
    assert not sub.key.startswith("/")


def test_parse_matches_the_golden_file(claude_home):
    install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    events = [
        to_wire(e) for s in discover(claude_home) for e in parse_source(s, 0, machine="desk").events
    ]
    assert events == json.loads(GOLDEN.read_text())


def test_events_hold_no_content(claude_home):
    install_fixture_transcripts(claude_home)
    for source in discover(claude_home):
        for event in parse_source(source, 0, machine="desk").events:
            assert set(event.attrs) <= set(ATTRS)
            assert all(len(v) <= 120 for v in event.attrs.values() if isinstance(v, str))


def test_reading_in_two_parts_gives_the_same_events(claude_home):
    install_fixture_transcripts(claude_home)
    source = max(discover(claude_home), key=lambda s: s.path.stat().st_size)
    whole = parse_source(source, 0, machine="desk")
    half = source.path.stat().st_size // 2
    # Cut the file at an arbitrary byte, read, restore, and read the rest.
    first, second = read_in_two_parts(source, half, machine="desk")
    assert {e.id for e in first + second} == {e.id for e in whole.events}


def test_a_partial_last_line_is_left_and_a_huge_line_is_read(tmp_path):
    source = handmade_source(
        tmp_path,
        lines=[
            assistant_record(uuid="u1", tool_use=("t1", "Read"), padding=1_300_000),
        ],
        tail='{"type":"user","uuid":"u2"',
    )
    parsed = parse_source(source, 0, machine="desk")
    assert [e.name for e in parsed.events] == ["session.started", "tool.started"]
    assert parsed.offset == source.path.stat().st_size - len('{"type":"user","uuid":"u2"')


def test_usage_is_counted_once_per_message_id(tmp_path):
    source = handmade_source(
        tmp_path,
        lines=[
            assistant_record(
                uuid="u1", message_id="m1", usage={"input_tokens": 5, "output_tokens": 7}
            ),
            assistant_record(
                uuid="u2", message_id="m1", usage={"input_tokens": 5, "output_tokens": 7}
            ),
        ],
    )
    usage = [
        e for e in parse_source(source, 0, machine="desk").events if e.name == "usage.recorded"
    ]
    assert len(usage) == 1 and usage[0].attrs["gen_ai.usage.output_tokens"] == 7


def test_mcp_tool_names_are_hashed(tmp_path):
    source = handmade_source(
        tmp_path,
        lines=[assistant_record(uuid="u1", tool_use=("t1", "mcp__private-server__do_thing"))],
    )
    (tool,) = [
        e for e in parse_source(source, 0, machine="desk").events if e.name == "tool.started"
    ]
    assert re.fullmatch(r"mcp__[0-9a-f]{8}", tool.attrs["gen_ai.tool.name"])


def test_a_forks_copies_emit_nothing_and_a_shared_call_has_one_id(tmp_path):
    original = handmade_source(
        tmp_path / "a",
        session="s-orig",
        lines=[
            assistant_record(
                uuid="u1",
                message_id="m1",
                tool_use=("t1", "Read"),
                usage={"input_tokens": 5, "output_tokens": 7},
            ),
            tool_result_record(uuid="u2", call_id="t1"),
        ],
    )
    fork = handmade_source(
        tmp_path / "b",
        session="s-fork",
        lines=[
            assistant_record(
                uuid="u1",
                message_id="m1",
                tool_use=("t1", "Read"),
                usage={"input_tokens": 5, "output_tokens": 7},
                request_session="s-orig",
            ),
            tool_result_record(uuid="u2", call_id="t1"),
            assistant_record(uuid="u3", message_id="m2", tool_use=("t2", "Grep")),
        ],
    )
    first = parse_source(original, 0, machine="desk").events
    second = parse_source(fork, 0, machine="desk").events
    assert [e.attrs.get("gen_ai.tool.call.id") for e in second if e.name == "tool.started"] == [
        "t2"
    ]
    assert not [e for e in second if e.name == "usage.recorded"]
    finished = {e.id for e in first if e.name == "tool.finished"}
    assert finished == {e.id for e in second if e.name == "tool.finished"}


def test_synthetic_messages_record_no_usage(tmp_path):
    source = handmade_source(
        tmp_path,
        lines=[
            assistant_record(
                uuid="u1",
                message_id="m1",
                model="<synthetic>",
                usage={"input_tokens": 0, "output_tokens": 0},
            )
        ],
    )
    assert not [
        e for e in parse_source(source, 0, machine="desk").events if e.name == "usage.recorded"
    ]


def test_discover_session_finds_one_sessions_files(claude_home):
    project = install_fixture_transcripts(claude_home)
    session = "7bf4d32d-3526-48a2-9532-46c8ec375e87"
    sources = discover_session(claude_home, project, session)
    assert sorted(s.kind for s in sources) == ["main", "subagent"]
    assert discover_session(claude_home, project, "no-such-session") == []


def test_unknown_record_types_are_counted_by_name(tmp_path):
    source = handmade_source(tmp_path, lines=['{"type":"brand-new","uuid":"u9"}', "not json"])
    drift = parse_source(source, 0, machine="desk").drift
    assert drift == Counter({"unknown_record:brand-new": 1, "bad_line": 1})
```

The helpers `handmade_source`, `assistant_record`, `tool_result_record`, and `read_in_two_parts` live in the test module. `install_fixture_transcripts` returns the project folder it wrote (check its real return value, and find the folder another way if it differs). The golden file is written by running the test module with the environment variable `VIGIL_UPDATE_GOLDEN=1`; the test then writes instead of comparing, and the result is reviewed by hand before it is committed.

- [ ] **Step 2: Run** `pytest tests/test_harness_claude_events.py -q`. Expected: import error.
- [ ] **Step 3: Implement** `events.py`.
- [ ] **Step 4: Write the golden file** with `VIGIL_UPDATE_GOLDEN=1 pytest tests/test_harness_claude_events.py -q -k golden`, read it, and confirm it holds no text from the fixtures beyond names and ids. Then run `python scripts/privacy_check.py` after `git add -N tests/fixtures/fleet`.
- [ ] **Step 5: Run** `pytest tests/test_harness_claude_events.py -q`. Expected: pass.
- [ ] **Step 6: Commit** `feat(harness): Claude Code transcripts to content-free events`.

---

### Task 4: Claude Code live state from the registry

**Files:**
- Create: `src/vigil/harness/claude/live.py`
- Test: `tests/test_harness_claude_live.py`

**Interfaces:**
- Consumes: `Event`, `event_id` from Task 1.
- Produces:

```python
@dataclass(frozen=True, slots=True)
class LiveRun:
    session: str
    state: str  # one of STATES
    waiting_on: str | None
    at: datetime  # statusUpdatedAt, or the file's modification time
    version: str | None
    pid: int = 0


def read_registry(
    claude_home: Path,
    *,
    alive: Callable[[int, int | None], bool] = process_alive,
    previous: Mapping[str, LiveRun] | None = None,
) -> dict[str, LiveRun] | None: ...
def state_events(
    before: Mapping[str, LiveRun] | None,
    now: Mapping[str, LiveRun] | None,
    *,
    machine: str,
    at: datetime,
) -> list[Event]: ...
def process_alive(pid: int, proc_start: int | None) -> bool: ...
```

- `read_registry` reads `<claude_home>/sessions/*.json`. It returns `None` when the folder cannot be listed, and `{}` when it is missing or empty. A file that cannot be parsed is read once more after 50 ms; if it still cannot be parsed, the run in `previous` with the same pid (the file's name) is carried over unchanged, and the file is skipped only when there is none. Torn reads are normal (spike A saw 10 in 221 state changes), and a skipped session would wrongly read as gone. A file whose process is not alive (`alive(pid, procStart)`) is skipped.
- `status` maps `busy` to `running`, `idle` to `idle`, `shell` to `idle` (the turn is over and a background shell is still running), `waiting` to `requires_action`, and anything else to `unknown`. `waitingFor` maps `permission prompt`, `sandbox request`, and `worker request` to `permission`; `input needed` to `question`; anything else to `other` (including `dialog open`, which a person causes by opening a menu); absent to `None`. Verified against Claude Code 2.1.355 in spike A, except `sandbox request` and `worker request`, which are UNVERIFIED.
- `process_alive` checks `/proc/<pid>` exists and, when `proc_start` is given, that field 22 of `/proc/<pid>/stat` equals it.
- `state_events` emits `session.state_changed` (source `registry`, record key `"<state>@<at ISO>"`) for each session that is new or whose state or `waiting_on` changed. For a session in `before` and not in `now`, it emits state `idle` with source `inferred` at `at`. When `now` is `None` (the probe failed), it emits state `unknown` with source `inferred` for every session in `before`, and nothing else.

- [ ] **Step 1: Write the failing tests**

```python
def test_waiting_maps_to_requires_action_with_a_reason(claude_home):
    write_registry(
        claude_home,
        pid=101,
        sessionId="s1",
        status="waiting",
        waitingFor="permission prompt",
        statusUpdatedAt=1_800_000_000_000,
    )
    runs = read_registry(claude_home, alive=lambda pid, start: True)
    assert (runs["s1"].state, runs["s1"].waiting_on) == ("requires_action", "permission")


def test_a_dead_process_is_not_reported(claude_home):
    write_registry(claude_home, pid=101, sessionId="s1", status="busy")
    assert read_registry(claude_home, alive=lambda pid, start: False) == {}


def test_an_unknown_status_is_unknown_not_idle(claude_home):
    write_registry(claude_home, pid=101, sessionId="s1", status="brand-new-status")
    assert read_registry(claude_home, alive=lambda pid, start: True)["s1"].state == "unknown"


def test_shell_is_idle_and_a_persons_own_dialog_is_other(claude_home):
    write_registry(claude_home, pid=101, sessionId="s1", status="shell")
    write_registry(claude_home, pid=102, sessionId="s2", status="waiting", waitingFor="dialog open")
    runs = read_registry(claude_home, alive=lambda pid, start: True)
    assert runs["s1"].state == "idle"
    assert (runs["s2"].state, runs["s2"].waiting_on) == ("requires_action", "other")


def test_a_torn_file_keeps_the_last_good_value(claude_home):
    write_registry(claude_home, pid=101, sessionId="s1", status="busy")
    good = read_registry(claude_home, alive=lambda pid, start: True)
    (claude_home / "sessions" / "101.json").write_text('{"pid": 101, "sessi')
    again = read_registry(claude_home, alive=lambda pid, start: True, previous=good)
    assert again == good
    assert read_registry(claude_home, alive=lambda pid, start: True) == {}


def test_an_unlistable_folder_is_none(tmp_path):
    blocked = tmp_path / "home"
    (blocked / "sessions").mkdir(parents=True)
    (blocked / "sessions").chmod(0)
    try:
        assert read_registry(blocked) is None
    finally:
        (blocked / "sessions").chmod(0o700)


def test_a_failed_probe_makes_known_sessions_unknown():
    before = {"s1": LiveRun("s1", "running", None, T0, "2.1.355")}
    (event,) = state_events(before, None, machine="desk", at=T0 + timedelta(seconds=5))
    assert (event.attrs["vigil.state"], event.source) == ("unknown", "inferred")


def test_only_changes_emit_events():
    a = {"s1": LiveRun("s1", "running", None, T0, None)}
    assert state_events(a, a, machine="desk", at=T0) == []
    b = {"s1": LiveRun("s1", "requires_action", "question", T0 + timedelta(seconds=1), None)}
    (event,) = state_events(a, b, machine="desk", at=T0)
    assert event.attrs == {"vigil.state": "requires_action", "vigil.waiting_on": "question"}
    assert event.id == state_events(a, b, machine="desk", at=T0 + timedelta(hours=1))[0].id
```

`write_registry` is a helper in the test module that writes `sessions/<pid>.json` in the (still writable) fixture home.

- [ ] **Step 2: Run** `pytest tests/test_harness_claude_live.py -q`. Expected: import error.
- [ ] **Step 3: Implement** `live.py`.
- [ ] **Step 4: Run** the same command. Expected: pass.
- [ ] **Step 5: Commit** `feat(harness): Claude Code registry to state events, failure means unknown`.

---

### Task 5: The collector

**Files:**
- Create: `src/vigil/fleet/collector.py`, `src/vigil/fleet/feed.py`
- Modify: `src/vigil/config.py` (add `FleetConfig(enabled: bool = False)` as `Config.fleet`, read from `[fleet]`)
- Test: `tests/test_fleet_collector.py`, plus one config test beside the existing config tests

**Interfaces:**
- Consumes: `discover`, `discover_session`, `SourceFile`, `parse_source`, `finish_event` (Task 3); `read_registry`, `state_events`, `LiveRun` (Task 4); `append`, `get_source`, `set_source`, `last_seq` (Task 2).
- Produces:

```python
# vigil/fleet/feed.py
class FleetFeed:
    def __init__(self) -> None: ...
    @property
    def cursor(self) -> int: ...
    def publish(self, cursor: int) -> None: ...  # safe to call from any thread
    async def wait(self, after: int, timeout: float) -> int | None: ...  # None on timeout


# vigil/fleet/collector.py
@dataclass(frozen=True, slots=True)
class CollectStats:
    files_read: int
    events_new: int
    drift: Counter[str]


def collect_files(
    conn: sqlite3.Connection,
    claude_home: Path,
    machine: str,
    sources: Sequence[SourceFile] | None = None,
) -> CollectStats: ...
def session_folders(sources: Iterable[SourceFile]) -> dict[str, Path]: ...
def live_sources(
    claude_home: Path, folders: Mapping[str, Path], sessions: Iterable[str]
) -> tuple[list[SourceFile], set[str]]: ...
def collect_live(
    conn: sqlite3.Connection,
    claude_home: Path,
    machine: str,
    before: Mapping[str, LiveRun] | None,
    *,
    at: datetime,
) -> tuple[Mapping[str, LiveRun] | None, int]: ...
async def run(
    store: Callable[[], sqlite3.Connection],
    claude_home: Path,
    machine: str,
    feed: FleetFeed,
    scanned: asyncio.Event,
    *,
    live_every: float = 0.5,
    sweep_every: float = 300.0,
) -> None: ...
```

- `collect_files` reads the given sources, or `discover(claude_home)` when `sources` is `None`. It reads every source whose size or modification time differs from `get_source`. If the stored offset is beyond the file's size, it starts again from 0. It appends the events, stores the new offset, and appends `finish_event` for a subagent whose meta says `finished`, timed at the subagent transcript's modification time (the stable id makes that idempotent, and meta files hold no times). A file that cannot be read is logged by name and skipped.
- `collect_live` reads the registry, appends `state_events(before, now, ...)`, and returns the new map and the number of new events.
- `session_folders` maps each main source's session id to its project folder. `live_sources` returns `discover_session` for each given session whose folder is known, and the set of sessions whose folder is not.
- `run` polls, because file watching is silent when the Claude home is on a Windows drive under WSL2 (spike A measured no inotify events there). It does a full sweep (`collect_files` over `discover`) at start, whenever `scanned` is set, and every `sweep_every` seconds. Every `live_every` seconds it calls `collect_live`, then `collect_files` over `live_sources` for the sessions the registry shows. A live session with no known folder causes a sweep, at most once in 5 seconds. Everything that touches files or the store runs in a thread. It passes the last registry reading to `read_registry` as `previous`, publishes `last_seq` to the feed when anything was new, and logs and continues on any exception. It stops only when cancelled.

- [ ] **Step 1: Write the failing tests**

```python
def test_a_second_pass_stores_nothing_new(fleet_db, claude_home):
    install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    first = collect_files(fleet_db, claude_home, "desk")
    assert first.events_new > 0
    assert collect_files(fleet_db, claude_home, "desk") == CollectStats(0, 0, Counter())


def test_appended_lines_are_read_from_the_stored_offset(fleet_db, claude_home):
    path = install_one_transcript(claude_home, lines=2)
    collect_files(fleet_db, claude_home, "desk")
    before = last_seq(fleet_db)
    append_tool_call(path, call_id="t9", name="Grep")
    stats = collect_files(fleet_db, claude_home, "desk")
    assert stats.files_read == 1 and last_seq(fleet_db) == before + 1


def test_a_file_that_shrank_is_read_again_without_duplicates(fleet_db, claude_home):
    path = install_one_transcript(claude_home, lines=6)
    collect_files(fleet_db, claude_home, "desk")
    before = last_seq(fleet_db)
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:3]))
    collect_files(fleet_db, claude_home, "desk")
    assert last_seq(fleet_db) == before


def test_a_finished_subagent_gets_one_finish_event(fleet_db, claude_home):
    install_fixture_transcripts(claude_home)
    collect_files(fleet_db, claude_home, "desk")
    collect_files(fleet_db, claude_home, "desk")
    finished = fleet_db.execute(
        "SELECT COUNT(*) FROM events WHERE name = 'agent.finished'"
    ).fetchone()[0]
    assert finished == 1


def test_live_sources_cover_known_sessions_and_name_unknown_ones(claude_home):
    install_fixture_transcripts(claude_home)
    folders = session_folders(discover(claude_home))
    session = "7bf4d32d-3526-48a2-9532-46c8ec375e87"
    sources, missing = live_sources(claude_home, folders, [session, "not-seen-yet"])
    assert sorted(s.kind for s in sources) == ["main", "subagent"] and missing == {"not-seen-yet"}


def test_reading_only_given_sources_leaves_the_rest(fleet_db, claude_home):
    install_fixture_transcripts(claude_home)
    one = [s for s in discover(claude_home) if s.kind == "main"][:1]
    assert collect_files(fleet_db, claude_home, "desk", one).files_read == 1
    assert collect_files(fleet_db, claude_home, "desk").files_read > 1


async def test_feed_wakes_a_waiter_and_times_out():
    feed = FleetFeed()
    assert await feed.wait(0, timeout=0.01) is None
    waiter = asyncio.create_task(feed.wait(0, timeout=1))
    await asyncio.sleep(0)
    feed.publish(3)
    assert await waiter == 3
    assert await feed.wait(2, timeout=0.01) == 3  # already past: answers at once


def test_fleet_is_off_by_default(tmp_path):
    assert load_config(write_config(tmp_path, "")).fleet.enabled is False
    assert load_config(write_config(tmp_path, "[fleet]\nenabled = true\n")).fleet.enabled is True
```

Check how the existing suite runs async tests before writing the feed test (search `tests/` for `async def test_`); follow that pattern, or drive the coroutine with `asyncio.run` inside a plain test if there is none.

- [ ] **Step 2: Run** `pytest tests/test_fleet_collector.py -q`. Expected: import error.
- [ ] **Step 3: Implement** `feed.py`, `collector.py`, and `FleetConfig`.
- [ ] **Step 4: Run** `pytest tests/test_fleet_collector.py -q` and the config tests. Expected: pass.
- [ ] **Step 5: Commit** `feat(fleet): collector passes over transcripts and the registry`.

---

### Task 6: Outbox sender and event ingest

**Files:**
- Create: `src/vigil/fleet/outbox.py`
- Modify: `src/vigil/push.py` (add `HubPusher.exchange_json`), `src/vigil/web/ingest.py` (add the route), `src/vigil/web/security.py` (`_INGEST` and `_INGEST_METHODS` gain `events: POST`), `src/vigil/web/__init__.py` (`WebState.fleet` and `WebState.feed`)
- Test: `tests/test_fleet_outbox.py`, `tests/test_fleet_ingest.py`

**Interfaces:**
- Consumes: `batch_after`, `get_cursor`, `set_cursor`, `epoch`, `ingest`, `last_seq` (Task 2); `to_wire`, `parse_event`, `EventError` (Task 1); `FleetFeed` (Task 5).
- Produces:

```python
# vigil/push.py, on HubPusher
def exchange_json(self, method: str, what: str, body: bytes) -> tuple[int, dict[str, Any]]: ...


# vigil/fleet/outbox.py
EVENTS_FORMAT = 1
MAX_BATCH_BYTES = 262_144
SEND_EVERY = 2.0
BACKOFF_START = 5.0
BACKOFF_MAX = 300.0
HUB = "hub"  # the cursor row's machine name on a collector


class EventSender:
    def __init__(
        self, pusher: HubPusher, *, clock: Callable[[], float] = time.monotonic
    ) -> None: ...
    def step(self, conn: sqlite3.Connection) -> float: ...  # seconds until the next step
    @property
    def last_error(self) -> str | None: ...


async def run_outbox(
    sender: EventSender, store: Callable[[], sqlite3.Connection], feed: FleetFeed
) -> None: ...


# vigil/web/__init__.py, on WebState
fleet: Callable[[], sqlite3.Connection] | None = None
feed: FleetFeed = field(default_factory=FleetFeed)
```

- `exchange_json` sends as `_send` does (same credentials, same-origin check, no redirects, same timeouts) but returns the status for any answer and up to 4,096 bytes of the body parsed as a JSON object (`{}` if it is not one). It raises `PushError` only when the request cannot be sent or answered. `_send` and its callers are unchanged.
- Request: `POST /ingest/{name}/events` with `{"format": 1, "epoch": "<16 hex>", "first_seq": <int>, "events": [<wire event>, ...]}`. Limits: body 524,288 bytes, 500 events. Answer 200: `{"ok": true, "acked": <int>}`. Refusals as the other ingest routes: 403 for an unknown machine, 413 for size, and 422 with `reason` naming the first problem (the whole batch is refused when any event is malformed). On a vigil that is not a hub the route answers 404, as the others do.
- An empty `events` list is valid and is how a collector asks for the hub's cursor.
- The route parses and stores in a thread, then calls `state(request).feed.publish(last_seq)`.
- `EventSender.step`: read the cursor (`get_cursor(conn, HUB, epoch(conn))`); take `batch_after(conn, cursor)`; if empty return `SEND_EVERY`; post; on 200 set the cursor to `acked` (whatever it is, lower included) and return 0.2 if more is pending, else `SEND_EVERY`; on 404 remember "the hub does not accept events yet" and return `BACKOFF_MAX`; on any other status or a `PushError`, double the back-off from `BACKOFF_START` to `BACKOFF_MAX` and return it. It never raises.
- `run_outbox` loops: `step` in a thread, then wait for the returned time or for the feed to pass the last sequence seen, whichever is first.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_fleet_ingest.py
def test_a_batch_is_stored_and_acked(hub_client_for):
    client = hub_client_for(PUSH_DESK)
    answer = client.post("/ingest/desk/events", json=batch(first_seq=1, count=3))
    assert answer.json() == {"ok": True, "acked": 3}
    assert client.post("/ingest/desk/events", json=batch(first_seq=1, count=3)).json()["acked"] == 3


def test_an_empty_batch_reports_the_cursor(hub_client_for):
    client = hub_client_for(PUSH_DESK)
    client.post("/ingest/desk/events", json=batch(first_seq=1, count=2))
    assert client.post("/ingest/desk/events", json=batch(first_seq=3, count=0)).json()["acked"] == 2


@pytest.mark.parametrize(
    "token,name,status",
    [
        (PUSH_LAPTOP, "desk", 403),
        (READ, "desk", 403),
        (FULL, "desk", 403),
        (PUSH_GHOST, "ghost", 403),
    ],
)
def test_only_the_machines_own_push_credential_may_send(hub_client_for, token, name, status):
    assert hub_client_for(token).post(f"/ingest/{name}/events", json=batch()).status_code == status


def test_content_is_refused(hub_client_for):
    body = batch(first_seq=1, count=1)
    body["events"][0]["attrs"] = {"command": "ls -la"}
    answer = hub_client_for(PUSH_DESK).post("/ingest/desk/events", json=body)
    assert answer.status_code == 422 and "attrs" in answer.json()["reason"]


def test_an_oversized_body_is_refused(hub_client_for):
    answer = hub_client_for(PUSH_DESK).post(
        "/ingest/desk/events", content=b"x" * 600_000, headers={"Content-Type": "application/json"}
    )
    assert answer.status_code == 413


def test_a_local_vigil_answers_404(web_client):
    assert web_client.post("/ingest/desk/events", json=batch()).status_code in (403, 404)


# tests/test_fleet_outbox.py
def test_events_reach_the_hub_and_the_cursor_moves(fleet_db, sender_to_hub):
    append(fleet_db, [make_event(record=str(i)) for i in range(3)])
    sender_to_hub.step(fleet_db)
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 3


def test_a_hub_that_lost_its_data_is_sent_everything_again(
    fleet_db, sender_to_hub, hub_env, hub_transport
):
    append(fleet_db, [make_event(record=str(i)) for i in range(3)])
    sender_to_hub.step(fleet_db)
    hub_transport.close_hub()
    (hub_env.data_dir / "fleet.db").unlink()
    hub_transport.restart(create_app(load_config(hub_env.config_path)))
    append(fleet_db, [make_event(record="3")])
    sender_to_hub.step(fleet_db)  # the hub answers acked 0: the cursor goes back
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 0
    sender_to_hub.step(fleet_db)
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 4


@pytest.mark.parametrize("status,wait", [(404, BACKOFF_MAX), (500, BACKOFF_START)])
def test_a_refusing_hub_keeps_the_cursor_and_backs_off(fleet_db, status, wait):
    sender = EventSender(pusher_answering(status))
    append(fleet_db, [make_event()])
    assert sender.step(fleet_db) == wait
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 0
    assert sender.last_error


def test_an_unreachable_hub_raises_nothing(fleet_db, hub_transport, sender_to_hub):
    hub_transport.down = True
    append(fleet_db, [make_event()])
    assert sender_to_hub.step(fleet_db) == BACKOFF_START
    assert sender_to_hub.step(fleet_db) == BACKOFF_START * 2
```

Add to the end of `tests/conftest.py`: `batch(first_seq=1, count=1, epoch="e" * 16)` (a request body of wire events from `make_event`), the `sender_to_hub` fixture (an `EventSender` over a `HubPusher` for machine `desk` using `hub_transport` and `PUSH_DESK`), and `pusher_answering(status)` (a `HubPusher` whose transport answers every request with that status).

- [ ] **Step 2: Run** `pytest tests/test_fleet_ingest.py tests/test_fleet_outbox.py -q`. Expected: failures.
- [ ] **Step 3: Implement** `exchange_json`, the route, the guard change, the `WebState` fields, and `outbox.py`. The hub opens its store with `web.fleet()`; Task 9 sets that factory, so for this task's tests set it in `create_app` for hub mode only: `web.fleet = functools.partial(open_store, fleet_path())`.
- [ ] **Step 4: Run** the two test files and `pytest tests -q -k "ingest or security or push"`. Expected: pass, with the existing tests unchanged.
- [ ] **Step 5: Commit** `feat(fleet): outbox sender and event ingest driven by the hub's cursor`.

---

### Task 7: The layout function

**Files:**
- Create: `src/vigil/fleet/lanes.py`
- Test: `tests/test_fleet_lanes.py`

**Interfaces:**
- Consumes: `RunRow`, `StateChange` from Task 2.
- Produces:

```python
MAX_FINISHED_CHILDREN = 8


@dataclass(frozen=True, slots=True)
class Segment:
    start: datetime
    end: datetime
    state: str  # one of STATES, or "ended"
    waiting_on: str | None
    inferred: bool


@dataclass(frozen=True, slots=True)
class Lane:
    machine: str
    run: str
    parent: str | None
    harness: str
    label: str
    kind: str
    depth: int
    row: int
    start: datetime
    end: datetime | None
    segments: tuple[Segment, ...]
    hidden_children: int


@dataclass(frozen=True, slots=True)
class Link:
    machine: str
    parent: str
    child: str
    at: datetime


@dataclass(frozen=True, slots=True)
class Layout:
    start: datetime
    end: datetime
    machines: tuple[str, ...]
    lanes: tuple[Lane, ...]
    links: tuple[Link, ...]


def layout(
    runs: Sequence[RunRow], changes: Sequence[StateChange], *, start: datetime, end: datetime
) -> Layout: ...
def to_json(result: Layout, *, cursor: int) -> dict[str, Any]: ...
```

Rules, all pure:

1. Machines in name order. Within a machine, main runs by `started_at`; each run's children directly below it, by `started_at`, to any depth. `row` counts from 0 down the whole result.
2. A lane's label is the run's `label`, else `kind`.
3. Segments for a run with state changes follow them, each lasting until the next change, the run's end, or `end`. A run with no state change is inferred: `running` from its start to its end if it has ended; otherwise `running` from its start to its `last_event_at`, then `unknown` up to `end`. A segment of zero length is dropped.
4. A segment is inferred when its source is `inferred`.
5. Every time is clamped into `[start, end]`. A segment or lane that falls wholly outside is dropped. A run whose `ended_at` is before its `started_at` is treated as ended at its start.
6. Of a parent's finished children, the newest `MAX_FINISHED_CHILDREN` are kept and the rest are counted in the parent's `hidden_children`. Children still running are always kept.
7. A link joins each kept child to its parent at the child's clamped start. A child whose parent is not in the result has no link and is placed after the machine's parented lanes.
8. `to_json` gives ISO 8601 times and plain lists, plus `cursor`.

- [ ] **Step 1: Write the failing tests**

```python
W0, W1 = T0, T0 + timedelta(hours=2)


def test_an_empty_window():
    assert layout([], [], start=W0, end=W1) == Layout(W0, W1, (), (), ())


def test_one_run_with_no_state_is_unknown_and_inferred():
    (lane,) = layout([run_row("s1")], [], start=W0, end=W1).lanes
    assert lane.segments == (Segment(W0, W1, "unknown", None, True),)


def test_children_sit_under_their_parent_with_links():
    runs = [
        run_row("s1"),
        run_row("a1", parent="s1", at=5),
        run_row("a2", parent="a1", at=9),
        run_row("s2", at=1),
    ]
    result = layout(runs, [], start=W0, end=W1)
    assert [(l.run, l.row) for l in result.lanes] == [("s1", 0), ("a1", 1), ("a2", 2), ("s2", 3)]
    assert {(k.parent, k.child) for k in result.links} == {("s1", "a1"), ("a1", "a2")}


def test_state_changes_become_segments():
    changes = [
        change("s1", 0, "running"),
        change("s1", 30, "requires_action", "permission"),
        change("s1", 33, "running", source="inferred"),
    ]
    (lane,) = layout([run_row("s1")], changes, start=W0, end=W1).lanes
    assert [(s.state, s.waiting_on, s.inferred) for s in lane.segments] == [
        ("running", None, False),
        ("requires_action", "permission", False),
        ("running", None, True),
    ]
    assert lane.segments[1].end == lane.segments[2].start == W0 + timedelta(minutes=33)


def test_forty_eight_finished_children_collapse():
    runs = [run_row("s1")] + [run_row(f"a{i}", parent="s1", at=i, ended=i + 1) for i in range(48)]
    result = layout(runs, [], start=W0, end=W1)
    (parent,) = [l for l in result.lanes if l.run == "s1"]
    assert parent.hidden_children == 40 and len(result.lanes) == 1 + MAX_FINISHED_CHILDREN


def test_eleven_live_children_are_all_kept():
    runs = [run_row("s1")] + [run_row(f"a{i}", parent="s1", at=i) for i in range(11)]
    assert len(layout(runs, [], start=W0, end=W1).lanes) == 12


def test_clocks_far_off_are_clamped_and_never_fail():
    runs = [
        run_row("past", at=-10_000, ended=-9_000),
        run_row("future", at=10_000),
        run_row("spans", at=-60, ended=600),
        run_row("backwards", at=30, ended=10),
    ]
    changes = [change("spans", -30, "running"), change("spans", 500, "idle")]
    result = layout(runs, changes, start=W0, end=W1)
    assert {l.run for l in result.lanes} == {"spans", "backwards"}
    for lane in result.lanes:
        assert all(W0 <= s.start <= s.end <= W1 for s in lane.segments)


def test_two_machines_are_separate_blocks():
    runs = [run_row("s1", machine="laptop"), run_row("s1", machine="desk")]
    result = layout(runs, [], start=W0, end=W1)
    assert result.machines == ("desk", "laptop") and [l.machine for l in result.lanes] == [
        "desk",
        "laptop",
    ]


def test_to_json_is_plain_data():
    data = to_json(layout([run_row("s1")], [], start=W0, end=W1), cursor=7)
    assert json.loads(json.dumps(data))["cursor"] == 7
```

`run_row(run, *, parent=None, at=0, ended=None, machine="desk")` and `change(run, minute, state, waiting_on=None, *, source="registry", machine="desk")` are helpers in the test module; `at`, `ended`, and `minute` are minutes after `T0`.

- [ ] **Step 2: Run** `pytest tests/test_fleet_lanes.py -q`. Expected: import error.
- [ ] **Step 3: Implement** `lanes.py`.
- [ ] **Step 4: Run** the same command. Expected: pass.
- [ ] **Step 5: Commit** `feat(fleet): pure layout of runs into lanes, segments, and links`.

---

### Task 8: API, stream, and the live page

**Files:**
- Create: `src/vigil/web/fleet.py`, `src/vigil/web/templates/live.html`, `src/vigil/web/static/fleet/live.js`, `src/vigil/web/static/fleet/live.css`
- Modify: `src/vigil/web/app.py` (append `fleet.router` to `ROUTERS`), `src/vigil/web/templates/base.html` (one nav link, `<a href="/live">Live</a>`)
- Test: `tests/test_web_fleet.py`

**Interfaces:**
- Consumes: `WebState.fleet`, `WebState.feed` (Task 6); `runs_between`, `state_changes`, `last_seq` (Task 2); `layout`, `to_json` (Task 7).
- Produces:

```python
KEEPALIVE = 15.0
LIVE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
router = APIRouter(tags=["fleet"])


async def stream_events(
    feed: FleetFeed, after: int, *, keepalive: float = KEEPALIVE
) -> AsyncIterator[bytes]: ...
```

Routes:

- `GET /api/v1/lanes?minutes=<1..1440, default 180>`: `to_json(layout(...), cursor=last_seq)` for the window ending now. When `WebState.fleet` is `None` (a collector with fleet off): 404 with `{"detail": "fleet is not enabled"}`.
- `GET /api/v1/fleet/cursor`: `{"cursor": <int>}`. The polling fallback.
- `GET /api/v1/stream`: `text/event-stream` with `Cache-Control: no-cache` and `X-Accel-Buffering: no`. `after` comes from the `Last-Event-ID` header, else the `after` query parameter, else the current cursor. `stream_events` yields `id: <cursor>\ndata: {"cursor": <cursor>}\n\n` whenever the feed passes `after`, and `: keepalive\n\n` when `keepalive` seconds pass with nothing. A slow reader gets the latest cursor, never a queue.
- `GET /live`: the page, with the `Content-Security-Policy: LIVE_CSP` header. It works in both modes.
- The three API routes are under `/api/v1/`, so the existing guard gives them to `read`, `full`, and loopback. `/live` follows the rule for pages.

The page (`live.html` does not extend `base.html`, because that template has inline script):

- Links `/static/vigil.css`, `/static/fleet/live.css`, and `<script type="module" src="/static/fleet/live.js">`. No inline script, no inline style, no external URL.
- `live.js`: fetch `/api/v1/lanes`, draw one SVG row per lane (a label, then segments on a time axis, with links as short connectors), open an `EventSource` on `/api/v1/stream`, and refetch at most every 250 ms when a message arrives. If the `EventSource` fails three times, poll `/api/v1/fleet/cursor` every 5 seconds instead. Every string from the server is set with `textContent`, never as markup.
- `live.css`: the six tokens of `docs/design.md` section 10 as custom properties, with the dark theme under `prefers-color-scheme: dark`. Each state has a distinct shape as well as a color: `running` a solid bar, `idle` a thin line, `requires_action` a solid bar with a diamond marker at its start, `unknown` a dashed line, and an inferred segment at half opacity with a dashed outline. `prefers-reduced-motion` turns off the one transition. The empty state says "No agent activity in the last 3 hours." This is a first rendering; spike C decides the final look.

- [ ] **Step 1: Write the failing tests**

```python
def test_lanes_on_a_hub_after_ingest(hub_client_for):
    hub_client_for(PUSH_DESK).post("/ingest/desk/events", json=batch(first_seq=1, count=2))
    data = hub_client_for(READ).get("/api/v1/lanes").json()
    assert data["cursor"] == 2 and data["machines"] == ["desk"] and len(data["lanes"]) == 1


def test_lanes_need_a_credential_from_outside(hub_app):
    client = TestClient(hub_app, base_url=HUB_URL, client=HUB_REMOTE_PEER)
    with client:
        assert client.get("/api/v1/lanes").status_code == 401


def test_lanes_answer_404_when_fleet_is_off(web_client):
    assert web_client.get("/api/v1/lanes").status_code == 404


@pytest.mark.parametrize("minutes", ["0", "1441", "x"])
def test_minutes_is_bounded(hub_client_for, minutes):
    assert hub_client_for(READ).get(f"/api/v1/lanes?minutes={minutes}").status_code == 422


def test_stream_yields_the_cursor_then_keepalives():
    async def collect() -> list[bytes]:
        feed = FleetFeed()
        feed.publish(4)
        out = []
        async for chunk in stream_events(feed, 0, keepalive=0.01):
            out.append(chunk)
            if len(out) == 2:
                return out
        return out

    first, second = asyncio.run(collect())
    assert first == b'id: 4\ndata: {"cursor": 4}\n\n' and second == b": keepalive\n\n"


def test_the_live_page_is_strict_and_self_contained(hub_client_for):
    page = hub_client_for(FULL).get("/live")
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == LIVE_CSP
    assert "<script>" not in page.text and "style=" not in page.text
    for asset in ("/static/fleet/live.js", "/static/fleet/live.css"):
        body = hub_client_for(FULL).get(asset).text
        assert "http://" not in body and "https://" not in body and "innerHTML" not in body


def test_the_hub_has_no_route_that_starts_or_answers_anything(hub_app):
    allowed_posts = {"/login", "/logout", "/ingest/{name}/heartbeat", "/ingest/{name}/events"}
    posts = {r.path for r in hub_app.routes if "POST" in getattr(r, "methods", ())}
    for path in posts - allowed_posts:
        with TestClient(
            hub_app,
            base_url=HUB_URL,
            client=HUB_REMOTE_PEER,
            headers={"Authorization": f"Bearer {FULL}"},
        ) as client:
            assert client.post(path.replace("{", "").replace("}", "")).status_code == 404, path
```

- [ ] **Step 2: Run** `pytest tests/test_web_fleet.py -q`. Expected: failures.
- [ ] **Step 3: Implement** the router, the template, and the two static files. Check the route list test against the real hub routes first; if an existing POST route on a hub answers something other than 404, record it in the test's allow-list with a comment saying what it is, and do not change its behavior.
- [ ] **Step 4: Run** `pytest tests/test_web_fleet.py -q`. Expected: pass.
- [ ] **Step 5: Open the page by hand.** Start a hub from the test config or a local `vigil serve` with `[fleet] enabled = true`, post a batch with `curl`, open `/live`, and confirm lanes draw and update. Take a screenshot with `firefox --headless --screenshot` for the pull request.
- [ ] **Step 6: Commit** `feat(web): lanes API, change stream, and a first live page`.

---

### Task 9: Wiring, end to end, and docs

**Files:**
- Modify: `src/vigil/web/app.py`, `CHANGELOG.md`, `README.md`, `CLAUDE.md`
- Test: `tests/test_fleet_end_to_end.py`

**Interfaces:**
- Consumes: everything above.
- Produces: in `create_app`, for a local vigil with `config.fleet.enabled`: `web.fleet = functools.partial(open_store, fleet_path())`; a `vigil-fleet-collector` task (`collector.run`, with an `asyncio.Event` that `scanned` sets after each scan); and, when `[hub]` is configured, a `vigil-fleet-outbox` task (`run_outbox` over an `EventSender` that shares `web.pusher`). Both are cancelled on shutdown, before the watcher. For a hub, `web.fleet` is always set. With fleet off, nothing new starts and no file is created.

- [ ] **Step 1: Write the failing tests**

```python
def test_claude_activity_reaches_the_hubs_lanes(
    vigil_env_with_fleet, hub_transport, hub_client_for
):
    """Fixture transcripts on a machine, one collector pass, one outbox step, then the hub's API."""
    conn = open_store(fleet_path())
    stats = collect_files(conn, vigil_env_with_fleet.claude_home, "desk")
    sender = EventSender(HubPusher(hub_client_config(), "desk", transport=hub_transport))
    while get_cursor(conn, HUB, epoch(conn)) < last_seq(conn):
        sender.step(conn)
    data = hub_client_for(READ).get("/api/v1/lanes?minutes=1440").json()
    assert stats.events_new > 0 and data["cursor"] == last_seq(conn)


def test_the_claude_home_is_never_written(vigil_env_with_fleet):
    freeze_tree(vigil_env_with_fleet.claude_home)
    with TestClient(create_app(load_config(vigil_env_with_fleet.config_path))) as client:
        assert client.get("/api/v1/lanes").status_code == 200


def test_fleet_off_creates_no_database(vigil_env):
    with TestClient(create_app(load_config(vigil_env.config_path))) as client:
        assert client.get("/").status_code == 200
    assert not fleet_path().exists()


def test_a_hub_serves_the_live_page_with_no_claude(hub_client_for, hub_env):
    assert hub_client_for(FULL).get("/live").status_code == 200
    assert hub_env.bin.calls("claude") == []
```

Add `vigil_env_with_fleet` to the end of `tests/conftest.py`: as `vigil_env`, with `[fleet] enabled = true` appended to its config and the fixture transcripts installed. Use the real name of `FakeBin`'s call-recording method in the last test.

- [ ] **Step 2: Run** `pytest tests/test_fleet_end_to_end.py -q`. Expected: failures.
- [ ] **Step 3: Implement** the wiring in `create_app`.
- [ ] **Step 4: Update the docs.**
  - `CHANGELOG.md`, under `[Unreleased]`, one line each: the event store and collector (off by default), event ingest on the hub, and the live page.
  - `README.md`: a short "Live view (experimental)" section: what it shows, `[fleet] enabled = true`, that the hub must be upgraded first, and the three new endpoints in the endpoint table.
  - `CLAUDE.md`, Global Constraints: extend the Claude home rule to every harness home; state that a hub never runs any agent binary and has no route that starts, answers, or messages an agent; state that ingest also accepts `POST /ingest/{name}/events`; and add "Fleet events (`vigil.fleet`) carry names, ids, counts, kinds, and times only: attribute keys come from one allow-list (`vigil.fleet.events.ATTRS`) and anything else is dropped on the machine and refused by the hub."
- [ ] **Step 5: Run the whole gate:** `ruff check . && ruff format --check . && mypy && pytest`. Expected: pass, apart from the seven tests that already fail on this machine for environmental reasons (three need `shellcheck`, three `install.sh` uninstall tests, and one `doctor` test under WSL2). Name any other failure.
- [ ] **Step 6: Run the privacy check:** `python scripts/privacy_check.py` and `python scripts/privacy_check.py --range origin/main..HEAD`. Expected: 0 findings.
- [ ] **Step 7: Commit** `feat(fleet): wire the collector, outbox, and live view into the service`.
