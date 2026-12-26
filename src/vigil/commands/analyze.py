"""`vigil analyze`: what a session's transcripts record (tools, timings, tokens, subagents,
steering, failures and outcomes), without their content (`vigil.analysis`).

    vigil analyze ID [--full] [--json]
    vigil analyze --last [--cwd PATH] [--exclude ID]... [--full] [--json]
    vigil analyze --project KEY [--since WHEN] [--until WHEN] [--json]
    vigil analyze --project --cwd PATH [--since WHEN] [--until WHEN] [--json]
    vigil analyze --print-skill

`--json` prints the report as `GET /api/v1/sessions/{id}/analysis` (or, for a project,
`GET /api/v1/analysis`) serves it, and `--full` adds a session's detail lists. Without `--json`,
plain text (`vigil.analysis.render`). The command
opens the index and scans, like the other reading commands; it does not need `vigil serve`.
`--print-skill` prints the `session-retro` skill (`vigil.skills`) and does nothing else: the
author installs it by redirecting that into a skills folder; vigil never writes it anywhere.
"""

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import resources

from vigil.analysis import NotAnalysed, load_report, project_report, summary_of
from vigil.analysis.project import DEFAULT_SINCE, parse_when
from vigil.analysis.records import clean_name
from vigil.analysis.render import render_project, render_session
from vigil.commands import find_session, open_index
from vigil.config import Config
from vigil.harness import CLAUDE_CODE
from vigil.index.queries import SessionRow, list_projects, list_sessions
from vigil.projects import project_for

_ALL_ROWS = 1_000_000_000
"""No limit: `--last` looks at every indexed session."""

_SKILL = "session-retro/SKILL.md"
"""The skill `--print-skill` prints, inside the `vigil.skills` package."""

_OPTIONS = ("cwd", "exclude", "since", "until", "full", "json")
"""The options besides the target, which `--print-skill` takes none of."""


def skill_text() -> str:
    """The `session-retro` skill, exactly as packaged."""
    return resources.files("vigil.skills").joinpath(_SKILL).read_text(encoding="utf-8")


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
    """The newest Claude Code session, and whether the project fallback was used.

    Every such indexed session counts, archived ones and each session of a resume chain included,
    except those `exclude` names (`_excluded`). With `cwd`, only sessions whose working folder is
    exactly `cwd`; when there is none, the newest session of the project `cwd` belongs to
    (`vigil.projects.project_for`), and the flag is True. It is False when nothing matched."""
    rows = list_sessions(conn, include_archived=True, collapse_chains=False, limit=_ALL_ROWS)
    left = _excluded(rows, exclude)
    rows = [row for row in rows if row.harness == CLAUDE_CODE and row.session_id not in left]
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
    if args.print_skill:
        given = [f"--{name}" for name in _OPTIONS if getattr(args, name) not in (None, False, [])]
        if given:
            return f"--print-skill takes no other option ({', '.join(given)})"
        return None
    project = args.project is not None
    if args.cwd is not None and not (args.last or project):
        return "--cwd goes with --last or --project"
    if args.exclude and not args.last:
        return "--exclude goes with --last"
    if (args.since is not None or args.until is not None) and not project:
        return "--since and --until go with --project"
    if project and args.full:
        return "--full adds a session's detail lists; a project report has none"
    if project and args.project and args.cwd is not None:
        return "--project takes a KEY or --cwd PATH, not both"
    if project and not args.project and args.cwd is None:
        return "--project needs a KEY, or --cwd PATH for the project that folder belongs to"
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
        target.add_argument(
            "--project",
            metavar="KEY",
            nargs="?",
            const="",
            help="a project's sessions side by side: a project key, or a label only one project "
            "has (any case); with no KEY, the project --cwd belongs to",
        )
        target.add_argument(
            "--print-skill",
            action="store_true",
            help="print the session-retro skill for Claude Code, to install by hand, and exit",
        )
        parser.add_argument(
            "--cwd",
            metavar="PATH",
            help="with --last: only sessions in this folder (made absolute, not resolved), else "
            "the newest of the project it belongs to; with --project: that project",
        )
        parser.add_argument(
            "--exclude",
            metavar="ID",
            action="append",
            default=[],
            help="with --last: leave this session out (a full id or a unique prefix; repeatable)",
        )
        parser.add_argument(
            "--since",
            metavar="WHEN",
            help=f"with --project: the window's start, 14d, 36h or an ISO 8601 date or time "
            f"(default {DEFAULT_SINCE})",
        )
        parser.add_argument(
            "--until", metavar="WHEN", help="with --project: the window's end (default now)"
        )
        parser.add_argument("--full", action="store_true", help="with --json: add the detail lists")
        parser.add_argument("--json", action="store_true", help="print JSON, as the API serves it")

    def run(self, args: argparse.Namespace, config: Config) -> int:
        problem = _misused(args)
        if problem is not None:
            print(f"vigil analyze: {problem}", file=sys.stderr)
            return 2
        if args.print_skill:
            sys.stdout.write(skill_text())
            return 0
        cwd = os.path.abspath(args.cwd) if args.cwd is not None else None
        if args.project is not None:
            return _run_project(args, config, cwd)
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
            except NotAnalysed as refused:
                print(f"vigil: {refused}", file=sys.stderr)
                return 1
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


def _now() -> datetime:
    return datetime.now(UTC)


def resolve_project(conn: sqlite3.Connection, text: str) -> tuple[str | None, list[str]]:
    """The project key `text` names: a key exactly, else the one project whose label equals it
    regardless of case. `(None, keys)` when the label is ambiguous, `(None, [])` when nothing
    matches."""
    projects = list_projects(conn)
    if any(project.project_key == text for project in projects):
        return text, []
    folded = text.casefold()
    keys = [project.project_key for project in projects if project.label.casefold() == folded]
    return (keys[0], []) if len(keys) == 1 else (None, keys)


def _run_project(args: argparse.Namespace, config: Config, cwd: str | None) -> int:
    """`vigil analyze --project`: the window parsed (a bad one is exit 2, like a usage error),
    the project resolved, its report printed; exit 1 when there is no such project."""
    now = _now()
    try:
        since = parse_when(args.since if args.since is not None else DEFAULT_SINCE, now)
        until = parse_when(args.until, now) if args.until is not None else None
    except ValueError as error:
        print(f"vigil analyze: {error}", file=sys.stderr)
        return 2
    if until is not None and until < since:
        print("vigil analyze: --until is before --since", file=sys.stderr)
        return 2
    conn = open_index(config)
    try:
        if args.project:
            key, ambiguous = resolve_project(conn, args.project)
            asked = f"project {args.project!r}"
        else:
            key, ambiguous = project_for(cwd)[0], []
            asked = f"project {key!r} (the project of {cwd})"
        if ambiguous:
            listed = ", ".join(clean_name(found) for found in ambiguous)
            print(
                f"vigil: more than one project is labelled {args.project!r}; give its key: "
                f"{listed}",
                file=sys.stderr,
            )
            return 1
        report = project_report(conn, key, since, until) if key is not None else None
    finally:
        conn.close()
    if report is None:
        print(f"vigil: no {asked} to analyze", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2) if args.json else render_project(report))
    return 0
