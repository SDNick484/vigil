"""`vigil resume ID [--print]`: resume a session in its folder."""

import argparse
import os
import shlex
import sys

from vigil.commands import audited, find_session, open_index
from vigil.config import Config
from vigil.fleet.audit import AuditError
from vigil.harness.claude.cli import Capabilities, capabilities, live_sessions_or_none
from vigil.index.queries import SessionRow
from vigil.resume import (
    LIVE_UNKNOWN,
    ResumePlan,
    ResumeRefused,
    copy_note,
    execute,
    launch_live,
    plan_known_resume,
    plan_resume,
)


def describe(plan: ResumePlan) -> str:
    """What `plan` would run, as shell commands."""
    if plan.start is None:
        lines = ["Already running in the background; nothing to start."]
    else:
        lines = [f"Start:  cd {shlex.quote(plan.start_cwd)} && {shlex.join(plan.start)}"]
    lines.append(f"Attach: {shlex.join(plan.attach)}")
    if plan.terminal is not None:
        lines.append(f"Open:   {shlex.join(plan.terminal)}")
    return "\n".join(lines)


def said_to_go_on() -> bool:
    """Ask at the terminal whether to resume a session vigil could not tell is not running. Only
    a typed `y` or `yes` is a yes, and without a terminal there is no one to ask."""
    if not sys.stdin.isatty():
        return False
    print(f"vigil: {LIVE_UNKNOWN}.", file=sys.stderr)
    print("Resume anyway? [y/N] ", end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def decide(row: SessionRow, caps: Capabilities, config: Config) -> ResumePlan:
    """The plan for `vigil resume`, asking when whether the session is running cannot be told,
    and looking again once answered. Raises ResumeRefused."""

    def plan(*, confirmed: bool) -> ResumePlan:
        probed = live_sessions_or_none(caps)
        return plan_known_resume(
            row,
            caps,
            probed,
            config.claude_home,
            config.resume,
            os.environ,
            confirmed=confirmed,
        )[0]

    try:
        return plan(confirmed=False)
    except ResumeRefused as refused:
        if not refused.unknown or not said_to_go_on():
            raise
    return plan(confirmed=True)


class ResumeCommand:
    name = "resume"
    help = "Resume a session in its folder (refuses when it is open or its folder is gone)."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("id", metavar="ID", help="session id, a unique id prefix, or its title")
        parser.add_argument(
            "--print",
            action="store_true",
            dest="print_only",
            help="print the commands instead of running them",
        )

    def run(self, args: argparse.Namespace, config: Config) -> int:
        conn = open_index(config)
        try:
            row = find_session(conn, args.id)
            if row is None:
                return 1
            caps = capabilities()
            try:
                if args.print_only:
                    probed = live_sessions_or_none(caps)
                    live = launch_live(row.session_id, probed, config.claude_home)
                    plan = plan_resume(row, caps, live or {}, config.resume, os.environ)
                    if live is None:
                        print(f"vigil: {LIVE_UNKNOWN}.", file=sys.stderr)
                    print(describe(plan))
                    return 0
                with audited(config, "resume", row) as action:
                    plan = decide(row, caps, config)
                    action.allow()
                    launched = execute(plan, conn=conn)
            except ResumeRefused as refused:
                print(f"vigil: {refused.reason}", file=sys.stderr)
                return 2
            except AuditError as error:
                print(f"vigil: not resumed: {error}", file=sys.stderr)
                return 2
        finally:
            conn.close()
        if launched.terminal is None:
            print(f"No terminal available. Attach with: {launched.attach}")
        else:
            print(f"Opened a terminal. To attach yourself: {launched.attach}")
        if launched.copy_of is not None and launched.job is not None:
            print(copy_note(launched.job))
        return 0


COMMAND = ResumeCommand()
