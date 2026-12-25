"""Whether a live session that has stopped is waiting on a person, and for what (`waiting_on`).

`claude agents --json` says whether a live session is `busy`; a session that is not busy looks
the same whether its turn ended an hour ago, it is stopped at a permission prompt, or it asked a
question. The end of its transcript tells those apart:

- `question`: the last main-chain record is an assistant message whose last tool call is
  `AskUserQuestion` and has no result yet;
- `permission`: the last main-chain record is an assistant message with another tool call that has
  no result yet;
- `reply`: the last main-chain record is an assistant message with no tool call (its turn ended).

Main-chain records are `user` and `assistant` records that are neither sidechain nor meta records
(`vigil.harness.claude.transcript`); every other record (system, attachments, snapshots, titles) is
skipped. The assistant message is the run of assistant records after the last `user` one, which must
all carry the same `message.id`.

Claude Code's registry file for the process (`vigil.harness.claude.live`) says what a waiting
session waits for (`waitingFor`), and it has the first word (`with_registry`): a permission prompt
or a question is one, whatever the transcript shows, and anything else (`dialog open`, a menu the
owner opened) is no wait on a person. A registry status of `shell` (the turn is over and a
background shell still runs) counts as idle.

Without that, the live session has the last word, as Claude Code itself knows what it shows. From
2.1.325 it reports `status: "waiting"` while a dialog such as a permission prompt or a question is
open (`LiveSession.waiting`), and `busy` while a tool runs. So `permission` and `question` need
the session to be waiting, and `reply` needs it not to be: a pending tool call in a session that
says it is idle is not taken for a prompt. A busy session never has a label.

When in doubt the answer is None: the session is busy or not live, the last main-chain record is
the user's (a tool result too), the last line has no newline yet (Claude Code may be writing it),
a line in the part read is not JSON, the message does not fit in the last `TAIL_BYTES` bytes, or
anything is not recognised. Only that tail is read, on demand; nothing but the label is kept, in
a small in-memory cache keyed by the file's path, size and modification time.
"""

import json
import os
import stat
import threading
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from vigil.harness.claude.cli import LiveSession
from vigil.harness.claude.live import LiveRun, read_registry
from vigil.index.queries import WaitingOn

TAIL_BYTES = 128 * 1024
"""Most bytes read from the end of a transcript."""

QUESTION_TOOL = "AskUserQuestion"
"""The tool Claude Code asks the person a question with."""

NEEDS_YOU: frozenset[WaitingOn] = frozenset({"permission", "question"})
"""The labels that mean a session is stopped until a person acts (a finished turn, `reply`, is
the normal resting state)."""

LABELS: dict[WaitingOn, str] = {
    "permission": "needs permission",
    "question": "asked a question",
    "reply": "waiting for your reply",
}
"""What the pages say for each label."""

_CACHE_SIZE = 512
_cache: dict[tuple[str, int, int], WaitingOn | None] = {}
_cache_lock = threading.Lock()


def needs_you(label: WaitingOn | None) -> bool:
    """Whether `label` means the session is stopped until a person acts."""
    return label in NEEDS_YOU


def with_registry(
    claude_home: Path,
    live: dict[str, LiveSession],
    previous: Mapping[str, LiveRun] | None = None,
) -> tuple[dict[str, LiveSession], Mapping[str, LiveRun] | None]:
    """`live` with `waiting_for` set from the registry files under `claude_home`, and the runs
    read, to pass as `previous` the next time: a file that is being written then keeps its last
    good value (`vigil.harness.claude.live.read_registry`). When the registry cannot be listed,
    `live` and `previous` as given."""
    if not live:
        return live, previous
    runs = read_registry(claude_home, previous=previous)
    if runs is None:
        return live, previous
    found = {
        session_id: replace(session, waiting_for=run.waiting_on)
        if (run := runs.get(session_id)) is not None
        else session
        for session_id, session in live.items()
    }
    return found, runs


def waiting_on(path: Path, live: LiveSession | None) -> WaitingOn | None:
    """What the live session `live`, whose transcript is `path`, waits for from a person; None
    when it is not live, busy, or that cannot be told (see the module's docstring)."""
    if live is None or live.busy:
        return None
    if live.waiting_for is not None:
        said = cast(WaitingOn, live.waiting_for)
        return said if said in NEEDS_YOU else None
    found = transcript_end(path)
    if found in NEEDS_YOU:
        return found if live.waiting else None
    if found == "reply" and not live.waiting:
        return found
    return None


def transcript_end(path: Path) -> WaitingOn | None:
    """What the end of the transcript at `path` shows the session waiting for, from the file
    alone (`classify_tail` on its last `TAIL_BYTES` bytes); None when it cannot be read."""
    try:
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            key = (str(path), info.st_size, info.st_mtime_ns)
            with _cache_lock:
                if key in _cache:
                    return _cache[key]
            start = max(0, info.st_size - TAIL_BYTES)
            handle.seek(start)
            data = handle.read(TAIL_BYTES)
    except OSError:
        return None
    found = classify_tail(data, whole=start == 0)
    with _cache_lock:
        if len(_cache) >= _CACHE_SIZE:
            _cache.clear()
        _cache[key] = found
    return found


def clear_cache() -> None:
    """Forget the labels worked out so far (for tests)."""
    with _cache_lock:
        _cache.clear()


def classify_tail(data: bytes, *, whole: bool) -> WaitingOn | None:
    """The label the transcript tail `data` shows, from the file alone. `whole` says `data` is
    the entire file; otherwise its first line is taken to be cut off and is not read."""
    if not data.endswith(b"\n"):
        return None
    lines = data.split(b"\n")[:-1]
    if not whole:
        lines = lines[1:]
    message_id: object = None
    tools: list[str] = []  # the message's tool calls, last first
    seen = False
    for line in reversed(lines):
        if not line.strip():
            continue
        record = _decode(line)
        if record is None:
            return None
        kind = record.get("type")
        if kind not in ("user", "assistant"):
            continue
        if record.get("isSidechain") is True or record.get("isMeta") is True:
            continue
        if kind == "user":
            break
        message = record.get("message")
        if not isinstance(message, dict):
            return None
        if seen and message.get("id") != message_id:
            return None
        message_id = message.get("id")
        seen = True
        names = _tool_calls(message.get("content"))
        if names is None:
            return None
        tools.extend(reversed(names))
    else:
        if not whole:
            return None  # the message may go on above the part read
    if not seen:
        return None  # the last main-chain record is the user's, or there is none
    if not tools:
        return "reply"
    return "question" if tools[0] == QUESTION_TOOL else "permission"


def _tool_calls(content: Any) -> list[str] | None:
    """The names of the `tool_use` blocks in an assistant record's content, in order; None when
    the content is not a string or a list of blocks, or a tool call has no name."""
    if isinstance(content, str):
        return []
    if not isinstance(content, list):
        return None
    names: list[str] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = block.get("name")
        if not isinstance(name, str) or not name:
            return None
        names.append(name)
    return names


def _decode(line: bytes) -> dict[str, Any] | None:
    try:
        record = json.loads(line.decode("utf-8", errors="replace"))
    except ValueError, RecursionError:
        return None
    return record if isinstance(record, dict) else None
