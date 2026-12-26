#!/usr/bin/env python3
"""Turn Antigravity CLI conversations into test fixtures that hold none of their content.

    scripts/make_antigravity_fixture.py --version X.Y.Z CONVERSATION... [--out FOLDER]

CONVERSATION is a folder under `~/.gemini/antigravity-cli/brain/`. Its subagents' conversations,
beside it, are taken too. Writes `FOLDER/<version>/brain/...` as `agy` lays it out (FOLDER is
`tests/fixtures/antigravity` by default), after `scripts/privacy_check.py` found nothing in it. No
row says which version wrote it, so `--version` does: what `agy --version` said when the
conversation was made. It never replaces a file, and it only reads the transcripts and the link
files, never a database.

It keeps what it knows to be safe and drops the rest:

* Kept: row types, sources, and statuses, the keys of a row, numbers, flags, the names of
  Antigravity's own tools with the names of their arguments, and the names of its models.
* Replaced: ids by numbered ones (the same id stays the same), times so that the first is
  2026-01-01, the absolute path that a tool's `Path` names by a numbered one (the same path stays
  the same), and every other string. What a person typed keeps the tags around it.
* Left out: the arguments of any other tool, and every other object.

Read the result before you commit it: a new version may keep text somewhere this does not expect.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from make_fixture import FILLER, Scrubber
from privacy_check import BUILTIN, load_terms, scan_lines

from vigil.harness.antigravity import files

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "antigravity"
PROJECT = "/home/user/src/project"
WORKSPACE = f"file://{PROJECT}"
OWN_TOOLS = frozenset(
    {
        "ask_question",
        "call_mcp_tool",
        "edit_file",
        "invoke_subagent",
        "read_file",
        "run_command",
        "send_message",
        "write_file",
    }
)

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")
_CONSTANT = re.compile(r"[A-Z][A-Z_]{0,39}")
_MODEL = re.compile(r"gemini-[a-z0-9.-]{1,60}")
_VERSION = re.compile(r"\d{1,6}\.\d{1,6}\.\d{1,6}")
_TAG = re.compile(r"</?(?:USER_REQUEST|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>")


class RowScrubber:
    """Rows and link files without their content."""

    def __init__(self) -> None:
        self._scrubber = Scrubber()
        self._paths: dict[str, str] = {}

    def ident(self, value: str) -> str:
        return self._scrubber.ident(value)

    def _time(self, value: str) -> str:
        return self._scrubber.time(value).replace(".000Z", "Z")

    def _argument(self, key: str, value: object) -> str:
        """An argument's value, which is a string that holds JSON, without its content."""
        if key == "Path" and isinstance(value, str):
            try:
                path = json.loads(value)
            except ValueError, RecursionError:
                path = None
            if isinstance(path, str) and path.startswith("/"):
                made = f"{PROJECT}/file{len(self._paths) + 1}.txt"
                return json.dumps(self._paths.setdefault(path, made))
        return json.dumps(FILLER)

    def _call(self, call: object) -> dict[str, Any]:
        name = call.get("name") if isinstance(call, dict) else None
        given = call.get("args") if isinstance(call, dict) else None
        if name not in OWN_TOOLS or not isinstance(given, dict):
            return {"name": "tool", "args": {}}
        kept = {
            key: self._argument(key, value) for key, value in given.items() if _KEY.fullmatch(key)
        }
        return {"name": name, "args": kept}

    def _value(self, key: str, value: Any) -> Any:
        if key == "tool_calls" and isinstance(value, list):
            return [self._call(call) for call in value]
        if isinstance(value, bool | int | float) or value is None:
            return value
        if not isinstance(value, str):
            return [] if isinstance(value, list) else {}
        if key in ("type", "source", "status"):
            return value if _CONSTANT.fullmatch(value) else "OTHER"
        if key == "created_at":
            return self._time(value)
        if key == "model":
            return value if _MODEL.fullmatch(value) else "gemini-model"
        if key == "content":
            return FILLER.join(_TAG.findall(value)) or FILLER
        return FILLER

    def row(self, line: str) -> str:
        try:
            row = json.loads(line)
        except ValueError, RecursionError:
            row = None
        if not isinstance(row, dict):
            return "not json"
        kept = {key: self._value(key, value) for key, value in row.items() if _KEY.fullmatch(key)}
        return json.dumps(kept, separators=(",", ":"))

    def link(self, text: str) -> str:
        data = json.loads(text)
        kind = data.get("subagentDescriptor", {}).get("typeName")
        state = str(data.get("state"))
        return json.dumps(
            {
                "conversationId": self.ident(str(data.get("conversationId"))),
                "subagentDescriptor": {
                    "typeName": "self" if kind == "self" else "agent",
                    "role": FILLER,
                },
                "state": state if _CONSTANT.fullmatch(state) else "OTHER",
                "spawnStepIndex": int(data.get("spawnStepIndex", 0)),
                "workspaceUris": [WORKSPACE],
            },
            indent=1,
        )


def scrub(conversations: list[Path]) -> dict[Path, str]:
    """The files of `conversations` and of their subagents, by path below `brain`, scrubbed."""
    scrubber = RowScrubber()
    found: dict[Path, str] = {}
    left = [(path.parent, path.name) for path in conversations]
    while left:
        folder, conversation = left.pop(0)
        transcript = files.transcript(Path(), scrubber.ident(conversation))
        if transcript in found:
            continue
        text = files.transcript(folder, conversation).read_text("utf-8", errors="replace")
        rows = [scrubber.row(line) for line in text.splitlines() if line.strip()]
        found[transcript] = "".join(f"{row}\n" for row in rows)
        for child in files.children(folder, conversation):
            link = files.link(folder, conversation, child)
            target = files.link(Path(), scrubber.ident(conversation), scrubber.ident(child))
            found[target] = scrubber.link(link.read_text("utf-8")) + "\n"
            left.append((folder, child))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("conversations", type=Path, nargs="+", metavar="CONVERSATION")
    parser.add_argument("--version", required=True, help="the agy version that made them")
    parser.add_argument("--out", type=Path, default=OUT, help="the folder of version folders")
    args = parser.parse_args(argv)
    if not _VERSION.fullmatch(args.version):
        parser.error("--version must look like 1.6.4")

    found = scrub(args.conversations)
    rules = [*BUILTIN, *load_terms(dict(os.environ))]
    findings = [
        finding
        for path, text in found.items()
        for finding in scan_lines(str(path), enumerate(text.splitlines(), 1), rules, text)
    ]
    if findings:
        for finding in findings:
            print(finding, file=sys.stderr)
        print("the privacy check failed, so nothing was written", file=sys.stderr)
        return 1
    folder = args.out / args.version / "brain"
    if taken := [path for path in found if (folder / path).exists()]:
        print(f"{folder / taken[0]} exists; move it away first", file=sys.stderr)
        return 1
    for path, text in found.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text, encoding="utf-8")
    print(f"wrote {len(found)} files under {folder}; read them before you commit them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
