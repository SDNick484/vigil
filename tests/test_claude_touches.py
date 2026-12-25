"""Which files, and which of their lines, Claude Code's tool calls used, as its transcripts tell it
(`vigil.harness.claude.touches`, through `Harness.parse`)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import install_fixture_transcripts
from vigil.harness import Harness, Source, Touch
from vigil.harness.adapters import claude_code
from vigil.harness.claude import events as claude_events

SESSION = "11111111-1111-4111-8111-111111111111"
CWD = "/home/user/src/app"
FILE = f"{CWD}/main.py"
START = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
SECRET = "marked-text"

type Lines = tuple[int, int] | None


class Transcript:
    """A session's transcript, written a record at a time, one second apart."""

    def __init__(self, home: Path) -> None:
        self.harness: Harness = claude_code(home)
        self.path = home / "projects" / "-home-user-src-app" / f"{SESSION}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.path.touch()
        self.records = 0
        self.add("user", message={"content": "placeholder"})

    @property
    def size(self) -> int:
        return self.path.stat().st_size

    def add(self, kind: str, **fields: Any) -> None:
        record = {
            "type": kind,
            "uuid": f"u-{self.records}",
            "timestamp": (START + timedelta(seconds=self.records)).isoformat(),
            "cwd": CWD,
            "sessionId": SESSION,
            "version": "2.1.312",
            **fields,
        }
        self.records += 1
        with self.path.open("ab") as handle:
            handle.write(json.dumps(record).encode() + b"\n")

    def call(self, tool: str, call_id: str = "c1", /, *, record: Any = None, **given: Any) -> None:
        block = {"type": "tool_use", "id": call_id, "name": tool, "input": given}
        self.add("assistant", message={"content": [block]}, **(record or {}))

    def result(
        self, result: Any = None, *, text: Any = "", error: bool = False, call_id: str = "c1"
    ) -> None:
        block: dict[str, Any] = {"type": "tool_result", "tool_use_id": call_id, "content": text}
        if error:
            block["is_error"] = True
        fields = {} if result is None else {"toolUseResult": result}
        self.add("user", message={"content": [block]}, **fields)

    def source(self) -> Source:
        (source,) = self.harness.sources()
        return source

    def touches(self, offset: int = 0, since: datetime | None = START) -> list[Touch]:
        return self.harness.parse(
            self.source(), offset, machine="desk", touches_since=since
        ).touches

    def told(self, offset: int = 0) -> list[tuple[str, str, Lines, bool | None]]:
        """Each touch as its path, operation, lines, and outcome."""
        return [short(touch) for touch in self.touches(offset)]


def short(touch: Touch) -> tuple[str, str, Lines, bool | None]:
    if touch.first_line is None or touch.last_line is None:
        return touch.path, touch.op, None, touch.ok
    return touch.path, touch.op, (touch.first_line, touch.last_line), touch.ok


@pytest.fixture
def transcript(tmp_path: Path) -> Transcript:
    return Transcript(tmp_path / "home")


def file_result(start: int, lines: int) -> dict[str, Any]:
    file = {"filePath": FILE, "content": SECRET, "startLine": start, "numLines": lines}
    return {"type": "text", "file": {**file, "totalLines": 900}}


def hunk(start: int, *lines: str) -> dict[str, Any]:
    return {"oldStart": start, "newStart": start, "lines": list(lines)}


# The tools that name a file.


def test_a_read_says_its_lines(transcript: Transcript) -> None:
    transcript.call("Read", file_path=FILE, offset=10, limit=5)
    transcript.result(file_result(10, 5))
    (touch,) = transcript.touches()
    assert touch == Touch(
        ts=START + timedelta(seconds=1),  # when the call was made, not when it ended
        harness="claude-code",
        session=SESSION,
        run=SESSION,
        call_id="c1",
        path=FILE,
        op="read",
        first_line=10,
        last_line=14,
        ok=True,
    )


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("7\tone\n8\t\n9\t1\tthree\n\nSome note", (7, 9)),
        ("     7\u2192one\n     8\u2192two", (7, 8)),
        ([{"type": "text", "text": "1\tone"}], (1, 1)),
        ("7\tone\n12\tnot the next line", (7, 7)),
        ("no numbers", None),
        ([{"type": "image", "source": {}}], None),
        ("", None),
    ],
)
def test_a_read_with_only_text_is_told_by_its_line_numbers(
    transcript: Transcript, text: Any, lines: Lines
) -> None:
    """A subagent's results have no `toolUseResult`."""
    transcript.call("Read", file_path=FILE)
    transcript.result(text=text)
    assert transcript.told() == [(FILE, "read", lines, True)]


def test_a_read_of_nothing_or_of_an_image_has_no_lines(transcript: Transcript) -> None:
    transcript.call("Read", file_path=FILE)
    transcript.result(file_result(1, 0))
    transcript.call("Read", "c2", file_path="pictures/../logo.png")
    transcript.result({"type": "image", "file": {"base64": ""}}, call_id="c2")
    assert transcript.told() == [
        (FILE, "read", None, True),
        (f"{CWD}/logo.png", "read", None, True),
    ]


def test_an_edit_says_the_lines_each_hunk_changed(transcript: Transcript) -> None:
    hunks = [
        hunk(3, " same", "-old", "+new", "+more", " same"),
        hunk(40, " same", "-gone", " same", "\\ No newline at end of file"),
        hunk(60, " same"),
    ]
    transcript.call("Edit", file_path=FILE, old_string=SECRET, new_string=SECRET)
    transcript.result({"filePath": FILE, "structuredPatch": hunks})
    assert transcript.told() == [(FILE, "edit", (4, 5), True), (FILE, "edit", (41, 41), True)]


def test_a_write_makes_a_file_or_edits_one(transcript: Transcript) -> None:
    transcript.call("Write", file_path=FILE, content="a\nb\nc")
    transcript.result({"type": "create", "structuredPatch": []})
    transcript.call("Write", "c2", file_path=FILE, content="a\nB\nc")
    transcript.result(
        {"type": "update", "structuredPatch": [hunk(1, " a", "-b", "+B")]}, call_id="c2"
    )
    transcript.call("Write", "c3", file_path=FILE, content="")
    transcript.result({"type": "create"}, call_id="c3")
    transcript.call("NotebookEdit", "c4", notebook_path=f"{CWD}/a.ipynb")
    transcript.result({"error": ""}, call_id="c4")
    assert transcript.told() == [
        (FILE, "create", (1, 3), True),
        (FILE, "edit", (2, 2), True),
        (FILE, "create", None, True),
        (f"{CWD}/a.ipynb", "edit", None, True),
    ]


@pytest.mark.parametrize("tool", ["Read", "Edit", "Write"])
def test_a_call_that_failed_has_no_lines(transcript: Transcript, tool: str) -> None:
    transcript.call(tool, file_path=FILE)
    transcript.result("Error: placeholder", text="1\tplaceholder", error=True)
    ((path, _, lines, ok),) = transcript.told()
    assert (path, lines, ok) == (FILE, None, False)


def test_a_running_call_names_its_file(transcript: Transcript) -> None:
    transcript.call("Read", "c1", file_path=FILE)
    transcript.call("Edit", "c2", file_path=FILE)
    transcript.call("Bash", "c3", command="cat main.py")  # what it reads is told when it succeeds
    transcript.call("WebFetch", "c4", url="https://example.com")
    assert transcript.told() == [(FILE, "read", None, None), (FILE, "edit", None, None)]


def test_the_search_tools(transcript: Transcript) -> None:
    transcript.call("Grep", "c1", pattern=SECRET)
    found = f"main.py:3:{SECRET}\nmain.py:4:{SECRET}\nlib/a.py:9:{SECRET}"
    transcript.result({"mode": "content", "content": found, "filenames": []}, call_id="c1")
    transcript.call("Glob", "c2", pattern="*.md")
    transcript.result({"filenames": [f"{CWD}/README.md", 7]}, call_id="c2")
    assert transcript.told() == [
        (FILE, "search", (3, 4), True),
        (f"{CWD}/lib/a.py", "search", (9, 9), True),
        (f"{CWD}/README.md", "search", None, True),
    ]


# The shell.


def shell_result(stdout: str = "", **more: Any) -> dict[str, Any]:
    return {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False, **more}


@pytest.mark.parametrize(
    ("command", "stdout", "told"),
    [
        ("sed -n '3,9p' main.py", "", [(FILE, "read", (3, 9), True)]),
        ("cd lib && head -4 a.py", "", [(f"{CWD}/lib/a.py", "read", (1, 4), True)]),
        # Where the end of the file is is not known, and that the file was read is.
        ("cat main.py", "", [(FILE, "read", None, True)]),
        ("tail -5 main.py", "", [(FILE, "read", None, True)]),
        ("sed -n '9,$p' main.py", "", [(FILE, "read", None, True)]),
        (f"grep -n {SECRET} main.py", f"3:{SECRET}", [(FILE, "search", (3, 3), True)]),
        ("rm old.py", "", [(f"{CWD}/old.py", "delete", None, True)]),
        ("make all", "main.py:3: placeholder", []),
    ],
)
def test_a_command_that_succeeded(
    transcript: Transcript, command: str, stdout: str, told: list[Any]
) -> None:
    transcript.call("Bash", command=command)
    transcript.result(shell_result(stdout))
    assert transcript.told() == told


def test_a_command_of_a_subagent_has_only_text(transcript: Transcript) -> None:
    """That text can hold more than the command printed, so no match is taken from it."""
    transcript.call("Bash", "c1", command="sed -n '3,9p' main.py")
    transcript.result(text="placeholder", call_id="c1")
    transcript.call("Bash", "c2", command="grep -rl placeholder main.py lib")
    transcript.result(text="lib/a.py\nShell cwd was reset to /home/user", call_id="c2")
    assert transcript.told() == [
        (FILE, "read", (3, 9), True),
        (FILE, "search", None, True),
        (f"{CWD}/lib", "search", None, True),
    ]


@pytest.mark.parametrize(
    ("result", "text", "error"),
    [
        (shell_result(interrupted=True), "", False),
        (shell_result(backgroundTaskId="b1"), "", False),
        (shell_result(persistedOutputPath="/tmp/placeholder"), "", False),
        (None, "Command running in background with ID: b1", False),
        (None, "Command was moved to the background", False),
        (None, "Command did not complete within its timeout", False),
        (None, "<persisted-output>\nOutput too large", False),
        ("Error: Exit code 1", "Exit code 1", True),
    ],
)
def test_a_command_that_may_not_have_shown_the_file(
    transcript: Transcript, result: Any, text: str, error: bool
) -> None:
    transcript.call("Bash", command="sed -n '3,9p' main.py")
    transcript.result(result, text=text, error=error)
    assert transcript.told() == []


def test_a_command_started_in_the_background(transcript: Transcript) -> None:
    transcript.call("Bash", command="cat main.py", run_in_background=True)
    transcript.result(text="placeholder")
    assert transcript.told() == []


def test_what_a_command_changed(transcript: Transcript) -> None:
    files = [
        {"filePath": FILE, "hunks": [hunk(8, "+new")]},
        {"filePath": f"{CWD}/new.py", "created": True, "hunks": [hunk(1, "+a", "+b")]},
        {"filePath": f"{CWD}/old.py", "deleted": True, "hunks": []},
    ]
    transcript.call("Bash", "c1", command="rm old.py")
    transcript.result(shell_result(bashEditDiff={"files": files}), call_id="c1")
    transcript.call("Bash", "c2", command="make")  # another command may have made these changes
    transcript.result(shell_result(bashEditDiff={"files": files, "shared": True}), call_id="c2")
    assert transcript.told() == [
        (FILE, "edit", (8, 8), True),
        (f"{CWD}/new.py", "create", (1, 2), True),
        (f"{CWD}/old.py", "delete", None, True),
    ]


# A call and its result are two records, which can come in two reads.


def test_a_result_finds_its_call_in_an_earlier_read(transcript: Transcript) -> None:
    transcript.call("Bash", "c1", command="sed -n '3,9p' main.py")
    transcript.call("Edit", "c2", file_path=FILE)
    offset = transcript.size
    transcript.result(shell_result(), call_id="c1")
    transcript.result("Error: placeholder", error=True, call_id="c2")
    assert transcript.told(offset) == [(FILE, "read", (3, 9), True), (FILE, "edit", None, False)]
    assert transcript.touches(offset)[0].ts == START + timedelta(seconds=1)


def test_a_call_far_back_is_found_and_one_too_far_is_not(
    transcript: Transcript, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript.call("Read", file_path=FILE)
    for _ in range(40):
        transcript.add("user", message={"content": "placeholder " * 20})
    offset = transcript.size
    transcript.result(file_result(1, 2))
    monkeypatch.setattr(claude_events, "LOOK_BACK", (300, 1_000, 10**6))
    assert transcript.told(offset) == [(FILE, "read", (1, 2), True)]
    monkeypatch.setattr(claude_events, "LOOK_BACK", (300, 1_000))
    assert transcript.told(offset) == []


@pytest.mark.parametrize("back", [1, 2, 3])
def test_the_look_back_may_start_anywhere(
    transcript: Transcript, monkeypatch: pytest.MonkeyPatch, back: int
) -> None:
    """At the first byte of the call's line too, and a byte to each side of it."""
    start = transcript.size
    transcript.call("Read", file_path=FILE)
    offset = transcript.size
    transcript.result(file_result(1, 2))
    monkeypatch.setattr(claude_events, "LOOK_BACK", (offset - start + 2 - back,))
    assert bool(transcript.told(offset)) == (back < 3)


def test_the_calls_a_fork_copied_are_not_its_own(transcript: Transcript) -> None:
    transcript.call("Read", file_path=FILE, record={"requestSessionId": "another"})
    offset = transcript.size
    transcript.result(file_result(1, 2))
    assert transcript.told() == transcript.told(offset) == []


# What is asked for, and what is never told.


def test_only_calls_since_the_time_given(
    transcript: Transcript, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript.call("Read", "c1", file_path=FILE)
    offset = transcript.size
    transcript.result(file_result(1, 2), call_id="c1")
    transcript.call("Read", "c2", file_path=FILE)
    later = START + timedelta(seconds=3)
    assert [touch.call_id for touch in transcript.touches(since=later)] == ["c2"]
    monkeypatch.setattr(claude_events, "LOOK_BACK", None)  # neither of these looks for a call
    assert transcript.touches(offset, since=None) == []
    assert [touch.call_id for touch in transcript.touches(offset, since=later)] == ["c2"]


def test_the_events_are_the_same_with_and_without_touches(tmp_path: Path) -> None:
    home = tmp_path / "home"
    install_fixture_transcripts(home)
    harness = claude_code(home)
    for source in harness.sources():
        without = harness.parse(source, 0, machine="desk")
        with_them = harness.parse(
            source, 0, machine="desk", touches_since=START - timedelta(days=90)
        )
        assert without.touches == []
        assert (without.events, without.offset, without.drift) == (
            with_them.events,
            with_them.offset,
            with_them.drift,
        )


def test_no_text_is_told(transcript: Transcript) -> None:
    transcript.call("Read", "c1", file_path=FILE)
    transcript.result(file_result(1, 2), text=f"1\t{SECRET}", call_id="c1")
    transcript.call("Bash", "c2", command=f"grep -n {SECRET} main.py")
    transcript.result(shell_result(f"3:{SECRET}"), call_id="c2")
    transcript.call("Edit", "c3", file_path=FILE, old_string=SECRET)
    transcript.result({"structuredPatch": [hunk(1, f"+{SECRET}")]}, call_id="c3")
    found = transcript.touches()
    assert len(found) == 3
    assert SECRET not in repr(found)


ODD: list[Any] = [
    None,
    7,
    True,
    "text",
    [],
    [[]],
    {},
    {"file": 1},
    {"file": {"startLine": -4, "numLines": 2}},
    {"file": {"startLine": 10**30, "numLines": 10**30}},
    {"file": {"startLine": True, "numLines": 1.5}},
    {"structuredPatch": [None, {"newStart": "1"}, {"newStart": 1, "lines": [None, 3, ""]}]},
    {"stdout": 3, "bashEditDiff": {"files": [None, {"filePath": 4}, {"filePath": "a\0b"}]}},
    {"filenames": {"a": 1}, "mode": "content", "content": 4},
]


@pytest.mark.parametrize("odd", ODD)
@pytest.mark.parametrize("tool", ["Read", "Edit", "Write", "NotebookEdit", "Bash", "Grep", "Glob"])
def test_a_shape_it_does_not_know_is_no_failure(
    transcript: Transcript, tool: str, odd: Any
) -> None:
    names = {"file_path": FILE, "notebook_path": FILE, "command": "cat main.py"}
    transcript.call(tool, "c1", **names)
    transcript.result(odd, text=odd, call_id="c1")
    transcript.call(tool, "c2", **dict.fromkeys(names, odd))
    transcript.result({}, call_id="c2")
    transcript.call(tool, "c3", **dict.fromkeys(names, "bad\0name"))
    transcript.call(tool, "c4", **dict.fromkeys(names, "bad\ud800name"))
    transcript.add(
        "assistant", message={"content": [{"type": "tool_use", "id": "c5", "name": odd}]}
    )
    transcript.call("Read", "last", file_path=FILE)
    assert transcript.touches()[-1].call_id == "last"


GOLDEN = Path(__file__).parent / "fixtures" / "map" / "claude-code-touches.json"


def test_the_touches_of_the_fixtures(tmp_path: Path) -> None:
    home = tmp_path / "home"
    install_fixture_transcripts(home)
    harness = claude_code(home)
    since = datetime(2026, 1, 1, tzinfo=UTC)
    found = {
        source.key: [
            [touch.call_id, touch.run, *short(touch)]
            for touch in harness.parse(source, 0, machine="desk", touches_since=since).touches
        ]
        for source in harness.sources()
    }
    found = {key: touches for key, touches in found.items() if touches}
    assert json.loads(json.dumps(found)) == json.loads(GOLDEN.read_text())
