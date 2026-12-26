"""What every harness adapter must do, whatever its files look like (`vigil.harness.Harness`), and
that the rest of vigil reaches an adapter only through that protocol.

A new adapter adds a `Subject` to `SUBJECTS`."""

import ast
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pytest

import vigil
from tests.conftest import (
    freeze_tree,
    install_antigravity_fixtures,
    install_fixture_transcripts,
)
from vigil.fleet.events import EVENT_NAMES, STATES
from vigil.harness import ANTIGRAVITY, CLAUDE_CODE, Harness, Source
from vigil.harness.adapters import VERIFIED_VERSIONS, antigravity, claude_code

SESSION = "11111111-2222-4333-8444-555555555555"


@dataclass(frozen=True)
class Subject:
    """An adapter, and how to write what it reads."""

    adapter: Callable[[Path], Harness]
    install: Callable[[Path], object]
    """Put this harness's recorded fixtures into the home folder given."""
    transcript: Callable[[Path, bytes], Path]
    """Write a session's transcript with these bytes into the home folder given."""
    tool_call: Callable[[str, str, str], bytes]
    """A whole line that holds one tool call, from its call id, its time, and some more text."""
    call_id: Callable[[str], str]
    """What events call the tool call that `tool_call` was given this id for."""
    unknown: bytes
    """A whole line of a type that the adapter does not know, named `new-kind`."""


def _claude_transcript(home: Path, content: bytes) -> Path:
    path = home / "projects" / "-home-user-src-app" / f"{SESSION}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _claude_tool_call(call_id: str, at: str, text: str) -> bytes:
    record = {
        "type": "assistant",
        "uuid": f"u-{call_id}",
        "timestamp": at,
        "cwd": "/home/user/src/app",
        "sessionId": SESSION,
        "version": "2.1.312",
        "message": {
            "content": [
                {"type": "tool_use", "id": call_id, "name": "Read", "input": {"file_path": text}}
            ]
        },
    }
    return json.dumps(record).encode() + b"\n"


def _antigravity_transcript(home: Path, content: bytes) -> Path:
    path = home.joinpath("brain", SESSION, ".system_generated", "logs", "transcript.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _antigravity_step(call_id: str) -> int:
    return int(call_id.removeprefix("t")) * 10


def _antigravity_tool_call(call_id: str, at: str, text: str) -> bytes:
    row = {
        "step_index": _antigravity_step(call_id),
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": at,
        "model": "gemini-model",
        "input_tokens": 1,
        "cache_read_tokens": 1,
        "output_tokens": 1,
        "tool_calls": [{"name": "read_file", "args": {"Path": json.dumps(text)}}],
    }
    return json.dumps(row).encode() + b"\n"


SUBJECTS = {
    CLAUDE_CODE: Subject(
        claude_code,
        install_fixture_transcripts,
        _claude_transcript,
        _claude_tool_call,
        lambda call_id: call_id,
        b'{"type":"new-kind"}\n',
    ),
    ANTIGRAVITY: Subject(
        antigravity,
        install_antigravity_fixtures,
        _antigravity_transcript,
        _antigravity_tool_call,
        # No row holds an id of the call: it is told by the step that will hold its result.
        lambda call_id: f"{SESSION}:{_antigravity_step(call_id) + 1}",
        b'{"type":"new-kind"}\n',
    ),
}

T1, T2, T3 = (f"2026-11-15T10:00:0{second}.000Z" for second in range(1, 4))


@pytest.fixture(params=sorted(SUBJECTS))
def subject(request: pytest.FixtureRequest) -> Subject:
    found = SUBJECTS[request.param]
    assert isinstance(found, Subject)
    return found


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


def only(harness: Harness) -> Source:
    (source,) = harness.sources()
    return source


def calls(harness: Harness, offset: int = 0, limit: int | None = None) -> tuple[list[str], int]:
    """The ids of the tool calls in the one source from `offset`, and where that read stopped."""
    parsed = harness.parse(only(harness), offset, machine="desk", limit=limit)
    found = [event for event in parsed.events if event.name == "tool.started"]
    given = {SUBJECTS[harness.id].call_id(call_id): call_id for call_id in ("t1", "t2", "t3")}
    return [given[str(event.attrs["gen_ai.tool.call.id"])] for event in found], parsed.offset


def test_it_says_what_it_is(subject: Subject, home: Path) -> None:
    harness = subject.adapter(home)
    assert SUBJECTS[harness.id] is subject
    assert VERIFIED_VERSIONS[harness.id] == harness.verified
    assert harness.verified.holds(harness.verified.oldest)
    assert harness.verified.holds(harness.verified.newest)
    assert (harness.launcher() is not None) == (harness.capabilities.launch == "yes")


def test_a_home_with_nothing_in_it(subject: Subject, home: Path) -> None:
    for harness in (subject.adapter(home), subject.adapter(home / "not there")):
        assert not (harness.folders() or harness.transcripts() or harness.sources())
        assert harness.live() == {}


def test_it_reads_its_fixtures_and_writes_nothing(subject: Subject, home: Path) -> None:
    subject.install(home)
    freeze_tree(home)
    before = {path: path.lstat().st_mtime_ns for path in home.rglob("*")}
    harness = subject.adapter(home)
    sources = harness.sources()
    assert sources and [source.key for source in sources] == sorted(s.key for s in sources)
    for source in sources:
        parsed = harness.parse(source, 0, machine="desk")
        assert {event.name for event in parsed.events} <= EVENT_NAMES
        assert {event.harness for event in parsed.events} <= {harness.id}
        assert harness.source_of(source.path) == source
        harness.read_mark(source, parsed.offset)
        harness.is_finished(source)
    for path in harness.transcripts():
        assert harness.is_transcript(path) and harness.is_source(str(path))
        assert harness.facts(path, 0, None).end_offset > 0
    assert {run.state for run in (harness.live() or {}).values()} <= set(STATES)
    assert {path: path.lstat().st_mtime_ns for path in home.rglob("*")} == before


def test_the_files_of_a_session_are_found_from_its_folder(subject: Subject, home: Path) -> None:
    subject.install(home)
    harness = subject.adapter(home)
    folders = harness.folders()
    assert folders == sorted(folders)
    by_folder = [
        source
        for folder in folders
        for session in sorted({source.session for source in harness.sources()})
        for source in harness.session_sources(folder, session)
    ]
    assert sorted(by_folder, key=lambda source: source.key) == harness.sources()
    for source in harness.sources():
        if source.kind == "main":
            assert source.path in [harness.transcript(f, source.session) for f in folders]


def test_a_second_read_gives_the_same_ids(subject: Subject, home: Path) -> None:
    subject.install(home)
    harness = subject.adapter(home)
    for source in harness.sources():
        first, second = (harness.parse(source, 0, machine="desk") for _ in range(2))
        assert [event.id for event in first.events] == [event.id for event in second.events]
        elsewhere = harness.parse(source, 0, machine="laptop")
        assert not {e.id for e in first.events} & {e.id for e in elsewhere.events}


def test_touches_are_told_when_asked_for(subject: Subject, home: Path) -> None:
    one, two = "/home/user/src/app/a", "/home/user/src/app/b"
    subject.transcript(home, subject.tool_call("t1", T1, one) + subject.tool_call("t2", T3, two))
    harness = subject.adapter(home)
    source = only(harness)
    given = {subject.call_id(call_id): call_id for call_id in ("t1", "t2")}

    def told(since: datetime | None) -> list[str]:
        parsed = harness.parse(source, 0, machine="desk", touches_since=since)
        for touch in parsed.touches:
            assert (touch.harness, touch.session, touch.run) == (
                harness.id,
                source.session,
                source.run,
            )
            if harness.capabilities.touches == "paths":
                assert touch.first_line is None
            assert touch.path in (one, two)
        return [given[touch.call_id] for touch in parsed.touches]

    tells = harness.capabilities.touches != "none"
    assert told(datetime.fromisoformat(T1)) == (["t1", "t2"] if tells else [])
    assert told(datetime.fromisoformat(T2)) == (["t2"] if tells else [])
    assert told(None) == []


def test_a_last_line_that_is_being_written_is_left(subject: Subject, home: Path) -> None:
    one, two = subject.tool_call("t1", T1, "a"), subject.tool_call("t2", T2, "b")
    path = subject.transcript(home, one + two + two[:-20])
    harness = subject.adapter(home)
    assert calls(harness) == (["t1", "t2"], len(one + two))
    path.write_bytes(one + two + subject.tool_call("t3", T3, "c"))
    assert calls(harness, len(one + two))[0] == ["t3"]


def test_a_record_over_a_mebibyte(subject: Subject, home: Path) -> None:
    big = subject.tool_call("t2", T2, "x" * (2**20 + 1))
    content = subject.tool_call("t1", T1, "a") + big + subject.tool_call("t3", T3, "c")
    subject.transcript(home, content)
    harness = subject.adapter(home)
    assert calls(harness) == (["t1", "t2", "t3"], len(content))
    found: list[str] = []
    offset = 0
    while offset < len(content):  # and in parts that are smaller than it
        ids, end = calls(harness, offset, limit=1_000)
        assert end > offset
        found, offset = found + ids, end
    assert found == ["t1", "t2", "t3"]


def test_times_out_of_order(subject: Subject, home: Path) -> None:
    lines = [subject.tool_call("t1", T3, "a"), subject.tool_call("t2", T1, "b")]
    path = subject.transcript(home, b"".join(lines))
    harness = subject.adapter(home)
    assert calls(harness)[0] == ["t1", "t2"]
    facts = harness.facts(path, 0, None).facts
    assert facts.started_at is not None and facts.last_activity_at is not None
    assert facts.started_at < facts.last_activity_at


def test_an_unknown_record_is_counted_by_name(subject: Subject, home: Path) -> None:
    subject.transcript(home, subject.tool_call("t1", T1, "a") + subject.unknown + b"not json\n")
    harness = subject.adapter(home)
    parsed = harness.parse(only(harness), 0, machine="desk")
    assert parsed.drift == {"unknown_record:new-kind": 1, "bad_line": 1}


# Who may name an adapter's modules.

SRC = Path(vigil.__file__).parent
KEPT_PATHS = {"catalog", "claude_cli", "history", "remote", "transcript", "waiting"}
"""The old paths of modules that moved (#109). They go with the next release."""
CLAUDE_ONLY = {
    "analysis.records",
    "analysis.session",
    "analysis.sparse",
    "commands.doctor",
    "commands.ls",
    "commands.resume",
    "commands.review",
    "commands.show",
    "flags",
    "peers",
    "resume",
    "review.numbers",
    "review.runner",
    "serialize",
    "usage",
    "web",
    "web.analysis_pages",
    "web.api",
    "web.pages",
    "web.review",
    "web.start_pages",
    "wire",
}
"""The modules of what vigil does with Claude Code alone: resume, start, review, analysis, its
catalog of features, and its Remote Control links. Do not add one that collects, indexes, or shows
sessions of any harness: give `Harness` what it needs."""


def importers(package: str) -> set[str]:
    """The modules of vigil, without the `vigil.`, that import from `package` and are not in it."""
    found = set()
    for path in SRC.rglob("*.py"):
        parts = path.relative_to(SRC).with_suffix("").parts
        name = ".".join(part for part in parts if part != "__init__")
        if f"vigil.{name}".startswith(package):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            if any(f"{one}.".startswith(f"{package}.") for one in names):
                found.add(name)
    return found


def test_only_these_modules_name_the_claude_code_adapter() -> None:
    assert importers("vigil.harness.claude") == KEPT_PATHS | CLAUDE_ONLY | {"harness.adapters"}


def test_only_the_list_of_adapters_names_the_antigravity_adapter() -> None:
    assert importers("vigil.harness.antigravity") == {"harness.adapters"}


@pytest.mark.parametrize("name", sorted(KEPT_PATHS))
def test_nothing_in_vigil_uses_an_old_path(name: str) -> None:
    assert importers(f"vigil.{name}") - KEPT_PATHS == set()
