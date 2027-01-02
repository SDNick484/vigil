"""Hands a task to a worker, answers what it asks, and measures what it did: `vigil delegate run`.

The worker speaks the Agent Client Protocol (ACP), version 1: one JSON-RPC message on each line.
Everything that it sends is untrusted. Its words go to three places: the log and the request files
in the delegation's folder, and the summary in the result."""

import contextlib
import hashlib
import json
import logging
import os
import signal
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from vigil.delegate import lead, procs, result, sandbox, upkeep
from vigil.delegate.gitsafe import UnconfinedError
from vigil.delegate.ledger import Books, Run
from vigil.delegate.policy import entry_for, judge
from vigil.delegate.worker import Worker, WorkerGone
from vigil.delegate.workspace import DelegationError, Work
from vigil.fleet.audit import AuditError, Outcome
from vigil.harness import Launcher
from vigil.harness.adapters import launcher as launcher_of

log = logging.getLogger(__name__)

ACTOR = "cli"
MAX_TASK = 100_000
FOLLOW_UPS = 3
"""How often a worker whose turn ended on a denial is asked to go on."""
MAX_WAITING = 20
"""How many requests of one run may wait for the owner. Those after them are refused."""
MAX_REQUESTS = 1000
"""How many requests of one run get an answer, by the policy or the owner. One more ends the run."""
MAX_TOOL_CALLS = 5000
"""How many tool calls of one run become events."""
MINUTE = 60.0
AUTH_REQUIRED = -32000
"""The Agent Client Protocol's error code for a program that is not signed in."""
POLL = 0.2
"""Seconds between two looks at the clock, the owner's answers, and whether to stop."""

PREAMBLE = """You are a worker. Another agent handed you the task at the end of this message.

- Work only in the current directory, which is a git repository of your own.
- Run one plain command at a time: no pipes, no chaining, no redirection, no variables, and none of
  the characters ; & | < > $ ` ( ) { } [ ] * ? ~ # ! or a backslash, not even in quotes. Write
  commit messages without them, on one line.
- Many commands need a person's approval, which can take long or be denied. Do not work around a
  denial.
- Do not start other agents or subagents.
- Commit your work on the current branch with git. What is not committed is lost.
- End with a short plain summary of what you did and what you could not do.

The task:

"""
FOLLOW_UP = (
    "A request of yours was denied. Do not try it again, and do not work around it. Do what is "
    "still possible of the task, commit it with git, and end with a short plain summary that says "
    "what you could not do."
)

_TOOL_KINDS = {
    "read": "read",
    "edit": "edit",
    "delete": "edit",
    "move": "edit",
    "execute": "execute",
    "search": "search",
    "fetch": "fetch",
}
_ASKED_KINDS = {"command": "execute", "read": "read", "edit": "edit"}
_STOPS = ("end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled")
_USAGE = {
    "inputTokens": "gen_ai.usage.input_tokens",
    "outputTokens": "gen_ai.usage.output_tokens",
    "cachedReadTokens": "gen_ai.usage.cache_read.input_tokens",
    "cachedWriteTokens": "gen_ai.usage.cache_write.input_tokens",
}
"""UNVERIFIED for Antigravity: the names of the protocol's own schema."""


@dataclass(frozen=True, slots=True)
class Order:
    """What the lead asks for."""

    repo: Path
    harness: str
    kind: str
    task: str
    title: str | None = None
    revision: str = "HEAD"


class Cancelled(BaseException):
    """The command was told to stop while it made the workspace."""


class _Cancel:
    """Whether a signal told this command to stop. While `raising`, it raises as well."""

    def __init__(self) -> None:
        self.asked = False
        self.raising = False

    def __call__(self, number: int, frame: FrameType | None) -> None:
        self.asked = True
        if self.raising:
            self.raising = False
            raise Cancelled


@contextlib.contextmanager
def _signals() -> Iterator[_Cancel]:
    cancel = _Cancel()
    before = {}
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        # What the caller ignores (`nohup`) stays ignored.
        if signal.getsignal(number) is not signal.SIG_IGN:
            before[number] = signal.signal(number, cancel)
    try:
        yield cancel
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def say(text: str) -> None:
    """Tell the lead, beside the result, which is alone on standard output."""
    with contextlib.suppress(OSError):
        print(f"vigil: {text}", file=sys.stderr, flush=True)


def run(order: Order, on: Books) -> dict[str, Any]:
    """Carry out `order` and return the result. Raises `DelegationError`, `SandboxError`, or
    `AuditError` when nothing was started."""
    if len(order.task) > MAX_TASK:
        raise DelegationError(f"the task is longer than {MAX_TASK} characters")
    if not order.task.strip():
        raise DelegationError("the task is empty")
    with _signals() as cancel:
        try:
            started = _prepare(order, on, cancel)
        except Cancelled:
            raise DelegationError("cancelled before a worker was started") from None
        return started()


def _prepare(order: Order, on: Books, cancel: _Cancel) -> Callable[[], dict[str, Any]]:
    """Check everything that can refuse the order, and make the workspace."""
    config = on.config.delegate
    targets = {"project": order.repo.name, "harness": order.harness}
    with on.audit.action("delegate-run", actor=ACTOR, policy=on.policy, targets=targets) as action:
        entry = entry_for(config, order.repo, order.harness)
        launcher = launcher_of(order.harness, on.config)
        if launcher is None:
            raise DelegationError(f"vigil cannot start {order.harness}")
        sandbox.check()
        if on.ledger.running() >= config.max_concurrent:
            raise _busy(config.max_concurrent)
        parent = lead.find(on.config)
        action.allow()
        cancel.raising = True
        try:
            made = on.delegations.create(order.repo, order.revision, allowed=[entry.repo])
        finally:
            cancel.raising = False
        action.targets["delegation"] = made.id
    found = Run(
        id=made.id,
        harness=order.harness,
        project=made.repo.name,
        kind=order.kind,
        parent_run=parent,
        policy=on.policy,
        started_at=datetime.now(UTC),
    )
    return lambda: _carry_out(order, on, found, entry.commands, launcher, cancel)


def _busy(limit: int) -> DelegationError:
    return DelegationError(f"{limit} workers are running, which is `delegate.max_concurrent`")


def _carry_out(
    order: Order,
    on: Books,
    run: Run,
    commands: Sequence[str],
    launcher: Launcher,
    cancel: _Cancel,
) -> dict[str, Any]:
    folder = on.folder(run.id).resolve()
    with upkeep.held(folder) as mine:
        started = False
        try:
            if not mine:
                raise DelegationError(f"another command runs {run.id}")
            title = f"# {order.title}\n\n" if order.title else ""
            write_private(folder / "task.md", title + order.task)
            (folder / "harness").mkdir(mode=0o700)
            workspace = on.delegations.path(run.id)
            argv = sandbox.worker_command(run.harness, launcher.args, workspace, folder / "harness")
            if not on.ledger.start(run, on.config.delegate.max_concurrent):
                raise _busy(on.config.delegate.max_concurrent)
            started = True
        finally:
            if not started:
                with contextlib.suppress(DelegationError, AuditError):
                    on.delegations.discard(run.id, audit=on.audit, actor=ACTOR, policy=on.policy)
        say(f"{run.id} started, for {run.project}")
        if run.parent_run is None:
            say("no Claude Code session was found that runs this command, so the run has no parent")
        return _Handoff(order, on, run, commands, launcher, cancel, folder).carry_out(
            argv, workspace
        )


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    with open(fd, "w", encoding="utf-8", errors="replace") as file:
        file.write(text)


class _Stop(Exception):
    """The conversation is over before the worker's turn is."""

    def __init__(self, state: str, reason: str) -> None:
        super().__init__(reason)
        self.state = state
        self.reason = reason


@dataclass(frozen=True, slots=True)
class _Open:
    """A request that waits for the owner."""

    rpc_id: object
    options: object
    rule: str
    since: float


class _Handoff:
    """One worker, from its start to its result."""

    def __init__(
        self,
        order: Order,
        on: Books,
        run: Run,
        commands: Sequence[str],
        launcher: Launcher,
        cancel: _Cancel,
        folder: Path,
    ) -> None:
        self._order, self._on, self._run, self._folder = order, on, run, folder
        self._commands, self._launcher, self._cancel = commands, launcher, cancel
        self._worker: Worker | None = None
        self._workspace: Path | None = None
        self._calls = 0
        self._requests = 0
        self._waited = 0
        self._open: dict[int, _Open] = {}
        self._denied = 0
        self._denied_in_turn = False
        self._spent = 0.0
        self._last = 0.0
        self._summary = ""
        self._tokens: dict[str, int] = {}
        self._tools: dict[str, str] = {}
        self._finished_tools: set[str] = set()

    def carry_out(self, argv: Sequence[str], workspace: Path) -> dict[str, Any]:
        run, ledger = self._run, self._on.ledger
        attrs = {
            "vigil.project": run.project,
            "vigil.run.kind": "worker",
            "vigil.session.origin": "delegated",
        }
        ledger.event(run, "session.started", attrs)
        digest = hashlib.sha256(self._order.task.encode("utf-8", "replace")).hexdigest()
        ledger.handoff(run, "offered", task=digest)
        state = "failed"
        reason: str | None = "error"
        work = None
        began = time.monotonic()
        self._workspace = workspace
        try:
            state, reason = self._work(argv, workspace)
        except (AuditError, sqlite3.Error) as error:
            log.warning("delegate: %s", error)
            reason = "unrecorded"
        except OSError as error:
            log.warning("delegate: the run failed (%s)", type(error).__name__)
        finally:
            seconds = time.monotonic() - began
            # Whatever happened, the worker is gone before anything it made is looked at.
            if self._worker is not None:
                self._worker.stop()
            if state != "cancelled":
                work = self._fetch()
                if work is None and state == "finished":
                    state, reason = "failed", "unmeasured"
            self._record_end(state, reason)
        found = result.build(
            self._on.delegations.get(run.id),
            harness=run.harness,
            state=state,
            reason=reason,
            work=work,
            denied=self._denied,
            seconds=seconds,
            tokens={
                "input": self._tokens.get("inputTokens", 0),
                "output": self._tokens.get("outputTokens", 0),
            }
            if self._tokens
            else None,
            summary=self._summary,
        )
        with contextlib.suppress(OSError):
            write_private(self._folder / "result.json", json.dumps(found))
        return found

    # The end.

    def _fetch(self) -> Work | None:
        on = self._on
        try:
            return on.delegations.fetch(
                self._run.id,
                sandbox.serving_side(),
                audit=on.audit,
                actor=ACTOR,
                policy=on.policy,
            )
        except (DelegationError, AuditError, UnconfinedError, sandbox.SandboxError) as error:
            say(f"the worker's commits could not be fetched: {error}")
            return None

    def _record_end(self, state: str, reason: str | None) -> None:
        on, run = self._on, self._run
        targets = self._targets() | {"state": state, "reason": reason or "none"}
        outcome: Outcome = "allowed" if state == "finished" else "failed"
        try:
            on.audit.record("delegate-end", outcome, actor=ACTOR, policy=on.policy, targets=targets)
        except AuditError as error:
            # The worker is gone. There is nothing left to refuse.
            say(str(error))
        for number in self._open:
            self._resolved(number, allowed=False, by=None)
        try:
            on.ledger.end(run.id, state, reason)
        except (sqlite3.Error, OSError) as error:
            say(f"the end of {run.id} could not be recorded ({type(error).__name__})")
        on.ledger.ended(run, state)

    def _targets(self) -> dict[str, object]:
        lead = {} if self._run.parent_run is None else {"session": self._run.parent_run}
        return {"delegation": self._run.id, "project": self._run.project, **lead}

    # The conversation.

    def _work(self, argv: Sequence[str], workspace: Path) -> tuple[str, str | None]:
        on, run = self._on, self._run
        with on.audit.action(
            "delegate-start", actor=ACTOR, policy=on.policy, targets=self._targets()
        ) as action:
            if self._cancel.asked:
                return "cancelled", "cancelled"
            action.allow()
            self._worker = Worker(argv, self._folder)
        pid = self._worker.pid
        on.ledger.set_worker(run.id, pid, procs.started(pid), procs.boot())
        self._say_state("running")
        self._last = time.monotonic()
        try:
            return self._talk(workspace)
        except WorkerGone:
            return "failed", "worker-ended"
        except _Stop as stop:
            return stop.state, stop.reason

    def _talk(self, workspace: Path) -> tuple[str, str | None]:
        hello = self._call(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "vigil", "version": "1"},
            },
        )
        if hello.get("protocolVersion") != 1:
            raise _Stop("failed", "protocol")
        made = self._call("session/new", {"cwd": str(workspace), "mcpServers": []})
        session = made.get("sessionId")
        if not isinstance(session, str):
            raise _Stop("failed", "protocol")
        text = PREAMBLE + self._order.task
        for _ in range(FOLLOW_UPS + 1):
            self._denied_in_turn = False
            self._summary = ""
            prompt = [{"type": "text", "text": text}]
            done = self._call("session/prompt", {"sessionId": session, "prompt": prompt})
            self._turn_ended(done)
            if done.get("stopReason") != "end_turn":
                return "failed", "stopped"
            # A request that is still open when the turn is over got no answer in time.
            for number in list(self._open):
                self._on.ledger.decide(self._run.id, number, allow=False, by="end")
                self._answer(number, self._open.pop(number), allow=False, by=None)
                self._say_state("running")
            if not self._denied_in_turn:
                return "finished", None
            text = FOLLOW_UP
        return "failed", "denied"

    def _call(self, method: str, params: Mapping[str, object]) -> dict[str, Any]:
        """Send a request and return its result. What the worker sends meanwhile is handled."""
        assert self._worker is not None
        self._calls += 1
        self._worker.send({"id": self._calls, "method": method, "params": params})
        while True:
            message = self._worker.receive(POLL)
            self._look()
            if message is None:
                continue
            if "method" in message:
                self._handle(message)
            elif message.get("id") == self._calls:
                found = message.get("result")
                error = message.get("error")
                if isinstance(error, dict) and error.get("code") == AUTH_REQUIRED:
                    raise _Stop("failed", "not-signed-in")
                if not isinstance(found, dict):
                    raise _Stop("failed", "protocol")
                return found

    def _look(self) -> None:
        """Count the time, which stands still while a request waits for the owner, and see whether
        to stop."""
        now = time.monotonic()
        if not self._open:
            self._spent += now - self._last
        self._last = now
        if self._cancel.asked:
            raise _Stop("cancelled", "cancelled")
        if self._spent > self._on.config.delegate.max_minutes * MINUTE:
            raise _Stop("timed_out", "time")
        if self._open:
            self._settle(now)

    def _handle(self, message: Mapping[str, Any]) -> None:
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if message["method"] == "session/update":
            update = params.get("update")
            if isinstance(update, dict):
                self._updated(update)
        elif "id" in message and message["method"] == "session/request_permission":
            self._asked(message["id"], params)
        elif "id" in message:
            assert self._worker is not None
            error = {"code": -32601, "message": "Method not found"}
            self._worker.send({"id": message["id"], "error": error})

    def _updated(self, update: Mapping[str, Any]) -> None:
        match update.get("sessionUpdate"):
            case "agent_message_chunk":
                content = update.get("content")
                text = content.get("text") if isinstance(content, dict) else None
                if isinstance(text, str) and len(self._summary) < result.MAX_SUMMARY:
                    self._summary += text[: result.MAX_SUMMARY]
            case "tool_call":
                # What it said before its last tool call is no summary.
                self._summary = ""
                self._tool_started(update)
                self._tool_finished(update)
            case "tool_call_update":
                self._tool_finished(update)

    def _tool_started(self, update: Mapping[str, Any]) -> None:
        given = update.get("toolCallId")
        if not isinstance(given, str) or given in self._tools or len(self._tools) >= MAX_TOOL_CALLS:
            return
        # An id of vigil's own: the worker's is its own words.
        self._tools[given] = f"{self._run.id}:t{len(self._tools) + 1}"
        attrs = {
            "gen_ai.tool.call.id": self._tools[given],
            "vigil.tool.kind": _TOOL_KINDS.get(str(update.get("kind")), "other"),
        }
        self._on.ledger.event(self._run, "tool.started", attrs)

    def _tool_finished(self, update: Mapping[str, Any]) -> None:
        given, status = update.get("toolCallId"), update.get("status")
        if (
            not isinstance(given, str)
            or status not in ("completed", "failed")
            or given not in self._tools
            or given in self._finished_tools
        ):
            return
        self._finished_tools.add(given)
        attrs = {"gen_ai.tool.call.id": self._tools[given], "vigil.tool.status": status}
        self._on.ledger.event(self._run, "tool.finished", attrs)

    def _turn_ended(self, done: Mapping[str, Any]) -> None:
        usage = done.get("usage")
        found = {
            name: value
            for name in _USAGE
            if isinstance(usage, dict)
            and type(value := usage.get(name)) is int
            and 0 <= value < 2**40
        }
        for name, value in found.items():
            self._tokens[name] = self._tokens.get(name, 0) + value
        if found:
            attrs = {_USAGE[name]: value for name, value in found.items()}
            self._on.ledger.event(self._run, "usage.recorded", attrs)
        stop = done.get("stopReason")
        reasons = {"gen_ai.response.finish_reasons": stop} if stop in _STOPS else {}
        self._on.ledger.event(self._run, "turn.finished", reasons)

    # Requests.

    def _asked(self, rpc_id: object, params: Mapping[str, Any]) -> None:
        call = params.get("toolCall")
        asked = self._launcher.asked(call) if isinstance(call, dict) else None
        answer, rule = judge(asked, self._commands, self._workspace)
        if answer == "ask" and self._waited >= MAX_WAITING:
            answer, rule = "refuse", "too-many"
        self._requests += 1
        if self._requests > MAX_REQUESTS:
            raise _Stop("failed", "too-many-requests")
        number = self._requests
        kind = "unknown" if asked is None else asked.kind
        attrs = {
            "vigil.permission.id": f"{self._run.id}:{number}",
            "vigil.tool.kind": _ASKED_KINDS.get(kind, "other"),
        }
        self._on.ledger.event(self._run, "permission.requested", attrs)
        found = _Open(rpc_id, params.get("options"), rule, time.monotonic())
        if answer != "ask" or asked is None:
            self._answer(number, found, allow=answer == "allow", by="policy")
            return
        self._waited += 1
        shown = {"kind": kind, "rule": rule, "shown": asked.shown}
        write_private(self._folder / f"request-{number}.json", json.dumps(shown))
        self._on.ledger.ask(self._run.id, number, kind, rule)
        self._open[number] = found
        if len(self._open) == 1:
            self._say_state("waiting")
        say(
            f"request {number} waits for the owner, who can answer it at a terminal: "
            f"vigil delegate answer {self._run.id} {number}"
        )

    def _settle(self, now: float) -> None:
        """Answer the open requests that the owner decided, or that waited too long."""
        ledger, ident = self._on.ledger, self._run.id
        timeout = self._on.config.delegate.approval_timeout_minutes * MINUTE
        for number, found in list(self._open.items()):
            if now - found.since > timeout:
                ledger.decide(ident, number, allow=False, by="timeout")
        for one in ledger.requests(ident):
            if one.number in self._open and one.allow is not None:
                self._answer(
                    one.number, self._open.pop(one.number), allow=one.allow, by=one.decided_by
                )
        if not self._open:
            self._say_state("running")

    def _answer(self, number: int, found: _Open, *, allow: bool, by: str | None) -> None:
        """Send the answer. An answer that allows something is recorded first, or not given."""
        assert self._worker is not None
        chosen = _option(found.options, "allow_once") if allow else None
        targets = self._targets() | {
            "request": number,
            "rule": found.rule,
            "decided_by": by or "end",
        }
        allowed = chosen is not None
        try:
            self._on.audit.record(
                "delegate-permission",
                "allowed" if allowed else "refused",
                actor=ACTOR,
                policy=self._on.policy,
                targets=targets,
            )
        except AuditError as error:
            say(str(error))
            allowed = False
        if not allowed:
            chosen = _option(found.options, "reject_once")
            self._denied += 1
            self._denied_in_turn = True
        outcome = (
            {"outcome": "cancelled"}
            if chosen is None
            else {"outcome": "selected", "optionId": chosen}
        )
        self._worker.send({"id": found.rpc_id, "result": {"outcome": outcome}})
        self._resolved(number, allowed=allowed, by=by)

    def _resolved(self, number: int, *, allowed: bool, by: str | None) -> None:
        attrs = {
            "vigil.permission.id": f"{self._run.id}:{number}",
            "vigil.permission.outcome": "allowed" if allowed else "denied",
        }
        decided = {} if by is None else {"vigil.permission.decided_by": by}
        self._on.ledger.event(self._run, "permission.resolved", attrs | decided)

    def _say_state(self, state: str) -> None:
        waits = state == "waiting"
        attrs = {"vigil.state": "requires_action" if waits else "running"}
        attrs |= {"vigil.waiting_on": "permission"} if waits else {}
        self._on.ledger.event(self._run, "session.state_changed", attrs)
        self._on.ledger.handoff(self._run, state)


def _option(options: object, kind: str) -> str | None:
    """The id of the option of `kind`. One that allows for longer than once is never chosen."""
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict) and option.get("kind") == kind:
            found = option.get("optionId")
            if isinstance(found, str):
                return found
    return None
