"""Antigravity CLI as a worker: how it is started over the Agent Client Protocol (ACP), and what its
permission requests look like. Seen with `agy` 1.6.4 (`docs/research/spike-d-delegation.md`).

A request holds one tool call. A call to an MCP tool has the same `kind` as a shell command, so the
two are told apart by the keys of `rawInput`, which are Antigravity's own names and not ACP's. They
can change with any version. What has none of the shapes here is not recognized, and is refused."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from vigil.harness import Asked

_COMMAND = "CommandLine"
_MCP = ("ServerName", "ToolName", "Arguments")
_PATH = "Path"

type _Shown = tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class AntigravityLauncher:
    """`agy acp` speaks ACP on its standard input and output."""

    args: Sequence[str] = ("acp",)

    def asked(self, call: Mapping[str, object]) -> Asked | None:
        raw = call.get("rawInput")
        if not isinstance(raw, dict) or not all(isinstance(key, str) for key in raw):
            return None
        kind = call.get("kind")
        if kind == "execute":
            return _mcp(raw) if any(key in raw for key in _MCP) else _command(raw)
        if kind == "read" or kind == "edit":
            paths = _paths(call, raw)
            if paths is None:
                return None
            shown = (*(("path", path) for path in paths), *_rest(raw, _PATH), *_diffs(call))
            return Asked(kind, shown, paths=paths)
        return None


def _command(raw: Mapping[str, object]) -> Asked | None:
    line = raw.get(_COMMAND)
    if not isinstance(line, str) or not line.strip():
        return None
    return Asked("command", (("command", line), *_rest(raw, _COMMAND)), command=line)


def _mcp(raw: Mapping[str, object]) -> Asked | None:
    if not isinstance(raw.get("ServerName"), str) or not isinstance(raw.get("ToolName"), str):
        return None
    # Everything is shown, a command line among it: this is no command, whatever else it holds.
    return Asked("mcp", _rest(raw))


def _paths(call: Mapping[str, object], raw: Mapping[str, object]) -> tuple[str, ...] | None:
    """Every path that the call names, or None when it names none, or one that is no text."""
    found: list[object] = [raw[_PATH]] if _PATH in raw else []
    for key, wanted in (("locations", None), ("content", "diff")):
        entries = call.get(key)
        if entries is None:
            continue
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            return None
        found += [
            entry.get("path") for entry in entries if wanted is None or entry.get("type") == wanted
        ]
    paths = [path for path in found if isinstance(path, str) and path]
    return tuple(dict.fromkeys(paths)) if paths and len(paths) == len(found) else None


def _diffs(call: Mapping[str, object]) -> _Shown:
    content = call.get("content")
    entries = content if isinstance(content, list) else []
    return tuple(("new text", _text(e.get("newText"))) for e in entries if e.get("type") == "diff")


def _rest(raw: Mapping[str, object], *known: str) -> _Shown:
    return tuple((key, _text(value)) for key, value in sorted(raw.items()) if key not in known)


def _text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)
