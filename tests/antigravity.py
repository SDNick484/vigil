"""A made-up home folder of Antigravity CLI, laid out as `agy` 1.6.4 lays it out."""

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vigil.harness.antigravity import files

FIXTURES = Path(__file__).parent / "fixtures" / "antigravity" / "1.6.4"


def install_antigravity_fixtures(home: Path) -> None:
    """Put the recorded conversations into `home`."""
    shutil.copytree(FIXTURES, home, dirs_exist_ok=True)


def row(step: int, kind: str, second: int, status: str = "DONE", **fields: Any) -> dict[str, Any]:
    """A row of a transcript whose step began at that second of 2026-12-01T10:00."""
    at = f"2026-12-01T10:{second // 60:02}:{second % 60:02}Z"
    return {"step_index": step, "type": kind, "status": status, "created_at": at, **fields}


def prompt(step: int, second: int, text: str = "x") -> dict[str, Any]:
    content = f"<USER_REQUEST>{text}</USER_REQUEST><ADDITIONAL_METADATA>y</ADDITIONAL_METADATA>"
    return row(step, "USER_INPUT", second, content=content)


def response(step: int, second: int, *tools: str, **fields: Any) -> dict[str, Any]:
    """A response of the model that calls these tools."""
    calls = [{"name": name, "args": {}} for name in tools]
    given: dict[str, Any] = {"model": "gemini-model", "input_tokens": 10, "cache_read_tokens": 5}
    given |= {"output_tokens": 3} | ({"tool_calls": calls} if calls else {})
    return row(step, "PLANNER_RESPONSE", second, **(given | fields))


def uses(name: str, path: object, **given: object) -> dict[str, Any]:
    """A tool call that names a file. The value of every argument is a string that holds JSON."""
    return {"name": name, "args": {k: json.dumps(v) for k, v in {"Path": path, **given}.items()}}


def result(step: int, second: int, status: str = "DONE") -> dict[str, Any]:
    return row(step, "GENERIC", second, status, content="x")


class AgyHome:
    """The folder, and what a test has put in it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._put: dict[Path, bytes] = {}

    def put(self, path: Path, content: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        self._put[path] = content
        return path

    def forget(self, path: Path) -> None:
        path.unlink()
        del self._put[path]

    def transcript(
        self, conversation: str, *rows: dict[str, Any], modified: datetime | None = None
    ) -> Path:
        content = b"".join(json.dumps(one).encode() + b"\n" for one in rows)
        path = self.put(files.transcript(files.brain(self.path), conversation), content)
        if modified is not None:
            os.utime(path, (modified.timestamp(), modified.timestamp()))
        return path

    def started(self, parent: str, child: str, kind: str = "self") -> Path:
        """Say that the conversation `parent` started the subagent `child`."""
        data = {"conversationId": child, "subagentDescriptor": {"typeName": kind, "role": "x"}}
        return self.put(
            files.link(files.brain(self.path), parent, child), json.dumps(data).encode()
        )

    def presence(self, conversation: str) -> Path:
        """The lock file of a session, which nobody holds."""
        return self.put(self.path / "presence" / f"{conversation}.lock", b"")

    def check(self) -> None:
        found = {path: path.read_bytes() for path in self.path.rglob("*") if path.is_file()}
        assert found == self._put


def at(second: int) -> datetime:
    """That second of the minute the rows here are in."""
    return datetime(2026, 12, 1, 10, second // 60, second % 60, tzinfo=UTC)
