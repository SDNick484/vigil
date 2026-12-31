"""`vigil delegate`: hand a task to a contained worker, answer what it asks, and take or discard its
work (`vigil.delegate`).

On a hub every verb is refused before anything that could start or answer a worker is imported, so
those imports are inside the functions here."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from vigil.config import WORKERS, Config
from vigil.paths import fleet_path

if TYPE_CHECKING:
    from vigil.delegate.ledger import Books, Run

KINDS = ("tests", "refactor", "docs", "review", "research", "other")
DEPTH = "VIGIL_DELEGATE_DEPTH"
"""Set in a worker's environment (`vigil.delegate.sandbox.SET`)."""
ACTOR = "cli"
MAX_TITLE = 120
REFUSED = 2


def _repository(given: str | None) -> Path:
    """The top folder of the repository: `given`, or the one that the current folder is in."""
    from vigil.delegate.workspace import DelegationError

    if given is not None:
        return Path(given).expanduser().resolve()
    here = Path.cwd().resolve()
    for folder in (here, *here.parents):
        if (folder / ".git").exists():
            return folder
    raise DelegationError("the current folder is in no git repository: name one with --repo")


def _task(file: Path | None) -> str:
    from vigil.delegate.runner import MAX_TASK
    from vigil.delegate.workspace import DelegationError

    try:
        if file is not None:
            with file.open(encoding="utf-8") as handle:
                return handle.read(MAX_TASK + 1)
        if sys.stdin.isatty():
            print("Type the task, then Ctrl+D.", file=sys.stderr)
        return sys.stdin.read(MAX_TASK + 1)
    except (OSError, UnicodeDecodeError) as error:
        raise DelegationError(f"the task cannot be read ({type(error).__name__})") from error


def _run(args: argparse.Namespace, on: Books) -> int:
    from vigil.delegate import result, runner
    from vigil.delegate.workspace import DelegationError

    title = args.title
    if title is not None and (len(title) > MAX_TITLE or not title.isprintable()):
        raise DelegationError(f"--title takes at most {MAX_TITLE} characters, on one line")
    order = runner.Order(
        repo=_repository(args.repo),
        harness=args.to,
        kind=args.kind,
        task=_task(args.file),
        title=title,
        revision=args.revision,
    )
    found = runner.run(order, on)
    print(result.block(found), flush=True)
    return 0 if found["state"] == "finished" else 1


def _known(on: Books, ident: str) -> Run:
    from vigil.delegate.workspace import DelegationError

    found = on.ledger.get(ident)
    if found is None:
        raise DelegationError("there is no delegation with that id")
    return found


def _status(args: argparse.Namespace, on: Books) -> int:
    from vigil.delegate import result
    from vigil.delegate.policy import RULES

    if args.id is None:
        work = {one.id: one.state for one in on.delegations.all()}
        for run in on.ledger.all():
            became = work.get(run.id, "gone")
            print(f"{run.id}  {run.state:<9}  {became:<9}  {run.kind:<8}  {run.project}")
        return 0
    run = _known(on, args.id)
    print(f"{run.id}: {run.state}" + (f" ({run.reason})" if run.reason else ""))
    print(f"Work: {on.delegations.get(run.id).state}")
    for one in on.ledger.requests(run.id):
        answer = {None: "waits for the owner", True: "allowed", False: "denied"}[one.allow]
        by = f" ({one.decided_by})" if one.decided_by else ""
        print(f"Request {one.number}: {one.kind}, {answer}{by}. {RULES[one.rule]}")
    try:
        stored = json.loads((on.folder(run.id) / "result.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        return 0
    print(result.block(stored))
    return 0


def _over(on: Books, ident: str) -> Run:
    from vigil.delegate.ledger import RUNNING
    from vigil.delegate.workspace import DelegationError

    run = _known(on, ident)
    if run.state == RUNNING:
        raise DelegationError(f"{ident} is still running")
    return run


def _take(args: argparse.Namespace, on: Books) -> int:
    from vigil.delegate.policy import entry_for

    run = _over(on, args.id)
    entry_for(on.config.delegate, on.delegations.get(run.id).repo)
    branch = on.delegations.take(run.id, audit=on.audit, actor=ACTOR, policy=on.policy)
    on.ledger.handoff(run, "taken")
    print(f"The work is on the new branch {branch}. Nothing was merged or checked out.")
    return 0


def _discard(args: argparse.Namespace, on: Books) -> int:
    run = _over(on, args.id)
    taken = on.delegations.get(run.id).state == "taken"
    on.delegations.discard(run.id, audit=on.audit, actor=ACTOR, policy=on.policy)
    if taken:
        print(f"The workspace of {run.id} is deleted. The branch that was taken stays.")
    else:
        on.ledger.handoff(run, "discarded")
        print(f"{run.id} is discarded.")
    return 0


def plain(text: str) -> str:
    """`text` as ASCII that a terminal can only print: whatever is not is shown by its number."""
    return "".join(c if " " <= c <= "~" or c == "\n" else f"\\u{{{ord(c):x}}}" for c in text)


def _answer(args: argparse.Namespace, on: Books) -> int:
    from vigil.delegate.ledger import RUNNING
    from vigil.delegate.policy import RULES
    from vigil.delegate.workspace import DelegationError

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DelegationError("only a person can answer a request, at a terminal")
    if not on.config.delegate.enabled:
        raise DelegationError("delegation is off: `delegate.enabled` is not true in the config")
    run = _known(on, args.id)
    waiting = [one for one in on.ledger.requests(run.id) if one.number == args.request]
    if run.state != RUNNING or not waiting or waiting[0].allow is not None:
        raise DelegationError(f"{run.id} has no request {args.request} that waits")
    try:
        path = on.folder(run.id) / f"request-{args.request}.json"
        shown = [(str(a), str(b)) for a, b in json.loads(path.read_text("utf-8"))["shown"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DelegationError("the request cannot be read, so it cannot be answered") from error
    print(f"{run.id}, request {args.request}, from {run.harness} on {plain(run.project)}")
    print(f"Kind: {waiting[0].kind}")
    print(f"Why it waits: {RULES[waiting[0].rule]}")
    print("What follows are the worker's own words:")
    for name, text in shown:
        for number, line in enumerate(plain(text).split("\n")):
            print(f"  {plain(name) if not number else ''}| {line}")
    verdict = args.verdict
    if verdict is None:
        print("Allow it, once? [y/N] ", end="", flush=True)
        verdict = "allow" if sys.stdin.readline().strip().lower() in ("y", "yes") else "deny"
    allow = verdict == "allow"
    targets = {"delegation": run.id, "request": args.request, "decision": verdict}
    with on.audit.action(
        "delegate-answer", actor=ACTOR, policy=on.policy, targets=targets
    ) as action:
        action.allow()
        if not on.ledger.decide(run.id, args.request, allow=allow, by="owner"):
            raise DelegationError("it was answered, or its time ran out, in the meantime")
    print("Allowed." if allow else "Denied.")
    return 0


def _policy(args: argparse.Namespace, on: Books) -> int:
    config = on.config.delegate
    print(f"enabled: {'yes' if config.enabled else 'no'}")
    for key in ("max_concurrent", "max_minutes", "approval_timeout_minutes"):
        print(f"{key}: {getattr(config, key)}")
    for entry in config.allow:
        print(f"repo: {entry.repo}")
        print(f"  harnesses: {', '.join(entry.harnesses)}")
        print(f"  commands: {', '.join(entry.commands) or 'none, so the owner is always asked'}")
    print(f"policy hash: {on.policy}")
    return 0


_VERBS = {
    "run": _run,
    "status": _status,
    "take": _take,
    "discard": _discard,
    "answer": _answer,
    "policy": _policy,
}


class DelegateCommand:
    name = "delegate"
    help = "Hand a task to a contained worker, and review what it did."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        verbs = parser.add_subparsers(dest="verb", metavar="VERB", required=True)

        def verb(name: str, text: str) -> argparse.ArgumentParser:
            return verbs.add_parser(name, help=text, description=text)

        run = verb("run", "Hand over the task on standard input, and wait for the result.")
        run.add_argument("--to", choices=WORKERS, default=WORKERS[0], help="who does the work")
        run.add_argument("--kind", choices=KINDS, default="other", help="what kind of task it is")
        run.add_argument("--title", help="a short title, kept with the task")
        run.add_argument("--file", type=Path, help="read the task from this file")
        run.add_argument("--repo", help="the repository (default: the current folder's)")
        run.add_argument("--revision", default="HEAD", help="the commit to start from")
        status = verb("status", "List the delegations, or show one with its result.")
        status.add_argument("id", metavar="ID", nargs="?")
        verb("take", "Make the branch delegate/ID from the work.").add_argument("id", metavar="ID")
        verb("discard", "Delete the work.").add_argument("id", metavar="ID")
        answer = verb("answer", "Answer what a worker asks. Only the owner can, at a terminal.")
        answer.add_argument("id", metavar="ID")
        answer.add_argument("request", metavar="REQUEST", type=int)
        answer.add_argument("verdict", choices=("allow", "deny"), nargs="?")
        verb("policy", "Print what the config allows, and the hash of it.")

    def run(self, args: argparse.Namespace, config: Config) -> int:
        if config.mode == "hub":
            print("vigil: a hub runs no agent, and answers none", file=sys.stderr)
            return REFUSED
        if DEPTH in os.environ:
            print("vigil: a worker cannot delegate", file=sys.stderr)
            return REFUSED
        from vigil.delegate import upkeep
        from vigil.delegate.ledger import books
        from vigil.delegate.sandbox import SandboxError
        from vigil.delegate.workspace import DelegationError
        from vigil.fleet.audit import AuditError

        if args.verb not in ("run", "policy") and not fleet_path().exists():
            # Looking must not make the store.
            print("vigil: nothing was delegated on this machine yet", file=sys.stderr)
            return 0 if args.verb == "status" and args.id is None else REFUSED
        on = books(config)
        try:
            if args.verb != "policy":
                upkeep.tidy(on)
            return _VERBS[args.verb](args, on)
        except (DelegationError, SandboxError, AuditError) as error:
            print(f"vigil: {error}", file=sys.stderr)
        except (sqlite3.Error, OSError) as error:
            print(f"vigil: vigil's records cannot be used ({error})", file=sys.stderr)
        return REFUSED


COMMAND = DelegateCommand()
