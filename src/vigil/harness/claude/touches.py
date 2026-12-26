"""Which files, and which of their lines, one of Claude Code's tool calls used.

Everything here is a pure function of the call and its result, which hold file text, commands, and
search patterns: a `Use` holds none of them. A result of a shape not known here tells less, and is
never an error. What is not sure is left out, or has no lines."""

import posixpath
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple

from vigil.harness import TouchOp
from vigil.touches import shell

type _Fields = dict[str, Any]
type _Lines = tuple[int, int] | None

_MOST = 10**9
"""No file has this many lines."""
_EDITORS = {"Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}
_NUMBERED = re.compile(r" *([0-9]{1,9})[\t\u2192]")
"""How a line of a file begins in the text of a Read's result."""
_NOT_DONE = re.compile(
    r"Command (running in background|was moved to the background|did not complete)"
)
_CUT = ("<persisted-output>", "[\u2026")
"""How the text of a command's result begins when not all it printed was shown."""


@dataclass(frozen=True, slots=True)
class Call:
    """One tool call. It holds the tool's arguments, so it is never stored."""

    id: str
    tool: str
    given: _Fields
    cwd: str | None
    at: datetime


class Use(NamedTuple):
    """One file that a call used."""

    path: str
    """Absolute."""
    op: TouchOp
    lines: _Lines
    ok: bool | None


def _fields(value: object) -> _Fields:
    return value if isinstance(value, dict) else {}


def _items(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < _MOST else None


def _place(path: object, cwd: str | None) -> str | None:
    """`path` from `cwd`, without `.` and `..`; None when it is relative to nowhere."""
    if not isinstance(path, str) or not path:
        return None
    if not path.startswith("/"):
        if cwd is None or not cwd.startswith("/"):
            return None
        path = f"{cwd}/{path}"
    return "/" + posixpath.normpath(path).lstrip("/")


def _text(content: object) -> str:
    """The text of a result as the model saw it."""
    if isinstance(content, str):
        return content
    texts = (_fields(block).get("text") for block in _items(content))
    return "".join(text for text in texts if isinstance(text, str))


def _numbered(text: str) -> _Lines:
    """The lines that `text`, the text of a Read's result, shows: it begins with them, and each
    says its number. What the file itself holds cannot add to them, only a run that goes on by one
    can."""
    first = last = 0
    for line in text.split("\n"):
        match = _NUMBERED.match(line)
        if match is None or (last and int(match[1]) != last + 1):
            break
        last = int(match[1])
        first = first or last
    return (first, last) if first else None


def _read_lines(result: _Fields, text: str) -> _Lines:
    if not result:
        return _numbered(text)
    file = _fields(result.get("file"))
    start, lines = _count(file.get("startLine")), _count(file.get("numLines"))
    return (max(1, start), max(1, start) + lines - 1) if start is not None and lines else None


def _changed(hunk: _Fields) -> _Lines:
    """The lines a hunk changed, without the ones around them, as the new file counts them."""
    line = _count(hunk.get("newStart"))
    if line is None:
        return None
    first: int | None = None
    last = 0
    for text in _items(hunk.get("lines")):
        mark = text[:1] if isinstance(text, str) else ""
        if mark == "\\":  # "\ No newline at end of file"
            continue
        if mark in ("+", "-"):
            first = line if first is None else first
            last = line
        if mark != "-":
            line += 1
    return None if first is None else (max(1, first), max(1, last))


def _edits(path: str, op: TouchOp, hunks: object) -> list[Use]:
    """One use for each hunk, or one with no lines when no hunk says any."""
    changed = [lines for hunk in _items(hunks) if (lines := _changed(_fields(hunk))) is not None]
    if not changed:
        return [Use(path, op, None, True)]
    return [Use(path, op, lines, True) for lines in changed]


def _placed(found: Iterable[shell.Access], cwd: str | None) -> Iterator[Use]:
    for access in found:
        path = _place(access.path, cwd)
        if path is not None:
            # Lines up to the end of the file, or counted from it, are not known: a file may have
            # changed since, so it is not looked at.
            first, last = access.first, access.last
            if first is None or first < 1 or last is None:
                yield Use(path, access.op, None, True)
            else:
                yield Use(path, access.op, (first, last), True)


def _command(call: Call, result: _Fields, text: str) -> list[Use]:
    """What a command that succeeded used. Without `result`, as in a subagent's transcript, `text`
    may hold more than what the command printed, so it is not looked at for matches."""
    command = call.given.get("command")
    if (
        not isinstance(command, str)
        or call.given.get("run_in_background") is True
        or result.get("interrupted") is True
        or result.get("backgroundTaskId") is not None
        or (not result and _NOT_DONE.match(text))
    ):
        return []
    diff = _fields(result.get("bashEditDiff"))
    changed: list[Use] = []
    # A shared diff can hold what another command changed that ran at the same time.
    for file in [] if diff.get("shared") is True else map(_fields, _items(diff.get("files"))):
        path = _place(file.get("filePath"), call.cwd)
        if path is None:
            continue
        if file.get("deleted") is True:
            changed.append(Use(path, "delete", None, True))
        else:
            op: TouchOp = "create" if file.get("created") is True else "edit"
            changed += _edits(path, op, file.get("hunks"))
    is_cut = (
        result.get("persistedOutputPath") is not None
        or result.get("unsavedOutputNote") is not None
        or (not result and text.startswith(_CUT))
    )
    stdout = result.get("stdout")
    found = shell.accesses(command, stdout if isinstance(stdout, str) and not is_cut else None)
    told = {use.path for use in changed}
    return [
        use
        for use in _placed(found, call.cwd)
        if not (is_cut and use.op == "read") and not (use.op == "delete" and use.path in told)
    ] + changed


def _search(call: Call, result: _Fields) -> list[Use]:
    """What the Grep and Glob tools found."""
    content = result.get("content")
    if result.get("mode") == "content" and isinstance(content, str):
        found = shell.printed_matches(content, has_numbers=True)
    else:
        names = [name for name in _items(result.get("filenames")) if isinstance(name, str)]
        found = shell.printed_matches("\n".join(names), lists_files=True)
    return list(_placed(found, call.cwd))


def while_running(call: Call) -> list[Use]:
    """What a call that has no result yet uses, as far as its arguments say."""
    op: TouchOp = "read" if call.tool == "Read" else "edit"
    name = "file_path" if call.tool == "Read" else _EDITORS.get(call.tool)
    path = None if name is None else _place(call.given.get(name), call.cwd)
    return [] if path is None else [Use(path, op, None, None)]


def when_done(call: Call, *, failed: bool, content: object, result: object) -> list[Use]:
    """What a call used, from the `content` of its result and, when the transcript has it, the
    record's `toolUseResult`. A command or a search that failed tells nothing."""
    details = _fields(result)
    if failed or details.get("staged") is True:
        return [use._replace(ok=False) for use in while_running(call)]
    if call.tool == "Bash":
        return _command(call, details, _text(content))
    if call.tool in ("Grep", "Glob"):
        return _search(call, details)
    uses = [use._replace(ok=True) for use in while_running(call)]
    if not uses:
        return []
    path = uses[0].path
    if call.tool == "Read":
        return [Use(path, "read", _read_lines(details, _text(content)), True)]
    if call.tool == "Write" and details.get("type") == "create":
        written = _text(call.given.get("content"))
        lines = len(written.removesuffix("\n").split("\n"))
        return [Use(path, "create", (1, lines) if written else None, True)]
    return _edits(path, "edit", details.get("structuredPatch"))
