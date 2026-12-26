"""Which file one of Antigravity CLI's tool calls uses, from its arguments alone.

Seen with `agy` 1.6.4, where the value of every argument is a string that holds JSON:

- `read_file`, `write_file`, and `edit_file` name one file, `Path`, which was absolute each time.
  A transcript does not say which folder its session runs in, so any other path is left out.
- No argument says a line. `edit_file` has the old and the new text, and the file is not opened to
  look for them: it may have changed since.
- `write_file` can replace a file, and its result reads the same when it did, so nothing proves that
  the file is new. It is told as an edit.
- `run_command` does not say which folder the command runs in, so its command is not looked at.
- No other tool names a file."""

import json
from typing import NamedTuple

from vigil.harness import TouchOp
from vigil.harness.records import Record, absolute_path

_OPS: dict[str, TouchOp] = {"read_file": "read", "write_file": "edit", "edit_file": "edit"}


class Use(NamedTuple):
    """The file that a call uses."""

    path: str
    """Absolute."""
    op: TouchOp


def use_of(call: Record) -> Use | None:
    """What `call`, one of a response's, uses; None when that is no file, or not certain."""
    name, given = call.get("name"), call.get("args")
    op = _OPS.get(name) if isinstance(name, str) else None
    if op is None or not isinstance(given, dict) or not isinstance(given.get("Path"), str):
        return None
    try:
        path = absolute_path(json.loads(given["Path"]))
    except ValueError, RecursionError:
        return None
    return None if path is None else Use(path, op)
