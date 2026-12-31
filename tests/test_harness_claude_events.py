"""`vigil.harness.claude.events`: Claude Code transcripts to content-free fleet events."""

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FIXTURE_PROJECT_DIR, freeze_tree, install_fixture_transcripts
from vigil.fleet.events import ATTRS, Event, parse_event, to_wire
from vigil.harness import Source
from vigil.harness.claude.events import (
    HEAD,
    discover,
    discover_session,
    finish_event,
    parse_source,
    source_of,
    tool_kind,
)
from vigil.harness.records import asks

GOLDEN = Path(__file__).parent / "fixtures" / "fleet" / "claude-code" / "2.1.312" / "events.json"
SUBAGENT_SESSION = "7bf4d32d-3526-48a2-9532-46c8ec375e87"
AT = "2026-11-20T10:00:00.000Z"


def record(kind: str, uuid: str, **fields: Any) -> dict[str, Any]:
    return {
        "type": kind,
        "uuid": uuid,
        "timestamp": AT,
        "cwd": "/home/user/src/app",
        "version": "2.1.312",
        **fields,
    }


def assistant_record(
    *,
    uuid: str,
    message_id: str | None = None,
    tool_use: tuple[str, str] | None = None,
    usage: dict[str, Any] | None = None,
    model: str = "claude-placeholder",
    request_session: str | None = None,
    padding: int = 0,
) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": "x" * padding}]
    if tool_use is not None:
        call_id, name = tool_use
        content.append({"type": "tool_use", "id": call_id, "name": name, "input": {}})
    message: dict[str, Any] = {"model": model, "content": content}
    if message_id is not None:
        message["id"] = message_id
    if usage is not None:
        message["usage"] = usage
    extra = {} if request_session is None else {"requestSessionId": request_session}
    return record("assistant", uuid, message=message, **extra)


def tool_result_record(
    *, uuid: str, call_id: str, is_error: bool = False, denial: str | None = None
) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": call_id, "content": "x", "is_error": is_error}
    extra = {} if denial is None else {"toolDenialKind": denial}
    return record("user", uuid, message={"content": [block]}, **extra)


def handmade_source(
    home: Path,
    *,
    lines: Sequence[dict[str, Any] | str],
    tail: str = "",
    session: str = "s1",
) -> Source:
    """A main transcript of `lines` (and the unfinished `tail`) under the Claude home `home`."""
    project = home / "projects" / "-home-user-src-app"
    project.mkdir(parents=True, exist_ok=True)
    text = "".join(f"{x if isinstance(x, str) else json.dumps(x)}\n" for x in lines)
    (project / f"{session}.jsonl").write_text(text + tail)
    (source,) = discover_session(home, project, session)
    return source


def read_in_two_parts(source: Source, cut: int, *, machine: str) -> tuple[list[Event], list[Event]]:
    whole = source.path.read_bytes()
    source.path.write_bytes(whole[:cut])
    first = parse_source(source, 0, machine=machine)
    source.path.write_bytes(whole)
    second = parse_source(source, first.offset, machine=machine)
    return first.events, second.events


def parse(source: Source, name: str) -> list[Event]:
    return [e for e in parse_source(source, 0, machine="desk").events if e.name == name]


def test_discover_finds_main_and_subagent_files(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    sources = discover(claude_home)
    kinds = Counter(s.kind for s in sources)
    assert kinds["main"] >= 6 and kinds["subagent"] == 1
    (sub,) = [s for s in sources if s.kind == "subagent"]
    assert sub.parent_run == sub.session == SUBAGENT_SESSION
    assert sub.run == "a6baffeca9ef6541c"
    assert (sub.label, sub.model, sub.depth, sub.finished) == ("general-purpose", "haiku", 1, True)
    assert not sub.key.startswith("/")
    assert [s.key for s in sources] == sorted(s.key for s in sources)


def test_discover_reads_workflow_agents_and_their_meta(tmp_path: Path) -> None:
    session = tmp_path / "projects" / "p" / "s1" / "subagents"
    workflow = session / "workflows" / "wf_1"
    workflow.mkdir(parents=True)
    (workflow / "agent-w1.jsonl").write_text("")
    (workflow / "agent-w1.meta.json").write_text(
        json.dumps({"agentType": "worker", "spawnDepth": 2, "parentAgentId": "a1"})
    )
    (session / "agent-bare.jsonl").write_text("")
    (session / "agent-junk.jsonl").write_text("")
    (session / "agent-junk.meta.json").write_text("not json")
    (tmp_path / "projects" / "p" / ".hidden.jsonl").write_text("")
    sources = {s.run: s for s in discover(tmp_path)}
    assert set(sources) == {"w1", "bare", "junk"}
    w1 = sources["w1"]
    assert (w1.kind, w1.label, w1.depth, w1.parent_run) == ("workflow", "worker", 2, "a1")
    for name in ("bare", "junk"):
        agent = sources[name]
        assert (agent.kind, agent.label, agent.depth, agent.parent_run) == (
            "subagent",
            None,
            1,
            "s1",
        )


def test_discover_session_finds_one_sessions_files(claude_home: Path) -> None:
    project = install_fixture_transcripts(claude_home) / FIXTURE_PROJECT_DIR
    sources = discover_session(claude_home, project, SUBAGENT_SESSION)
    assert sorted(s.kind for s in sources) == ["main", "subagent"]
    assert discover_session(claude_home, project, "no-such-session") == []


def test_discover_session_leaves_out_what_it_is_told_to(
    claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = install_fixture_transcripts(claude_home) / FIXTURE_PROJECT_DIR
    main, agent = discover_session(claude_home, project, SUBAGENT_SESSION)
    touched: list[str] = []
    is_file = Path.is_file

    def record_is_file(path: Path) -> bool:
        touched.append(path.name)
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", record_is_file)
    assert discover_session(claude_home, project, SUBAGENT_SESSION, skip={agent.key}) == [main]
    assert touched == [main.path.name]
    # Only agents are left out.
    assert main in discover_session(claude_home, project, SUBAGENT_SESSION, skip={main.key})


def test_the_id_key_does_not_name_the_folder(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    sources = [s for s in discover(claude_home) if s.session == SUBAGENT_SESSION]
    (agent,) = [s for s in sources if s.kind == "subagent"]
    assert {s.id_key for s in sources} == {
        f"main/{SUBAGENT_SESSION}",
        f"agent/{SUBAGENT_SESSION}/{agent.run}",
    }


def test_parse_matches_the_golden_file(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    events = [
        to_wire(e) for s in discover(claude_home) for e in parse_source(s, 0, machine="desk").events
    ]
    if os.environ.get("VIGIL_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(events, indent=2) + "\n")
    assert events == json.loads(GOLDEN.read_text())


def test_events_hold_no_content(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    for source in discover(claude_home):
        for event in parse_source(source, 0, machine="desk").events:
            assert set(event.attrs) <= set(ATTRS)
            assert all(len(v) <= 120 for v in event.attrs.values() if isinstance(v, str))
            assert parse_event(to_wire(event), "desk") == event


def test_every_real_session_starts_once_with_its_project(claude_home: Path) -> None:
    project = install_fixture_transcripts(claude_home) / FIXTURE_PROJECT_DIR
    for path in project.glob("*.jsonl"):
        main, *_ = discover_session(claude_home, project, path.stem)
        (started,) = parse(main, "session.started")
        assert started.attrs == {
            "vigil.project": "fixture-repo",
            "vigil.session.origin": "new",
            "vigil.run.kind": "main",
        }
        assert started.harness_version == "2.1.312"


def test_a_subagent_starts_with_its_meta(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    (sub,) = [s for s in discover(claude_home) if s.kind == "subagent"]
    (started,) = parse(sub, "agent.started")
    assert started.attrs == {
        "gen_ai.agent.name": "general-purpose",
        "gen_ai.request.model": "haiku",
        "vigil.agent.depth": 1,
        "vigil.run.kind": "subagent",
    }
    assert (started.run, started.parent_run) == (sub.run, SUBAGENT_SESSION)


def test_reading_in_two_parts_gives_the_same_events(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    source = max(discover(claude_home), key=lambda s: s.path.stat().st_size)
    whole = parse_source(source, 0, machine="desk")
    half = source.path.stat().st_size // 2
    # Cut the file at an arbitrary byte, read, restore, and read the rest.
    first, second = read_in_two_parts(source, half, machine="desk")
    assert {e.id for e in first + second} == {e.id for e in whole.events}


def cut_after(source: Source, lines: int) -> int:
    return len(b"".join(source.path.read_bytes().splitlines(keepends=True)[:lines]))


STATE_RECORDS: list[dict[str, Any]] = [
    {"type": "mode", "sessionId": "s1", "timestamp": "2026-11-20T09:00:00.000Z"},
    {"type": "custom-title", "sessionId": "s1"},
]


@pytest.mark.parametrize("cut_after_lines", [0, 1, 2])
def test_a_session_starts_once_wherever_the_first_read_ends(
    tmp_path: Path, cut_after_lines: int
) -> None:
    lines = [
        *STATE_RECORDS,
        record("user", "u1", message={"content": "hi"}),
        assistant_record(uuid="u2", message_id="m1", tool_use=("t1", "Read")),
    ]
    source = handmade_source(tmp_path, lines=lines)
    whole = parse_source(source, 0, machine="desk").events
    first, second = read_in_two_parts(source, cut_after(source, cut_after_lines), machine="desk")
    assert first == []  # nothing is consumed before the `cwd` record
    assert [e.id for e in second] == [e.id for e in whole]
    assert second[0].name == "session.started"
    assert second[0].attrs == whole[0].attrs
    assert second[0].attrs["vigil.project"] == "app"


def test_a_short_file_with_no_cwd_is_left_until_one_arrives(tmp_path: Path) -> None:
    source = handmade_source(tmp_path, lines=STATE_RECORDS)
    waiting = parse_source(source, 0, machine="desk")
    assert (waiting.events, waiting.offset, waiting.drift) == ([], 0, Counter())
    with source.path.open("a") as handle:
        handle.write(json.dumps(assistant_record(uuid="u1", tool_use=("t1", "Read"))) + "\n")
    parsed = parse_source(source, waiting.offset, machine="desk")
    assert [e.name for e in parsed.events] == ["session.started", "tool.started"]
    assert parsed.events[0].attrs["vigil.project"] == "app"
    assert parsed.offset == source.path.stat().st_size


@pytest.mark.parametrize("cut_after_lines", [1, HEAD - 1, HEAD])
def test_a_long_file_with_no_cwd_starts_from_its_first_record(
    tmp_path: Path, cut_after_lines: int
) -> None:
    source = handmade_source(tmp_path, lines=STATE_RECORDS[:1] + STATE_RECORDS[1:] * HEAD)
    parsed = parse_source(source, 0, machine="desk")
    (started,) = parsed.events
    assert started.name == "session.started"
    assert started.observed_at == datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    assert started.attrs == {"vigil.session.origin": "new", "vigil.run.kind": "main"}
    assert parsed.offset == source.path.stat().st_size
    first, second = read_in_two_parts(source, cut_after(source, cut_after_lines), machine="desk")
    assert first + second == [started]


@pytest.mark.parametrize(("state_lines", "project"), [(HEAD - 1, "app"), (HEAD, None)])
def test_only_the_head_is_searched_for_a_cwd(
    tmp_path: Path, state_lines: int, project: str | None
) -> None:
    lines = [*STATE_RECORDS[:1] * state_lines, record("user", "u1", message={"content": "hi"})]
    source = handmade_source(tmp_path, lines=lines)
    (started,) = parse(source, "session.started")
    assert started.attrs.get("vigil.project") == project


def test_the_real_fixtures_hold_no_unknown_record_types(claude_home: Path) -> None:
    project = install_fixture_transcripts(claude_home) / FIXTURE_PROJECT_DIR
    drift: Counter[str] = Counter()
    for source in discover(claude_home):
        if source.path.is_relative_to(project):
            drift += parse_source(source, 0, machine="desk").drift
    assert drift == Counter()


def test_a_partial_last_line_is_left_and_a_huge_line_is_read(tmp_path: Path) -> None:
    source = handmade_source(
        tmp_path,
        lines=[assistant_record(uuid="u1", tool_use=("t1", "Read"), padding=1_300_000)],
        tail='{"type":"user","uuid":"u2"',
    )
    parsed = parse_source(source, 0, machine="desk")
    assert [e.name for e in parsed.events] == ["session.started", "tool.started"]
    assert parsed.offset == source.path.stat().st_size - len('{"type":"user","uuid":"u2"')


def test_usage_is_counted_once_per_message_id(tmp_path: Path) -> None:
    usage_keys = {
        "input_tokens": 5,
        "output_tokens": 7,
        "cache_read_input_tokens": 11,
        "cache_creation_input_tokens": 13,
    }
    source = handmade_source(
        tmp_path,
        lines=[
            assistant_record(uuid="u1", message_id="m1", usage=usage_keys),
            assistant_record(uuid="u2", message_id="m1", usage=usage_keys),
        ],
    )
    (usage,) = parse(source, "usage.recorded")
    assert usage.attrs == {
        "gen_ai.usage.input_tokens": 5,
        "gen_ai.usage.output_tokens": 7,
        "gen_ai.usage.cache_read.input_tokens": 11,
        "gen_ai.usage.cache_write.input_tokens": 13,
    }


def test_synthetic_messages_record_no_usage(tmp_path: Path) -> None:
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
    assert not parse(source, "usage.recorded")


@pytest.mark.parametrize(
    ("is_error", "denial", "status"),
    [
        (False, None, "completed"),
        (True, None, "failed"),
        (True, "user-rejected", "cancelled"),
    ],
)
def test_tool_status(tmp_path: Path, is_error: bool, denial: str | None, status: str) -> None:
    source = handmade_source(
        tmp_path,
        lines=[tool_result_record(uuid="u1", call_id="t1", is_error=is_error, denial=denial)],
    )
    (finished,) = parse(source, "tool.finished")
    assert finished.attrs == {"gen_ai.tool.call.id": "t1", "vigil.tool.status": status}


def test_turns_and_compactions(tmp_path: Path) -> None:
    source = handmade_source(
        tmp_path,
        lines=[
            record(
                "system",
                "y1",
                subtype="turn_duration",
                durationMs=1500,
                pendingBackgroundAgentCount=2,
            ),
            record("system", "y2", subtype="compact_boundary"),
        ],
    )
    (turn,) = parse(source, "turn.finished")
    assert turn.attrs == {"vigil.duration_ms": 1500, "vigil.pending_background": 2}
    (compacted,) = parse(source, "context.compacted")
    assert compacted.attrs == {}
    assert compacted.observed_at == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    assert (compacted.source, compacted.harness) == ("transcript", "claude-code")


SAYS = "Which of the two do you want?"


def says(text: str, uuid: str = "a1", **fields: Any) -> dict[str, Any]:
    message = {"id": uuid, "model": "m", "content": [{"type": "text", "text": text}]}
    return record("assistant", uuid, message=message, **fields)


def turn_end(uuid: str = "y1") -> dict[str, Any]:
    return record("system", uuid, subtype="turn_duration", durationMs=1)


def user_says(text: str, **fields: Any) -> dict[str, Any]:
    return record("user", "u1", message={"content": text}, **fields)


@pytest.mark.parametrize(
    ("text", "question"),
    [
        (SAYS, True),
        ("Both work.\n\n**Shall I go on?**\n", True),
        ("All is done (or is it?)", True),
        ("\u3069\u3061\u3089\uff1f", True),
        ("Done. Was it hard? No.", False),
        ("Which one?\n\n1. This\n2. That", False),  # missed, and known to be
        ('The test is named "does it work?"', False),
        ("Done.", False),
        ("", False),
    ],
)
def test_what_looks_like_a_question(text: str, question: bool) -> None:
    assert asks(text) is question


@pytest.mark.parametrize(
    ("lines", "asking"),
    [
        ([says(SAYS)], True),
        ([says("Done.")], False),
        ([says(SAYS), says("Done.", "a2")], False),
        ([record("assistant", "a1", message={"content": SAYS})], True),
        # A turn that an error, a call, or the person had the last word in asks nothing.
        ([says(SAYS), user_says("The first.")], False),
        ([says(SAYS), assistant_record(uuid="a2", tool_use=("t1", "Read"))], False),
        ([says(SAYS), tool_result_record(uuid="u1", call_id="t1")], False),
        # These are no word of either.
        ([says(SAYS), user_says("a reminder", isMeta=True)], True),
        ([says(SAYS), says("Done.", "a2", isSidechain=True)], True),
        ([says(SAYS), says("  ", "a2")], True),
        ([], None),
    ],
)
def test_whether_a_turn_ended_with_a_question(
    tmp_path: Path, lines: list[dict[str, Any]], asking: bool | None
) -> None:
    (turn,) = parse(handmade_source(tmp_path, lines=[*lines, turn_end()]), "turn.finished")
    assert turn.attrs.get("vigil.turn.asks") is asking


@pytest.mark.parametrize("between", [0, 3000])
def test_a_question_is_found_when_the_end_of_the_turn_is_read_later(
    tmp_path: Path, between: int
) -> None:
    """The message was read in the pass before, and is held nowhere."""
    fillers = [record("attachment", f"f{number}", text="x" * 100) for number in range(between)]
    source = handmade_source(tmp_path, lines=[says("Done.", "a0"), says(SAYS), *fillers])
    offset = parse_source(source, 0, machine="desk").offset
    assert offset == source.path.stat().st_size
    with source.path.open("a") as handle:
        handle.write(json.dumps(turn_end()) + "\n")
    later = parse_source(source, offset, machine="desk")
    (turn,) = [event for event in later.events if event.name == "turn.finished"]
    assert turn.attrs["vigil.turn.asks"] is True
    # However it is read, the event is the same.
    whole = parse_source(source, 0, machine="desk")
    assert turn in whole.events


def test_only_that_it_is_a_question_leaves_the_transcript(tmp_path: Path) -> None:
    source = handmade_source(tmp_path, lines=[says(SAYS), turn_end()])
    events = parse_source(source, 0, machine="desk").events
    (turn,) = [event for event in events if event.name == "turn.finished"]
    assert turn.attrs == {"vigil.duration_ms": 1, "vigil.turn.asks": True}
    assert "Which" not in json.dumps([to_wire(event) for event in events])


def test_a_record_without_a_time_or_uuid(tmp_path: Path) -> None:
    bare = {"type": "system", "subtype": "compact_boundary"}
    opening = record("user", "u0", message={"content": "hi"})
    del opening["timestamp"]
    source = handmade_source(tmp_path, lines=[opening, bare])
    os.utime(source.path, (0, 1_000_000))
    (first,) = parse(source, "context.compacted")
    assert first.observed_at == datetime.fromtimestamp(1_000_000, UTC)

    later = {**bare, "timestamp": "2026-11-20T11:00:00+01:00"}
    source = handmade_source(tmp_path, lines=[opening, later, bare])
    one, two = parse(source, "context.compacted")
    assert two.observed_at == one.observed_at == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    assert one.id != two.id  # "@<byte offset>" keys


def test_mcp_tool_names_are_hashed(tmp_path: Path) -> None:
    source = handmade_source(
        tmp_path,
        lines=[assistant_record(uuid="u1", tool_use=("t1", "mcp__private-server__do_thing"))],
    )
    (tool,) = parse(source, "tool.started")
    assert re.fullmatch(r"mcp__[0-9a-f]{8}", str(tool.attrs["gen_ai.tool.name"]))
    assert tool.attrs["vigil.tool.kind"] == "other"


@pytest.mark.parametrize(
    ("kind", "names"),
    [
        ("read", ["Read", "NotebookRead"]),
        ("edit", ["Edit", "Write", "NotebookEdit"]),
        ("execute", ["Bash"]),
        ("search", ["Grep", "Glob", "ToolSearch"]),
        ("fetch", ["WebFetch", "WebSearch"]),
        ("agent", ["Agent", "Task", "Workflow"]),
        ("other", ["Skill", "mcp__server__tool"]),
    ],
)
def test_tool_kind(kind: str, names: list[str]) -> None:
    assert {tool_kind(name) for name in names} == {kind}


def test_a_forks_copies_emit_nothing_and_a_shared_call_has_one_id(tmp_path: Path) -> None:
    usage = {"input_tokens": 5, "output_tokens": 7}
    original = handmade_source(
        tmp_path / "a",
        session="s-orig",
        lines=[
            assistant_record(uuid="u1", message_id="m1", tool_use=("t1", "Read"), usage=usage),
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
                usage=usage,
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


def test_unknown_record_types_are_counted_by_name(tmp_path: Path) -> None:
    opening = record("user", "u1", message={"content": "hi"})
    source = handmade_source(
        tmp_path, lines=[opening, '{"type":"brand-new","uuid":"u9"}', "not json"]
    )
    drift = parse_source(source, 0, machine="desk").drift
    assert drift == Counter({"unknown_record:brand-new": 1, "bad_line": 1})


def test_a_drift_name_holds_nothing_that_an_event_refuses(tmp_path: Path) -> None:
    opening = record("user", "u1", message={"content": "hi"})
    lines = [opening, *({"type": f"new{char}"} for char in ("\u202e", "\u2028", "\x07", "\u00e9"))]
    drift = parse_source(handmade_source(tmp_path, lines=lines), 0, machine="desk").drift
    assert drift == Counter({"unknown_record:other": 4})


def test_hostile_values_cost_a_field_not_the_read(tmp_path: Path) -> None:
    lone = "\ud800"
    source = handmade_source(
        tmp_path,
        lines=[
            "[" * 100_000,
            {"type": lone},
            {"type": ["x"], "message": 3},
            record("assistant", lone, message={"id": lone, "usage": [1], "content": 7}),
            assistant_record(uuid=lone, message_id=lone, usage={"input_tokens": 1}),
            assistant_record(uuid="u2", tool_use=(lone, f"mcp__{lone}")),
            tool_result_record(uuid="u3", call_id=lone),
            record("system", lone, subtype="compact_boundary", timestamp=5, version=lone),
        ],
    )
    parsed = parse_source(source, 0, machine="desk")
    assert [e.name for e in parsed.events] == ["session.started", "context.compacted"]
    assert parsed.drift["bad_id"] == 3
    for event in parsed.events:
        assert parse_event(to_wire(event), "desk") == event
    assert parsed.drift["bad_line"] == 1
    assert parsed.offset == source.path.stat().st_size


def test_a_file_name_that_is_not_text_is_skipped(tmp_path: Path) -> None:
    project = tmp_path / "projects" / "p"
    project.mkdir(parents=True)
    (project / os.fsdecode(b"bad\xff.jsonl")).write_text("")
    assert discover(tmp_path) == []


def test_files_whose_names_are_not_ids_are_skipped(tmp_path: Path) -> None:
    project = tmp_path / "projects" / "p"
    for session in ("good", "my notes"):
        subagents = project / session / "subagents"
        subagents.mkdir(parents=True)
        (project / f"{session}.jsonl").write_text("")
        (subagents / "agent-ab12.jsonl").write_text("")
        (subagents / "agent-my notes.jsonl").write_text("")
        (subagents / "agent-.jsonl").write_text("")
    assert [(s.session, s.run) for s in discover(tmp_path)] == [("good", "good"), ("good", "ab12")]


@pytest.mark.parametrize(
    ("cwd", "project"),
    [
        ("/home/user/src/app", "app"),
        ("/home/user/src/app/", "app"),
        ("C:\\Users\\person\\secret-client\\app", "app"),
        ("\\\\wsl$\\distro\\home", "home"),
        ("\\\\server\\share", None),
        ("/", None),
        ("/home/user/..", None),
        ("", None),
    ],
)
def test_the_project_is_one_folder_name(tmp_path: Path, cwd: str, project: str | None) -> None:
    source = handmade_source(tmp_path, lines=[{**record("user", "u1"), "cwd": cwd}])
    (started,) = parse(source, "session.started")
    assert started.attrs.get("vigil.project") == project


def test_a_fork_starts_from_its_first_record_with_a_cwd(tmp_path: Path) -> None:
    copied = assistant_record(uuid="u1", request_session="s-orig")
    source = handmade_source(
        tmp_path, lines=[{**copied, "cwd": "/home/user/src/first"}, record("user", "u2")]
    )
    (started,) = parse(source, "session.started")
    assert started.attrs["vigil.project"] == "first"


@pytest.mark.parametrize("name", ["MCP__srv__x", " mcp__srv__x", "mcp__srv__x "])
def test_near_misses_of_an_mcp_name_are_hashed(tmp_path: Path, name: str) -> None:
    source = handmade_source(tmp_path, lines=[assistant_record(uuid="u1", tool_use=("t1", name))])
    (tool,) = parse(source, "tool.started")
    assert tool.attrs["gen_ai.tool.name"] == (
        "mcp__" + hashlib.sha256(name.strip().encode()).hexdigest()[:8]
    )


@pytest.mark.parametrize("name", ["", None])
def test_a_tool_call_without_a_name_has_no_label(tmp_path: Path, name: str | None) -> None:
    line = assistant_record(uuid="u1", tool_use=("t1", "Read"))
    line["message"]["content"][-1]["name"] = name
    (tool,) = parse(handmade_source(tmp_path, lines=[line]), "tool.started")
    assert tool.attrs == {"gen_ai.tool.call.id": "t1", "vigil.tool.kind": "other"}


def custom(name: str) -> str:
    return "custom-" + hashlib.sha256(name.encode()).hexdigest()[:8]


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("Explore", "Explore"),
        ("plugin:code_reviewer.v2", "plugin:code_reviewer.v2"),
        ("Code Reviewer", "Code-Reviewer"),
        ("  (Code)  _ Reviewer!  ", "Code-Reviewer"),
        ("R\u00e9viseur", "R-viseur"),
        ("Code\u202eReviewer", "Code-Reviewer"),
        ("a" * 39 + " bc", "a" * 39),
        ("b" * 121, "b" * 40),
        ("\u30ec\u30d3\u30e5\u30fc", custom("\u30ec\u30d3\u30e5\u30fc")),
        ("?! ...", custom("?! ...")),
        ("..", custom("..")),
        ("/home/user/secret.txt", custom("/home/user/secret.txt")),
        ("rm -rf /home/user", custom("rm -rf /home/user")),
        ("C:\\Users\\person", custom("C:\\Users\\person")),
    ],
)
def test_an_agent_type_becomes_a_safe_label(tmp_path: Path, name: str, label: str) -> None:
    source = handmade_source(tmp_path, lines=[assistant_record(uuid="u1")])
    agent_source = replace(source, kind="subagent", run="ab12", label=name)
    (agent,) = parse(agent_source, "agent.started")
    assert agent.attrs["gen_ai.agent.name"] == label
    assert parse_event(to_wire(agent), "desk") == agent


@pytest.mark.parametrize(
    "name",
    [
        "Code Reviewer",
        "run the deploy script now",
        "R\u00e9viseur",
        "\u30ec\u30d3\u30e5\u30fc",
        "?! ...",
        "..",
        "b" * 121,
        "/home/user/secret.txt",
        "rm -rf /home/user",
        "C:\\Users\\person",
    ],
)
def test_a_tool_name_that_is_not_an_id_is_hashed(tmp_path: Path, name: str) -> None:
    source = handmade_source(tmp_path, lines=[assistant_record(uuid="u1", tool_use=("t1", name))])
    events = parse_source(source, 0, machine="desk").events
    (tool,) = [e for e in events if e.name == "tool.started"]
    assert tool.attrs["gen_ai.tool.name"] == custom(name)
    assert parse_event(to_wire(tool), "desk") == tool
    if name == "run the deploy script now":
        for event in events:
            # Whole words: every event's source is "transcript".
            assert not re.search(r"\b(deploy|script)\b", json.dumps(to_wire(event)))


@pytest.mark.parametrize("name", ["\u200bmcp__{}__do_thing", "(mcp__{}__do_thing)", "x mcp__{}"])
def test_a_name_that_holds_an_mcp_name_is_hashed_not_slugged(tmp_path: Path, name: str) -> None:
    marker = "MARKER-7f3a"
    name = name.format(marker)
    source = handmade_source(tmp_path, lines=[assistant_record(uuid="u1", tool_use=("t1", name))])
    (tool,) = parse(source, "tool.started")
    assert re.fullmatch(r"mcp__[0-9a-f]{8}", str(tool.attrs["gen_ai.tool.name"]))
    assert marker not in json.dumps(to_wire(tool))


@pytest.mark.parametrize(
    "path",
    ["/home/user/{}", "~/{}/notes.txt", "C:\\Users\\{}\\app", "do the {} thing in src/app"],
)
def test_a_name_that_is_a_path_labels_nothing_of_it(tmp_path: Path, path: str) -> None:
    marker = "MARKER-7f3a"
    name = path.format(marker)
    source = handmade_source(tmp_path, lines=[assistant_record(uuid="u1", tool_use=("t1", name))])
    agent_source = replace(source, kind="subagent", run="ab12", label=name)
    events = [e for s in (source, agent_source) for e in parse_source(s, 0, machine="desk").events]
    assert {"tool.started", "agent.started"} <= {e.name for e in events}
    for event in events:
        assert marker not in json.dumps(to_wire(event))


@pytest.mark.parametrize("bad", ["", "/home/user/secret", "a b", None, 7])
def test_a_bad_id_drops_the_event_and_is_counted(tmp_path: Path, bad: object) -> None:
    call = assistant_record(uuid="u1", tool_use=("t1", "Read"), usage={"input_tokens": 1})
    call["message"]["id"] = bad
    call["message"]["content"][-1]["id"] = bad
    result = tool_result_record(uuid="u2", call_id="t1")
    result["message"]["content"][0]["tool_use_id"] = bad
    parsed = parse_source(handmade_source(tmp_path, lines=[call, result]), 0, machine="desk")
    assert [e.name for e in parsed.events] == ["session.started"]
    assert parsed.drift == Counter({"bad_id": 3})


def test_usage_with_no_count_is_not_an_event(tmp_path: Path) -> None:
    source = handmade_source(
        tmp_path,
        lines=[
            assistant_record(uuid="u1", message_id="m1", usage={"input_tokens": "5"}),
            assistant_record(uuid="u2", message_id="m1", usage={"input_tokens": 5}),
            assistant_record(uuid="u3", message_id="m2", usage={}),
        ],
    )
    (usage,) = parse(source, "usage.recorded")
    assert usage.attrs == {"gen_ai.usage.input_tokens": 5}


def test_no_text_from_a_file_reaches_an_event(tmp_path: Path) -> None:
    marker = "MARKER-7f3a"
    path = f"/home/user/{marker}"
    sentence = f"{marker} is a secret"
    project = tmp_path / "projects" / "p"
    subagents = project / "s1" / "subagents"
    subagents.mkdir(parents=True)

    def line(kind: str, uuid: str, **message: Any) -> dict[str, Any]:
        return {
            **record(kind, uuid, message=message),
            "cwd": f"/{marker}/{marker}/app",
            "version": sentence,
        }

    call = {"type": "tool_use", "id": "t1", "name": f"srv/{marker}", "input": {"c": marker}}
    path_call = {"type": "tool_use", "id": path, "name": "Read", "input": {}}
    lines = [
        line("user", "u1", content=sentence),
        line(
            "assistant",
            "u2",
            id="m1",
            model=path,
            usage={"input_tokens": 1, "service_tier": marker},
            content=[
                {"type": "thinking", "thinking": marker},
                {"type": "text", "text": marker},
                call,
                path_call,
            ],
        ),
        line(
            "user", "u3", content=[{"type": "tool_result", "tool_use_id": "t1", "content": marker}]
        ),
    ]
    text = "".join(f"{json.dumps(x)}\n" for x in lines)
    (project / "s1.jsonl").write_text(text)
    (subagents / "agent-ab12.jsonl").write_text(text)
    (subagents / "agent-ab12.meta.json").write_text(
        json.dumps({"agentType": path, "model": path, "parentAgentId": path, "description": marker})
    )
    events = [e for s in discover(tmp_path) for e in parse_source(s, 0, machine="desk").events]
    assert {e.name for e in events} == {
        "session.started",
        "agent.started",
        "usage.recorded",
        "tool.started",
        "tool.finished",
    }
    for event in events:
        assert marker not in json.dumps(to_wire(event))
        assert parse_event(to_wire(event), "desk") == event


def test_finish_event(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    (sub,) = [s for s in discover(claude_home) if s.kind == "subagent"]
    at = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    event = finish_event(sub, machine="desk", at=at, offset=90)
    assert (event.name, event.source, event.observed_at) == ("agent.finished", "meta", at)
    assert (event.run, event.parent_run) == (sub.run, SUBAGENT_SESSION)
    now = datetime.now(UTC)
    assert event.id == finish_event(sub, machine="desk", at=now, offset=90).id
    assert event.id != finish_event(sub, machine="desk", at=at, offset=120).id


@pytest.mark.parametrize(
    ("cwd", "home", "project"),
    [
        ("/home/user", "/home/user", "~"),
        ("/home/user/", "/home/user", "~"),
        ("/home/user/src/app", "/home/user", "app"),
        ("/srv/projects/user", "/home/user", "user"),  # a project that has the login's name
        ("/home/user", None, "user"),
        ("C:\\Users\\user", "c:/users/USER", "~"),
        ("C:\\Users\\user", "/home/user", "user"),  # not the home this vigil knows
    ],
)
def test_the_home_folder_is_not_named_after_the_login(
    tmp_path: Path, cwd: str, home: str | None, project: str
) -> None:
    lines = [record("user", "u1", cwd=cwd, message={"content": "hi"})]
    source = handmade_source(tmp_path, lines=lines)
    parsed = parse_source(source, 0, machine="desk", home=home)
    (started,) = parsed.events
    assert started.attrs["vigil.project"] == project
    assert parse_event(to_wire(started), "desk") == started  # a hub takes it


def test_source_of_a_file_is_what_discover_lists_it_as(claude_home: Path, tmp_path: Path) -> None:
    install_fixture_transcripts(claude_home)
    workflow = claude_home / "projects" / "p" / "s1" / "subagents" / "workflows" / "wf_1"
    workflow.mkdir(parents=True)
    (workflow / "agent-w1.jsonl").write_bytes(b"")
    (workflow / "agent-w1.meta.json").write_text('{"agentType": "worker", "finished": true}')
    sources = discover(claude_home)
    assert {source.kind for source in sources} == {"main", "subagent", "workflow"}
    for source in sources:
        assert source_of(claude_home, source.path) == source
        assert source_of(claude_home, source.path, skip={source.session}) is None


def test_source_of_a_file_that_is_no_source_is_none(claude_home: Path, tmp_path: Path) -> None:
    project = install_fixture_transcripts(claude_home) / FIXTURE_PROJECT_DIR
    main = next(project.glob("*.jsonl"))
    session = project / main.stem
    (session / "subagents" / "workflows" / "wf_1").mkdir(parents=True, exist_ok=True)
    for path in (
        tmp_path / "elsewhere" / "s1.jsonl",  # not under the Claude home
        claude_home / "projects" / "top.jsonl",
        project / "gone.jsonl",  # no such file
        project / "not an id.jsonl",
        main.with_suffix(".txt"),
        session / "subagents" / "agent-a1.meta.json",
        session / "subagents" / "other-a1.jsonl",
        session / "subagents" / "deeper" / "agent-a1.jsonl",
        session / "subagents" / "workflows" / "agent-a1.jsonl",
        session / "tool-results" / "agent-a1.jsonl",
    ):
        if path.name != "gone.jsonl":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
        assert source_of(claude_home, path) is None, path
