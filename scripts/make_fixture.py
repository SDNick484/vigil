#!/usr/bin/env python3
"""Turn a Claude Code transcript into a test fixture that holds none of its content.

    scripts/make_fixture.py TRANSCRIPT [--out FOLDER]

Writes `FOLDER/<version>/<session id>.jsonl` (FOLDER is `tests/fixtures/transcripts` by default),
where the version is the one most records name, after `scripts/privacy_check.py` found nothing in
it. It never replaces a file, and only reads TRANSCRIPT.

It keeps what it knows to be safe and drops the rest:

* Kept: record and block types, the keys of a record, its message, and its usage, numbers, flags,
  versions, the names of Claude Code's own tools, and the names of its models.
* Replaced: ids by numbered ones (the same id stays the same), times so that the first is
  2026-01-01, folders, branches, and every other string.
* Emptied: every other object and list, such as tool inputs, tool results, and attachments.

Read the result before you commit it: a new version may keep text somewhere this does not expect.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from privacy_check import BUILTIN, load_terms, scan_lines

from vigil.harness.claude.events import tool_kind

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "transcripts"
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
FILLER = "x"

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")
_WORD = re.compile(r"[a-z][A-Za-z0-9_-]{0,39}")
_TYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}")
_VERSION = re.compile(r"\d{1,6}\.\d{1,6}\.\d{1,6}")
_MODEL = re.compile(r"<synthetic>|claude-[a-z]+(-\d{1,8}){0,4}(\[1m\])?")
_UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_WORD_KEYS = frozenset({"subtype", "role", "stop_reason", "toolDenialKind", "permissionMode"})
_ID_KEYS = frozenset(
    {
        "id",
        "uuid",
        "parentUuid",
        "logicalParentUuid",
        "leafUuid",
        "sessionId",
        "requestSessionId",
        "requestId",
        "messageId",
        "promptId",
        "agentId",
        "tool_use_id",
        "toolUseID",
        "parentToolUseID",
        "sourceToolAssistantUUID",
    }
)
_OPEN = frozenset(
    {"message", "content", "usage", "cache_creation", "server_tool_use", "compactMetadata"}
)
"""The keys whose object or list is gone through; any other is emptied."""


class Scrubber:
    def __init__(self) -> None:
        self._ids: dict[str, str] = {}
        self._first: datetime | None = None

    def ident(self, value: str) -> str:
        if value not in self._ids:
            number = len(self._ids) + 1
            if _UUID.fullmatch(value):
                made = f"00000000-0000-4000-8000-{number:012d}"
            else:
                prefix = value.partition("_")[0]
                made = f"{prefix if prefix in ('msg', 'toolu', 'req') else 'id'}_fixture{number}"
            self._ids[value] = made
        return self._ids[value]

    def time(self, value: str) -> str:
        try:
            at = datetime.fromisoformat(value)
            if self._first is None:
                self._first = at
            moved = EPOCH + (at - self._first)
        except ValueError, TypeError, OverflowError:
            return FILLER
        return moved.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def string(self, key: str, value: str, block: object) -> str:
        if key == "type":
            return value if _TYPE.fullmatch(value) else "other"
        if key in _WORD_KEYS:
            return value if _WORD.fullmatch(value) else FILLER
        if key in _ID_KEYS:
            return self.ident(value)
        if key == "timestamp":
            return self.time(value)
        if key == "version":
            return value if _VERSION.fullmatch(value) else FILLER
        if key == "model":
            return value if _MODEL.fullmatch(value) else "claude-model"
        if key == "cwd":
            return "/home/user/src/project"
        if key == "gitBranch":
            return "main"
        if key == "name" and block == "tool_use":
            if value.startswith("mcp__"):
                return "mcp__server__tool"
            return value if tool_kind(value) != "other" else "Tool"
        return FILLER

    def value(self, key: str, value: Any, block: object = None) -> Any:
        """`value`, found under `key` in an object of type `block`, without its content."""
        if isinstance(value, str):
            return self.string(key, value, block)
        if isinstance(value, dict):
            if key in _OPEN:
                return self.object(value)
            # An attachment's type tells what it is; the rest is what it holds.
            if key == "attachment" and isinstance(value.get("type"), str):
                return {"type": self.string("type", value["type"], None)}
            return {}
        if isinstance(value, list):
            if key in _OPEN:
                return [self.value(key, item) for item in value]
            return []
        return value

    def object(self, data: dict[str, Any]) -> dict[str, Any]:
        kind = data.get("type")
        return {
            key: self.value(key, item, kind) for key, item in data.items() if _KEY.fullmatch(key)
        }

    def line(self, line: str) -> str:
        try:
            record = json.loads(line)
        except ValueError, RecursionError:
            record = None
        if not isinstance(record, dict):
            return "not json"
        return json.dumps(self.object(record), separators=(",", ":"))


def version_of(lines: list[str]) -> str | None:
    """The version most of the scrubbed `lines` name."""
    found: Counter[str] = Counter()
    for line in lines:
        if line.startswith("{"):
            version = json.loads(line).get("version")
            if isinstance(version, str) and _VERSION.fullmatch(version):
                found[version] += 1
    return found.most_common(1)[0][0] if found else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--out", type=Path, default=OUT, help="the folder of version folders")
    args = parser.parse_args(argv)

    scrubber = Scrubber()
    # First, so that the file's name and the records' `sessionId` come out the same.
    session = scrubber.ident(args.transcript.stem)
    with args.transcript.open(encoding="utf-8", errors="replace") as handle:
        lines = [scrubber.line(line) for line in handle if line.strip()]
    version = version_of(lines)
    if version is None:
        print("make_fixture: no record names a version, so nothing was written", file=sys.stderr)
        return 1
    text = "".join(f"{line}\n" for line in lines)
    target = args.out / version / f"{session}.jsonl"
    rules = [*BUILTIN, *load_terms(dict(os.environ))]
    findings = list(scan_lines(target.name, enumerate(lines, 1), rules, text))
    if findings:
        for finding in findings:
            print(finding, file=sys.stderr)
        print("make_fixture: the privacy check failed, so nothing was written", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8") as out:
            out.write(text)
    except FileExistsError:
        print(f"make_fixture: {target} exists; move it away first", file=sys.stderr)
        return 1
    print(f"wrote {target}; read it before you commit it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
