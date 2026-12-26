"""CLI commands. Each module defines `COMMAND`, registered in `vigil.cli.COMMANDS`.

Shared by the commands that read the index: they open it, bring it up to date with an incremental
scan, and look sessions up the same way.
"""

import functools
import shlex
import sqlite3
import sys

from vigil.config import Config
from vigil.fleet.audit import Action, ActionName, AuditLog, policy_hash
from vigil.fleet.store import open_store
from vigil.harness import CLAUDE_CODE
from vigil.harness.adapters import claude_code, others
from vigil.harness.here import is_here
from vigil.index.db import connect
from vigil.index.queries import SessionRow, get_session
from vigil.index.scanner import ScanStats
from vigil.index.scanner import scan as scan_transcripts  # `scan` is the submodule's name
from vigil.paths import fleet_path, index_path
from vigil.peers import local_machine


def open_index(config: Config) -> sqlite3.Connection:
    """Open the index (creating it on first use) and scan the transcripts into it.

    The scan is incremental, so this is cheap when nothing changed.
    """
    return scan_index(config)[0]


def scan_index(config: Config) -> tuple[sqlite3.Connection, ScanStats]:
    """Open the index and scan the transcripts of every harness this machine has; return the
    connection and what the scan did."""
    conn = connect(index_path())
    stats = scan_transcripts(conn, claude_code(config.claude_home))
    for harness in filter(is_here, others(config)):
        more = scan_transcripts(conn, harness)
        stats = ScanStats(
            files_seen=stats.files_seen + more.files_seen,
            files_parsed=stats.files_parsed + more.files_parsed,
            sessions_updated=stats.sessions_updated + more.sessions_updated,
            errors=stats.errors + more.errors,
        )
    return conn, stats


def find_session(conn: sqlite3.Connection, ident: str) -> SessionRow | None:
    """The session `ident` names (id, unique id prefix or exact title); say so on stderr and
    return None when there is none."""
    row = get_session(conn, ident)
    if row is None:
        print(
            f"vigil: no session matches {ident!r} (unknown, or an ambiguous id prefix)",
            file=sys.stderr,
        )
    return row


def resume_command(row: SessionRow) -> str | None:
    """The shell command that resumes `row` by hand, in its folder; None for a session of another
    harness than Claude Code."""
    if row.harness != CLAUDE_CODE:
        return None
    command = f"claude --resume {row.session_id}"
    return f"cd {_quoted_folder(row.cwd)} && {command}" if row.cwd else command


def _quoted_folder(cwd: str) -> str:
    """`cwd` as one shell word. A leading `~`, which is how a hub holds a home folder
    (`vigil.push`), stays outside the quotes so that the shell expands it."""
    if cwd == "~":
        return cwd
    if cwd.startswith("~/"):
        return "~/" + shlex.quote(cwd[2:])
    return shlex.quote(cwd)


def audited(config: Config, name: ActionName, row: SessionRow) -> Action:
    """The context to take the action `name` on `row` in, asked for at a terminal
    (`vigil.fleet.audit`)."""
    audit = AuditLog(
        functools.partial(open_store, fleet_path()),
        local_machine(config),
        emit=config.fleet.enabled and config.mode != "hub",
    )
    return audit.action(
        name, actor="cli", policy=policy_hash(config), targets={"session": row.session_id}
    )
