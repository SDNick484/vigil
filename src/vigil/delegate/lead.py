"""Which Claude Code session runs this command: the lead. Its run is the parent of the worker's."""

import os

from vigil.config import Config
from vigil.delegate import procs
from vigil.fleet.events import Ident
from vigil.harness.adapters import claude_code

VARIABLE = "CLAUDE_CODE_SESSION_ID"
"""Claude Code sets it for the commands that a session runs, a subagent's included."""


def find(config: Config) -> str | None:
    """The lead's session id, or None when no Claude Code session started this command."""
    given = os.environ.get(VARIABLE)
    if given is not None and Ident().accepts(given):
        return given
    live = claude_code(config.claude_home).live() or {}
    sessions = {run.pid: run.session for run in live.values()}
    pid: int | None = os.getppid()
    while pid is not None and pid > 1:
        if pid in sessions:
            return sessions[pid]
        pid = procs.parent(pid)
    return None
