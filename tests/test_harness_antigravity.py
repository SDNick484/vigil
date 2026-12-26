"""`vigil.harness.antigravity`: what Antigravity CLI writes, as sources, events, and facts."""

import json
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.antigravity import FIXTURES, AgyHome, at, prompt, response, result, row
from tests.conftest import FakeBin
from vigil.fleet.events import ATTRS, Event, parse_event, to_wire
from vigil.harness import Harness, Installed
from vigil.harness.adapters import antigravity
from vigil.harness.antigravity import program

GOLDEN = Path(__file__).parent / "fixtures" / "fleet" / "antigravity" / "1.6.4" / "events.json"
LATER = at(0) + timedelta(hours=1)


def events_of(home: AgyHome, conversation: str = "one", **options: Any) -> list[Event]:
    harness = antigravity(home.path)
    (source,) = [one for one in harness.sources() if one.run == conversation]
    return harness.parse(source, 0, machine="desk", **options).events


def told(events: list[Event]) -> list[tuple[str, int, object]]:
    """The name of each event, its second, and what is most worth a look."""
    keys = ("vigil.tool.status", "gen_ai.tool.name", "gen_ai.response.model")
    return [
        (
            event.name,
            int((event.observed_at - at(0)).total_seconds()),
            next((event.attrs[key] for key in keys if key in event.attrs), None),
        )
        for event in events
    ]


# The events.


def test_the_recorded_conversations_give_these_events() -> None:
    """To write the file again after a change that is meant: run this module as a script."""
    assert golden() == json.loads(GOLDEN.read_text())


def golden() -> list[dict[str, Any]]:
    harness = antigravity(FIXTURES)
    found = []
    for source in harness.sources():
        parsed = harness.parse(source, 0, machine="desk")
        assert not parsed.drift and not parsed.more
        events = parsed.events
        # The last row's end is the file's own time, which a checkout sets.
        last = events[-1].observed_at
        for event in events:
            wire = to_wire(event)
            assert parse_event(wire, machine="desk") is not None
            assert set(event.attrs) <= set(ATTRS)
            if event.observed_at == last:
                wire["t"] = "the file's time"
            found.append(wire)
    return found


def test_a_step_ends_when_the_next_one_starts(agy: AgyHome) -> None:
    rows = [
        prompt(0, 0),
        response(1, 1, "read_file", "run_command"),
        result(2, 6),
        result(3, 8, "ERROR"),
        response(4, 20),
        prompt(5, 50),
        response(6, 51),
    ]
    agy.transcript("one", *rows, modified=at(59))
    assert told(events_of(agy)) == [
        ("session.started", 0, None),
        ("usage.recorded", 6, None),
        ("tool.started", 6, "read_file"),
        ("tool.started", 6, "run_command"),
        ("tool.finished", 8, "completed"),
        ("tool.finished", 20, "failed"),
        # A person's next prompt says nothing of when the answer before it ended.
        ("usage.recorded", 20, None),
        ("turn.finished", 20, "gemini-model"),
        ("usage.recorded", 59, None),
        ("turn.finished", 59, "gemini-model"),
    ]


def test_no_end_is_before_its_start(agy: AgyHome) -> None:
    agy.transcript("one", response(0, 30, "read_file"), result(1, 10), modified=at(5))
    assert told(events_of(agy))[1:] == [
        ("usage.recorded", 30, None),
        ("tool.started", 30, "read_file"),
        ("tool.finished", 10, "completed"),
    ]


def test_a_call_and_its_result_have_one_id_however_the_file_is_read(agy: AgyHome) -> None:
    rows = [response(4, 1, "read_file", "edit_file"), result(5, 2), result(6, 3, "CANCELED")]
    agy.transcript("one", *rows, modified=LATER)
    whole = events_of(agy)
    calls = [e.attrs["gen_ai.tool.call.id"] for e in whole if e.name.startswith("tool.")]
    assert calls == ["one:5", "one:6", "one:5", "one:6"]
    harness = antigravity(agy.path)
    (source,) = harness.sources()
    parts: list[Event] = []
    offset = 0
    for left in (True, True, False):
        parsed = harness.parse(source, offset, machine="desk", limit=1)
        assert parsed.more is left
        if left:
            assert parsed.mark == harness.read_mark(source, parsed.offset)
        parts, offset = parts + parsed.events, parsed.offset
    assert parts == whole


def test_the_id_of_a_last_row_does_not_change_when_more_is_written(agy: AgyHome) -> None:
    rows = [prompt(0, 0), response(1, 1, "read_file"), result(2, 4)]
    agy.transcript("one", *rows, modified=LATER)
    before = events_of(agy)
    agy.transcript("one", *rows, response(3, 9), modified=LATER)
    after = events_of(agy)
    assert [event.id for event in before] == [event.id for event in after][: len(before)]


def test_a_command_in_the_background_has_no_end(agy: AgyHome) -> None:
    rows = [response(0, 0, "run_command"), result(1, 1, "RUNNING"), response(2, 2)]
    agy.transcript("one", *rows)
    names = Counter(event.name for event in events_of(agy))
    assert names["tool.started"] == 1 and names["tool.finished"] == 0


def test_input_leaves_out_what_came_from_the_cache(agy: AgyHome) -> None:
    given = {"input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 7}
    agy.transcript("one", response(0, 0, **given))
    (used,) = [event for event in events_of(agy) if event.name == "usage.recorded"]
    assert used.attrs == {
        "gen_ai.usage.input_tokens": 100,
        "gen_ai.usage.cache_read.input_tokens": 900,
        "gen_ai.usage.output_tokens": 7,
    }


def test_no_content_gets_into_an_event(agy: AgyHome) -> None:
    secret = "someone@example.com typed /home/user/secret"
    call = {"name": secret, "args": {"Path": json.dumps(secret)}}
    rows = [
        prompt(0, 0, secret) | {"account_email": secret},
        response(1, 1, content=secret, thinking=secret, model=secret, tool_calls=[call]),
        row(2, "GENERIC", 2, "ERROR", content=secret, error=secret),
        response(3, 3, content=secret, model=secret),
        row(4, secret, 4, content=secret),
    ]
    agy.transcript("one", *rows)
    harness = antigravity(agy.path)
    (source,) = harness.sources()
    parsed = harness.parse(source, 0, machine="desk")
    text = json.dumps([to_wire(event) for event in parsed.events]) + str(dict(parsed.drift))
    for part in ("someone", "example.com", "typed", "secret"):
        assert part not in text


def test_what_is_not_understood_is_counted_by_name(agy: AgyHome) -> None:
    broken = response(0, 0, "read_file")
    del broken["input_tokens"], broken["model"]
    calls = response(3, 3, tool_calls=["text", {"args": {}}])
    rows = [broken, result(1, 1, "HALTED"), row(2, "CHECKPOINT", 2), calls]
    rows.append({"type": "GENERIC", "status": "DONE"})
    agy.transcript("one", *rows)
    harness = antigravity(agy.path)
    (source,) = harness.sources()
    parsed = harness.parse(source, 0, machine="desk")
    assert parsed.drift == {
        "missing_field:PLANNER_RESPONSE.input_tokens": 1,
        "missing_field:PLANNER_RESPONSE.model": 1,
        "unknown_record:GENERIC.HALTED": 1,
        "unknown_record:CHECKPOINT": 1,
        "missing_field:tool_call.name": 1,
        "missing_field:GENERIC.step_index": 1,
        "missing_field:GENERIC.created_at": 1,
        "bad_id": 1,
    }
    assert sum(parsed.versioned.values()) == sum(parsed.drift.values())


# The conversations, and which started which.


def test_subagents_belong_to_the_session_at_the_top(agy: AgyHome) -> None:
    for name in ("root", "child", "grandchild", "other"):
        agy.transcript(name, prompt(0, 0))
    agy.started("root", "child", "Code reviewer")
    agy.started("child", "grandchild")
    harness = antigravity(agy.path)
    found = {source.run: source for source in harness.sources()}
    assert {run: (one.session, one.parent_run, one.depth) for run, one in found.items()} == {
        "root": ("root", None, 0),
        "child": ("root", "root", 1),
        "grandchild": ("root", "child", 2),
        "other": ("other", None, 0),
    }
    assert [harness.source_of(one.path) for one in found.values()] == list(found.values())
    assert [path.parents[2].name for path in harness.transcripts()] == ["other", "root"]
    assert harness.is_source(str(found["child"].path))
    assert not harness.is_transcript(found["child"].path)
    (folder,) = harness.folders()
    kept = harness.session_sources(folder, "root", skip={found["child"].key})
    assert [source.run for source in kept] == ["grandchild", "root"]
    assert harness.source_of(found["grandchild"].path, skip={"root"}) is None
    (event,) = events_of(agy, "child")
    assert (event.name, event.session, event.parent_run) == ("agent.started", "root", "root")
    assert event.attrs == {
        "gen_ai.agent.name": "Code-reviewer",
        "vigil.agent.depth": 1,
        "vigil.run.kind": "subagent",
    }


def test_a_circle_of_subagents_is_no_session(agy: AgyHome) -> None:
    for name in ("a", "b"):
        agy.transcript(name, prompt(0, 0))
    agy.started("a", "b")
    agy.started("b", "a")
    agy.started("a", "a")
    harness = antigravity(agy.path)
    assert harness.sources() == [] and harness.transcripts() == []
    path = agy.path / "brain" / "a" / ".system_generated" / "logs" / "transcript.jsonl"
    assert harness.source_of(path) is None


def test_files_that_are_no_transcript_are_left_alone(agy: AgyHome) -> None:
    agy.transcript("one", prompt(0, 0))
    agy.put(agy.path / "brain" / "no-transcript" / "notes.md", b"x")
    agy.put(agy.path / "brain" / "a file", b"x")
    agy.put(agy.path / "conversations" / "one.db", b"x")
    agy.started("one", "never-written")
    link = agy.started("one", "broken")
    agy.put(link, b"not json")
    agy.transcript("broken", prompt(0, 0))
    harness = antigravity(agy.path)
    assert [source.run for source in harness.sources()] == ["broken", "one"]
    assert harness.sources()[0].label is None
    for path in ("brain/one/notes.md", "brain/one/logs/transcript.jsonl", "../x"):
        assert not harness.is_source(str(agy.path / path))
        assert harness.source_of(agy.path / path) is None


# What the index holds.


def test_facts_hold_what_was_typed_and_no_more_than_500_characters(agy: AgyHome) -> None:
    subagent = {"name": "invoke_subagent", "args": {"TypeName": json.dumps("self")}}
    rows = [
        prompt(0, 0, "first"),
        response(1, 1, tool_calls=[subagent, {"name": "read_file", "args": {}}]),
        result(2, 2),
        row(3, "SYSTEM_MESSAGE", 3, content="<SYSTEM_MESSAGE>x</SYSTEM_MESSAGE>"),
        prompt(4, 4, "last" * 200),
        response(5, 5, content="answer"),
    ]
    path = agy.transcript("one", *rows)
    harness = antigravity(agy.path)
    whole = harness.facts(path, 0, None)
    facts = whole.facts
    assert (facts.session_id, facts.first_prompt, facts.last_assistant) == (
        "one",
        "first",
        "answer",
    )
    assert facts.last_user is not None and len(facts.last_user) == 500
    assert (facts.started_at, facts.last_activity_at) == (at(0), at(5))
    assert facts.message_count == 5
    assert facts.cwd is None and facts.title is None and facts.version is None
    assert facts.features == {
        ("model", "gemini-model"): 2,
        ("tool", "invoke_subagent"): 1,
        ("tool", "read_file"): 1,
        ("subagent", "self"): 1,
    }
    split = len(b"".join(json.dumps(one).encode() + b"\n" for one in rows[:3]))
    content = path.read_bytes()
    path.write_bytes(content[:split])
    first = harness.facts(path, 0, None)
    path.write_bytes(content)
    assert harness.facts(path, first.end_offset, first.facts) == whole


# The program.


def test_the_version_is_asked_for_once(fake_bin: FakeBin, monkeypatch: pytest.MonkeyPatch) -> None:
    program._version.cache_clear()
    path = fake_bin.install("agy", stdout="1.6.9\n")
    harness: Harness = antigravity(Path("/nonexistent"))
    assert harness.detect() == harness.detect() == Installed(path, "1.6.9")
    assert not harness.verified.holds("1.6.9")
    assert [call.argv for call in fake_bin.calls("agy")] == [["--version"]]
    monkeypatch.setenv("PATH", "/nonexistent")
    assert harness.detect() is None


if __name__ == "__main__":
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps(golden(), indent=1) + "\n")
