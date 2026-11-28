"""`vigil analyze`: what a session's transcripts record (tools, timings, tokens, subagents,
steering, failures and outcomes), without their content (`vigil.analysis`).

    vigil analyze ID [--full] [--json]
    vigil analyze --last [--cwd PATH] [--exclude ID]... [--full] [--json]

`--json` prints the report as `GET /api/v1/sessions/{id}/analysis` serves it, and `--full` adds
the detail lists. Without `--json`, a plain-text summary (`vigil.analysis.render`). The command
opens the index and scans, like the other reading commands; it does not need `vigil serve`.
"""

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Sequence

from vigil.analysis import load_report, summary_of
from vigil.analysis.render import render_session
from vigil.commands import find_session, open_index
from vigil.config import Config
from vigil.index.queries import SessionRow, list_sessions
from vigil.projects import project_for

_ALL_ROWS = 1_000_000_000
"""No limit: `--last` looks at every indexed session."""


def _excluded(rows: Sequence[SessionRow], exclude: Sequence[str]) -> set[str]:
    """The ids `exclude` names among `rows`: each value a full id or a unique prefix of one; a
    value that names none (or several) is ignored."""
    ids = [row.session_id for row in rows]
    found: set[str] = set()
    for value in (value.strip() for value in exclude):
        if not value:
            continue
        if value in ids:
            found.add(value)
            continue
        matches = [ident for ident in ids if ident.startswith(value)]
        if len(matches) == 1:
            found.add(matches[0])
    return found


def pick_last(
    conn: sqlite3.Connection, cwd: str | None, exclude: Sequence[str]
) -> tuple[SessionRow | None, bool]:
    """The newest session, and whether the project fallback was used.

    Every indexed session counts, archived ones and each session of a resume chain included,
    except those `exclude` names (`_excluded`). With `cwd`, only sessions whose working folder is
    exactly `cwd`; when there is none, the newest session of the project `cwd` belongs to
    (`vigil.projects.project_for`), and the flag is True. It is False when nothing matched."""
    rows = list_sessions(conn, include_archived=True, collapse_chains=False, limit=_ALL_ROWS)
    left = _excluded(rows, exclude)
    rows = [row for row in rows if row.session_id not in left]
    if cwd is None:
        return (rows[0] if rows else None), False
    exact = [row for row in rows if row.cwd == cwd]
    if exact:
        return exact[0], False
    key = project_for(cwd)[0]
    project = [row for row in rows if row.project_key == key]
    return (project[0], True) if project else (None, False)


def _misused(args: argparse.Namespace) -> str | None:
    """Why the options given do not go together, beyond what argparse checks; None when they do."""
    if args.last is False and (args.cwd is not None or args.exclude):
        return "--cwd and --exclude go with --last"
    if args.full and not args.json:
        return "--full adds the detail lists to --json; use both"
    return None


class AnalyzeCommand:
    name = "analyze"
    help = "Report what a session's transcript records (tools, time, tokens), without its content."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        # What to analyse: exactly one of these.
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument(
            "id", metavar="ID", nargs="?", help="session id, a unique id prefix, or its title"
        )
        target.add_argument(
            "--last", action="store_true", help="the session with the newest activity"
        )
        parser.add_argument(
            "--cwd",
            metavar="PATH",
            help="with --last: only sessions in this folder (made absolute, not resolved), else "
            "the newest of the project it belongs to",
        )
        parser.add_argument(
            "--exclude",
            metavar="ID",
            action="append",
            default=[],
            help="with --last: leave this session out (a full id or a unique prefix; repeatable)",
        )
        parser.add_argument("--full", action="store_true", help="with --json: add the detail lists")
        parser.add_argument("--json", action="store_true", help="print JSON, as the API serves it")

    def run(self, args: argparse.Namespace, config: Config) -> int:
        problem = _misused(args)
        if problem is not None:
            print(f"vigil analyze: {problem}", file=sys.stderr)
            return 2
        cwd = os.path.abspath(args.cwd) if args.cwd is not None else None
        conn = open_index(config)
        try:
            if args.last:
                row, fallback = pick_last(conn, cwd, args.exclude)
                if row is None:
                    where = f" in {cwd} or its project" if cwd is not None else ""
                    print(f"vigil: no session{where} to analyze", file=sys.stderr)
                    return 1
                if fallback:
                    print(
                        f"No session in {cwd}; showing the newest of project {row.project_label}.",
                        file=sys.stderr,
                    )
            else:
                row = find_session(conn, args.id)
                if row is None:
                    return 1
            try:
                report = load_report(conn, row)
            except OSError as error:
                print(
                    f"vigil: the transcript of {row.session_id} cannot be read: "
                    f"{error.strerror or error}",
                    file=sys.stderr,
                )
                return 1
        finally:
            conn.close()
        if args.json:
            print(json.dumps(report if args.full else summary_of(report), indent=2))
        else:
            print(render_session(report))
        return 0


COMMAND = AnalyzeCommand()
