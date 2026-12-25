"""What a live session waits for from a person (`vigil.harness.claude.waiting`), on synthetic
transcripts with placeholder content."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import freeze_tree
from vigil import waiting
from vigil.harness.claude.cli import LiveSession, parse_live_sessions
from vigil.waiting import TAIL_BYTES, classify_tail, transcript_end, waiting_on, with_registry

SESSION = "22222222-2222-4222-8222-222222222222"
IDLE = LiveSession(SESSION, "interactive", None, None)
WAITING = LiveSession(SESSION, "interactive", None, None, waiting=True)
BUSY = LiveSession(SESSION, "interactive", None, None, busy=True)


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    waiting.clear_cache()
    yield
    waiting.clear_cache()


def prompt(text: str = "placeholder prompt", **fields: Any) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}, **fields}


def result(tool_id: str = "toolu_1") -> dict[str, Any]:
    content = [{"type": "tool_result", "tool_use_id": tool_id, "content": "placeholder"}]
    return {"type": "user", "message": {"role": "user", "content": content}}


def reply(*blocks: dict[str, Any], message_id: str = "msg_1", **fields: Any) -> dict[str, Any]:
    message = {"id": message_id, "role": "assistant", "content": list(blocks)}
    return {"type": "assistant", "message": message, **fields}


def text(value: str = "placeholder answer") -> dict[str, Any]:
    return {"type": "text", "text": value}


def thinking() -> dict[str, Any]:
    return {"type": "thinking", "thinking": "placeholder"}


def tool(name: str, tool_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": {}}


def system(subtype: str = "turn_duration") -> dict[str, Any]:
    return {"type": "system", "subtype": subtype}


def write(path: Path, records: list[dict[str, Any]], tail: str = "") -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records) + tail)
    return path


def label(tmp_path: Path, records: list[dict[str, Any]], tail: str = "") -> str | None:
    return transcript_end(write(tmp_path / f"{SESSION}.jsonl", records, tail))


# Each label.


def test_reply_when_the_turn_ended(tmp_path: Path) -> None:
    records = [prompt(), reply(thinking()), reply(text()), system(), {"type": "last-prompt"}]
    path = write(tmp_path / "t.jsonl", records)
    assert transcript_end(path) == "reply"
    assert waiting_on(path, IDLE) == "reply"
    # A dialog is open (a model picker, say): not a reply it waits for.
    assert waiting_on(path, WAITING) is None


def test_permission_when_a_tool_call_has_no_result(tmp_path: Path) -> None:
    records = [prompt(), reply(thinking()), reply(text()), reply(tool("Bash"))]
    path = write(tmp_path / "t.jsonl", records)
    assert transcript_end(path) == "permission"
    assert waiting_on(path, WAITING) == "permission"
    # Claude Code says no dialog is open: a pending call is not taken for a prompt.
    assert waiting_on(path, IDLE) is None


def test_question_when_the_last_tool_call_is_the_question_tool(tmp_path: Path) -> None:
    records = [
        prompt(),
        reply(tool("Read", "toolu_1")),
        result("toolu_1"),
        reply(text(), message_id="msg_2"),
        reply(tool("AskUserQuestion", "toolu_2"), message_id="msg_2"),
    ]
    path = write(tmp_path / "t.jsonl", records)
    assert transcript_end(path) == "question"
    assert waiting_on(path, WAITING) == "question"
    assert waiting_on(path, IDLE) is None


def test_only_the_last_tool_call_decides_question(tmp_path: Path) -> None:
    calls = [reply(tool("AskUserQuestion", "toolu_1")), reply(tool("Edit", "toolu_2"))]
    assert label(tmp_path, [prompt(), *calls]) == "permission"
    one_record = reply(tool("Edit", "toolu_1"), tool("AskUserQuestion", "toolu_2"))
    assert label(tmp_path, [prompt(), one_record]) == "question"


def test_a_whole_file_without_a_user_record(tmp_path: Path) -> None:
    assert label(tmp_path, [reply(text())]) == "reply"
    assert label(tmp_path, [system()]) is None
    assert label(tmp_path, []) is None


# The null cases.


def test_busy_never_has_a_label(tmp_path: Path) -> None:
    path = write(tmp_path / "t.jsonl", [prompt(), reply(tool("Bash"))])
    assert waiting_on(path, BUSY) is None
    busy_and_waiting = LiveSession(SESSION, "interactive", None, None, busy=True, waiting=True)
    assert waiting_on(path, busy_and_waiting) is None
    assert waiting_on(write(tmp_path / "r.jsonl", [prompt(), reply(text())]), BUSY) is None


def test_not_live_has_no_label(tmp_path: Path) -> None:
    path = write(tmp_path / "t.jsonl", [prompt(), reply(text())])
    assert waiting_on(path, None) is None


def test_last_record_is_the_users(tmp_path: Path) -> None:
    assert label(tmp_path, [prompt(), reply(tool("Bash")), result()]) is None
    assert label(tmp_path, [prompt(), reply(text()), prompt("placeholder follow-up")]) is None
    notification = prompt("placeholder notification", promptSource="system")
    assert label(tmp_path, [prompt(), reply(text()), notification]) is None


def test_sidechain_and_meta_records_at_the_end_are_skipped(tmp_path: Path) -> None:
    records = [
        prompt(),
        reply(tool("Agent")),
        prompt("placeholder subagent prompt", isSidechain=True),
        reply(text(), message_id="msg_sub", isSidechain=True),
        prompt("placeholder skill body", isMeta=True),
        system(),
        {"type": "attachment"},
        {"type": "file-history-snapshot"},
    ]
    assert label(tmp_path, records) == "permission"
    assert label(tmp_path, [prompt(), reply(text()), prompt("body", isMeta=True)]) == "reply"


def test_truncated_last_line(tmp_path: Path) -> None:
    # Claude Code may be writing the next record: whatever came before is not trusted.
    cut = json.dumps(result())[:40]
    assert label(tmp_path, [prompt(), reply(tool("Bash"))], tail=cut) is None
    assert label(tmp_path, [prompt(), reply(text())], tail=cut) is None


def test_a_line_that_is_not_json(tmp_path: Path) -> None:
    assert label(tmp_path, [prompt(), reply(text())], tail="{not json\n") is None
    assert label(tmp_path, [prompt(), reply(text())], tail="[1, 2]\n") is None


def test_unrecognised_shapes(tmp_path: Path) -> None:
    no_message = {"type": "assistant", "message": "placeholder"}
    assert label(tmp_path, [prompt(), no_message]) is None
    odd_content = {"type": "assistant", "message": {"id": "msg_1", "content": 5}}
    assert label(tmp_path, [prompt(), odd_content]) is None
    nameless = reply({"type": "tool_use", "id": "toolu_1", "input": {}})
    assert label(tmp_path, [prompt(), nameless]) is None
    # Two assistant messages with no user record between them.
    two = [prompt(), reply(tool("Bash")), reply(text(), message_id="msg_2")]
    assert label(tmp_path, two) is None


def test_missing_or_unreadable_transcript(tmp_path: Path) -> None:
    assert transcript_end(tmp_path / "missing.jsonl") is None
    assert transcript_end(tmp_path) is None  # a folder
    assert waiting_on(Path(""), IDLE) is None
    assert waiting_on(tmp_path / "missing.jsonl", WAITING) is None


# The size cap.


def test_a_long_transcript_reads_only_its_tail(tmp_path: Path) -> None:
    early = [prompt("x" * 1000), reply(text("y" * 1000))] * (TAIL_BYTES // 1000)
    path = write(tmp_path / "t.jsonl", [*early, prompt(), reply(tool("Bash"))])
    assert path.stat().st_size > 2 * TAIL_BYTES
    assert transcript_end(path) == "permission"


def test_a_message_larger_than_the_cap(tmp_path: Path) -> None:
    big = reply(text("z" * TAIL_BYTES))
    assert label(tmp_path, [prompt(), big]) is None
    # The message goes on above the part read: it might hold a tool call there.
    records = [prompt(), reply(tool("Bash")), reply(text("z" * TAIL_BYTES)), reply(text())]
    assert label(tmp_path, records) is None


def test_classify_tail_drops_the_cut_first_line() -> None:
    lines = [prompt(), reply(text())]
    data = "".join(json.dumps(r) + "\n" for r in lines).encode()
    assert classify_tail(data, whole=True) == "reply"
    # Not the whole file: the first line may be a cut-off record, so the message is unbounded.
    assert classify_tail(data, whole=False) is None
    assert classify_tail(b'{"type": "user"}\n' + data, whole=False) == "reply"


def test_the_label_follows_the_file(tmp_path: Path) -> None:
    path = write(tmp_path / "t.jsonl", [prompt(), reply(tool("Bash"))])
    assert transcript_end(path) == "permission"
    with path.open("a") as handle:
        handle.write(json.dumps(result()) + "\n")
    assert transcript_end(path) is None
    with path.open("a") as handle:
        handle.write(json.dumps(reply(text(), message_id="msg_2")) + "\n")
    assert transcript_end(path) == "reply"


def test_the_claude_home_is_only_read(claude_home: Path) -> None:
    folder = claude_home / "projects" / "-home-user-src-app"
    folder.mkdir(parents=True)
    path = write(folder / f"{SESSION}.jsonl", [prompt(), reply(tool("AskUserQuestion"))])
    freeze_tree(claude_home)
    before = {p: p.stat().st_mtime_ns for p in claude_home.rglob("*")}
    assert waiting_on(path, WAITING) == "question"
    assert {p: p.stat().st_mtime_ns for p in claude_home.rglob("*")} == before


# The live status it rests on.


def test_live_status_waiting_is_read() -> None:
    live = parse_live_sessions(
        json.dumps(
            [
                {"sessionId": "w", "kind": "interactive", "status": "waiting", "waitingFor": "x"},
                {"sessionId": "b", "kind": "interactive", "status": "busy"},
                {"sessionId": "i", "kind": "interactive", "status": "idle"},
                {"sessionId": "n", "kind": "background", "state": "blocked"},
            ]
        )
    )
    assert (live["w"].waiting, live["w"].busy) == (True, False)
    assert (live["b"].waiting, live["b"].busy) == (False, True)
    assert (live["i"].waiting, live["i"].busy) == (False, False)
    assert (live["n"].waiting, live["n"].busy) == (False, False)


# What the registry file says a live session waits for (`waitingFor`).

SESSION = "11111111-2222-4333-8444-555555555555"


def registry_file(home: Path, **fields: object) -> Path:
    """A registry file for this process, so it reads as alive."""
    folder = home / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{os.getpid()}.json"
    path.write_text(json.dumps({"sessionId": SESSION, "version": "2.1.355", **fields}))
    return path


def listed(*, waiting: bool = True) -> dict[str, LiveSession]:
    return {SESSION: LiveSession(SESSION, "interactive", None, None, waiting=waiting)}


def pending_tool(tmp_path: Path) -> Path:
    """A transcript that ends at a tool call with no result."""
    path = tmp_path / "t.jsonl"
    record = {
        "type": "assistant",
        "message": {"id": "m1", "content": [{"type": "tool_use", "name": "Bash"}]},
    }
    path.write_text(json.dumps(record) + "\n")
    return path


def finished_turn(tmp_path: Path) -> Path:
    path = tmp_path / "t.jsonl"
    record = {"type": "assistant", "message": {"id": "m1", "content": "Done."}}
    path.write_text(json.dumps(record) + "\n")
    return path


@pytest.mark.parametrize(
    ("said", "label"),
    [("permission prompt", "permission"), ("input needed", "question"), ("dialog open", None)],
)
def test_waiting_for_of_the_registry_decides(tmp_path: Path, said: str, label: str | None) -> None:
    registry_file(tmp_path, status="waiting", waitingFor=said)
    live, _ = with_registry(tmp_path, listed())
    # The transcript alone would say `permission` for all three.
    assert waiting_on(pending_tool(tmp_path), live[SESSION]) == label


def test_waiting_without_waiting_for_reads_the_transcript(tmp_path: Path) -> None:
    registry_file(tmp_path, status="waiting")
    live, _ = with_registry(tmp_path, listed())
    assert waiting_on(pending_tool(tmp_path), live[SESSION]) == "permission"


def test_shell_status_is_idle(tmp_path: Path) -> None:
    registry_file(tmp_path, status="shell")
    live, _ = with_registry(tmp_path, listed(waiting=False))
    assert live[SESSION].waiting_for is None and not live[SESSION].busy
    assert waiting_on(finished_turn(tmp_path), live[SESSION]) == "reply"


def test_a_torn_registry_file_keeps_the_last_good_value(tmp_path: Path) -> None:
    path = registry_file(tmp_path, status="waiting", waitingFor="input needed")
    live, runs = with_registry(tmp_path, listed())
    assert live[SESSION].waiting_for == "question"
    path.write_text('{"sessionId": "11111111-')
    live, runs = with_registry(tmp_path, listed(), runs)
    assert live[SESSION].waiting_for == "question"
    registry_file(tmp_path, status="busy")
    live, _ = with_registry(tmp_path, listed(), runs)  # read again on the next pass
    assert live[SESSION].waiting_for is None


def test_without_a_registry_nothing_changes(tmp_path: Path) -> None:
    assert with_registry(tmp_path, listed())[0] == listed()
