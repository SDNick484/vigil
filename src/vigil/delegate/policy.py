"""What `[delegate]` lets a worker do without asking: which repository it may work on, and which
commands it may run. The sandbox bounds a worker (`vigil.delegate.sandbox`); this decides what the
owner is asked about."""

import dataclasses
import hashlib
import json
import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from vigil.config import DelegateAllow, DelegateConfig
from vigil.delegate.workspace import DelegationError
from vigil.harness import Asked

type Answer = Literal["allow", "refuse", "ask"]

RULES: Mapping[str, str] = {
    "command-listed": "The command is on the list for this repository.",
    "command-not-listed": "The command is not on the list for this repository.",
    "shell-syntax": "The command holds shell syntax, or characters that vigil does not compare.",
    "mcp-tool": "It is a call to an MCP tool, and no list covers those.",
    "file-in-workspace": "It reads or edits files of the workspace only.",
    "file-access": "It is about a file outside the workspace, or one that vigil cannot place.",
    "unrecognized": "vigil does not know this kind of request.",
    "too-long": "The request is too long to be read.",
    "too-many": "The worker has asked too often in this run.",
}
"""Every rule that can decide a request, by its code. The code is what records hold."""

MAX_SHOWN = 20_000
"""The most characters a request may hold. The owner is to read all of it."""
_SYNTAX = re.compile(r"[;&|<>$`\\(){}\[\]*?~#!]")


def policy_hash(config: DelegateConfig) -> str:
    """A SHA-256 of all of `[delegate]`. It says nothing of what is in it but whether it changed."""
    text = json.dumps(
        dataclasses.asdict(config), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(text.encode()).hexdigest()


def entry_for(config: DelegateConfig, repo: Path, harness: str | None = None) -> DelegateAllow:
    """The entry that lets work on `repo` be delegated, to `harness` if given. Raises
    `DelegationError` when delegation is off or there is no such entry."""
    if not config.enabled:
        raise DelegationError("delegation is off: `delegate.enabled` is not true in the config")
    for entry in config.allow:
        if entry.repo.resolve() == repo.resolve():
            if harness is None or harness in entry.harnesses:
                return entry
            raise DelegationError(f"`[[delegate.allow]]` does not list {harness} for {repo.name}")
    raise DelegationError(f"no `[[delegate.allow]]` entry of the config is for {repo.name}")


def judge(
    asked: Asked | None, commands: Sequence[str], workspace: Path | None = None
) -> tuple[Answer, str]:
    """What to answer a request, and the code of the rule that says so (`RULES`). `workspace` is
    the folder the worker is contained in: a read or an edit of its files alone is allowed there
    (ADR 0011, point 4), and with no workspace every request about a file waits."""
    if asked is None:
        return "refuse", "unrecognized"
    if sum(len(name) + len(text) for name, text in asked.shown) > MAX_SHOWN:
        return "refuse", "too-long"
    if asked.kind == "mcp":
        return "ask", "mcp-tool"
    if asked.kind != "command" or asked.command is None:
        if workspace is not None and _all_inside(asked.paths, workspace):
            return "allow", "file-in-workspace"
        return "ask", "file-access"
    words = _words(asked.command)
    if words is None:
        return "ask", "shell-syntax"
    for command in commands:
        listed = command.split(" ")
        if words[: len(listed)] == listed:
            return "allow", "command-listed"
    return "ask", "command-not-listed"


def _all_inside(paths: Sequence[str], workspace: Path) -> bool:
    """Whether there is a path, and every one is absolute and, with its links followed as far as
    they exist now, in `workspace` and not in its `.git`: a hook written there would run later."""
    try:
        root = workspace.resolve(strict=True)
    except OSError:
        return False
    for text in paths:
        path = Path(text)
        if "\0" in text or not path.is_absolute():
            return False
        try:
            real = path.resolve()
        except OSError, RuntimeError:
            return False
        if real == root or not real.is_relative_to(root) or ".git" in real.relative_to(root).parts:
            return False
    return bool(paths)


def _words(line: str) -> list[str] | None:
    """The words of a command line that is one plain command, else None. Shell syntax counts inside
    quotes too: which shell will read the line is not known."""
    if not line.isprintable() or _SYNTAX.search(line):
        return None
    try:
        return shlex.split(line)
    except ValueError:
        return None
