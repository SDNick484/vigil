"""scripts/make_fixture.py, on a made-up transcript only."""

import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

from tests.antigravity import AgyHome, at, prompt, response, row, uses
from vigil.harness import Source
from vigil.harness.adapters import antigravity
from vigil.harness.claude.events import parse_source

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "make_fixture.py"
MARK = "LEAK"
SESSION = "77777777-7777-4777-8777-777777777777"
CALL = f"toolu_{MARK}1"


def made_up() -> list[Any]:
    """Records with `MARK` wherever content, names, ids, or paths can be."""
    base: dict[str, Any] = {
        "sessionId": SESSION,
        "cwd": f"/srv/{MARK}/project",
        "gitBranch": f"{MARK}-branch",
        "version": "2.1.355",
        "slug": f"{MARK} slug",
        f"{MARK} key with spaces": 1,
    }
    call = {"type": "tool_use", "id": CALL, "name": f"mcp__{MARK}__x", "input": {MARK: MARK}}
    result = {"type": "tool_result", "tool_use_id": CALL, "content": [{"type": MARK + " "}]}
    reply = {
        "id": f"msg_{MARK}",
        "role": "assistant",
        "model": f"{MARK}-model",
        "content": [{"type": "text", "text": MARK}, call, {**call, "name": MARK}],
        "usage": {"input_tokens": 3, "output_tokens": 4, "note": MARK},
    }
    return [
        {
            **base,
            "type": "user",
            "uuid": f"{MARK}-u1",
            "timestamp": "2030-05-05T12:00:00.000Z",
            "message": {"role": "user", "content": MARK},
        },
        {
            **base,
            "type": "assistant",
            "uuid": f"{MARK}-u2",
            "timestamp": "2030-05-05T12:00:01.500Z",
            "message": reply,
        },
        {
            **base,
            "type": "user",
            "uuid": f"{MARK}-u3",
            "timestamp": "2030-05-05T12:00:02.000Z",
            "message": {"role": "user", "content": [result]},
            "toolUseResult": {f"/srv/{MARK}": MARK},
        },
        {**base, "type": "attachment", "attachment": {"type": "date", "text": MARK}},
        {**base, "type": "new-kind", "payload": [MARK], "note": MARK},
        f"not json {MARK}",
    ]


def run(tmp_path: Path, records: list[Any], **env: str) -> subprocess.CompletedProcess[str]:
    source = tmp_path / f"{SESSION}.jsonl"
    source.write_text("".join(f"{r if isinstance(r, str) else json.dumps(r)}\n" for r in records))
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(source), "--out", str(tmp_path / "out")],
        capture_output=True,
        text=True,
        env={"PATH": "", "HOME": str(tmp_path), **env},
    )


def test_the_fixture_holds_no_content_and_parses_the_same(tmp_path: Path) -> None:
    done = run(tmp_path, made_up())
    assert done.returncode == 0, done.stderr
    (written,) = (tmp_path / "out" / "2.1.355").glob("*.jsonl")
    text = written.read_text()
    assert MARK not in text and SESSION not in text and "2030" not in text
    session = written.stem
    records = [json.loads(line) for line in text.splitlines() if line.startswith("{")]
    assert {r["sessionId"] for r in records} == {session}
    assert records[0]["timestamp"] == "2026-01-01T00:00:00.000Z"
    assert records[1]["timestamp"] == "2026-01-01T00:00:01.500Z"
    call, other = records[1]["message"]["content"][1:]
    assert (call["name"], other["name"], call["input"]) == ("mcp__server__tool", "Tool", {})
    assert call["id"] == records[2]["message"]["content"][0]["tool_use_id"]
    source = Source(written.name, written, session, session, None, "main", None, None, 0, False)
    parsed = parse_source(source, 0, machine="desk")
    assert parsed.drift == {"unknown_record:new-kind": 1, "bad_line": 1}
    assert {e.name for e in parsed.events} >= {"usage.recorded", "tool.started", "tool.finished"}


def test_a_privacy_finding_writes_nothing(tmp_path: Path) -> None:
    done = run(tmp_path, made_up(), PRIVACY_LIST="assistant")
    assert done.returncode == 1 and "privacy check failed" in done.stderr
    assert not (tmp_path / "out").exists()


def test_a_fixture_is_never_replaced(tmp_path: Path) -> None:
    assert run(tmp_path, made_up()).returncode == 0
    again = run(tmp_path, made_up())
    assert again.returncode == 1 and "exists" in again.stderr


def test_no_version_writes_nothing(tmp_path: Path) -> None:
    done = run(tmp_path, [{"type": "user"}])
    assert done.returncode == 1 and not (tmp_path / "out").exists()


# scripts/make_antigravity_fixture.py.

AGY_SCRIPT = SCRIPT.with_name("make_antigravity_fixture.py")


def run_antigravity(home: AgyHome, out: Path, **env: str) -> subprocess.CompletedProcess[str]:
    call = {"name": "read_file", "args": {"Path": json.dumps(MARK), f"a {MARK}": MARK}}
    calls = [call, uses("edit_file", f"/srv/{MARK}/a"), uses("read_file", f"/srv/{MARK}/a")]
    own = {"name": f"{MARK}_tool", "args": {MARK: MARK}}
    rows = [
        prompt(0, 0, MARK) | {"account_email": MARK, f"{MARK} key": 1, "nested": {MARK: MARK}},
        response(1, 1, tool_calls=[*calls, own, MARK], content=MARK, thinking=MARK, model=MARK),
        row(2, "GENERIC", 2, "ERROR", content=MARK, error=MARK, truncated_fields=[MARK]),
        row(3, f"new {MARK}", 3, f"{MARK} x"),
    ]
    home.transcript(f"{MARK}-root", *rows)
    home.transcript(f"{MARK}-child", row(0, "SYSTEM_MESSAGE", 1, content=MARK))
    home.started(f"{MARK}-root", f"{MARK}-child", MARK)
    folder = home.path / "brain" / f"{MARK}-root"
    return subprocess.run(
        [sys.executable, str(AGY_SCRIPT), "--version", "1.6.4", str(folder), "--out", str(out)],
        capture_output=True,
        text=True,
        env={"PATH": "", "HOME": str(out), **env},
    )


def test_an_antigravity_fixture_holds_no_content(agy: AgyHome, tmp_path: Path) -> None:
    out = tmp_path / "out"
    done = run_antigravity(agy, out)
    assert done.returncode == 0, done.stderr
    written = [path for path in out.rglob("*") if path.is_file()]
    for path in written:
        assert MARK not in str(path.relative_to(out)) + path.read_text()
        assert "2026-12" not in path.read_text()
    harness = antigravity(out / "1.6.4")
    root, child = harness.sources()
    assert child.parent_run == root.run and len(written) == 3
    parsed = harness.parse(root, 0, machine="desk")
    assert [event.name for event in parsed.events] == [
        "session.started",
        "usage.recorded",
        *["tool.started"] * 5,
        "tool.finished",
    ]
    touches = harness.parse(
        root, 0, machine="desk", touches_since=at(0) - timedelta(days=400)
    ).touches
    # What names one file still does, and what is no path is no path.
    assert [touch.path for touch in touches] == ["/home/user/src/project/file1.txt"] * 2
    again = run_antigravity(agy, out)
    assert again.returncode == 1 and "exists" in again.stderr


def test_a_privacy_finding_writes_no_antigravity_fixture(agy: AgyHome, tmp_path: Path) -> None:
    done = run_antigravity(agy, tmp_path / "out", PRIVACY_LIST="planner_response")
    assert done.returncode == 1 and "privacy check failed" in done.stderr
    assert not (tmp_path / "out").exists()
