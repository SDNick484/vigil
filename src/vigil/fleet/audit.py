"""The audit log: a row in `fleet.db` for every control action vigil takes on this machine, or
refuses to take, each row holding the hash of the one before it.

A row says when, who asked (how the request was let in, never a credential), what, on which ids,
under which settings (as a hash), and how it came out. It holds no prompt, path, or command. An
action writes its row before it does anything, and does nothing when the row cannot be written
(`Action.allow`). With the live view on, the row is stored together with an `audit.recorded` event,
which the outbox sends to the hub.

The chain has no secret, so whoever can write to `fleet.db` can make a new one that holds. What it
shows by itself (`verify`) is a row changed or missing in the middle. Rows cut from the end, or a
chain made again, show only beside the hub's copy."""

import contextlib
import dataclasses
import hashlib
import json
import logging
import sqlite3
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Literal

from vigil.config import Config
from vigil.fleet.events import (
    REFUSED_CATEGORIES,
    Count,
    Event,
    Ident,
    Name,
    clean_attrs,
    event_id,
)
from vigil.fleet.store import append
from vigil.harness import CLAUDE_CODE
from vigil.index.db import to_db

log = logging.getLogger(__name__)

EVENT = "audit.recorded"
NO_SESSION = "audit"
"""What stands for the session in the event of an action that names none."""
NO_RUN = "audit"
"""The run of every event of the log. An action is no part of the run it was taken on: with that
run's id, one taken after the run ended would look like the run going on."""
MAX_ACTOR = 120

ActionName = Literal[
    "resume",
    "restart-remote",
    "start",
    "review",
    "apply",
    "always-use",
    "delegate-run",
    "delegate-start",
    "delegate-permission",
    "delegate-answer",
    "delegate-end",
    "delegate-fetch",
    "delegate-take",
    "delegate-discard",
]
Outcome = Literal["allowed", "joined", "refused", "failed"]
"""`allowed`: about to be carried out. `joined`: the session runs already, and only its link was
given. `refused`: nothing was done. `failed`: a second row, after an `allowed` one, when carrying
it out went wrong."""


class AuditError(Exception):
    """The audit log could not be written, so the action was not taken. The message is
    user-facing, and holds no path."""


def clean_actor(who: str) -> str:
    """`who` with no control or formatting character, no slash (an event takes none in a name),
    and at most `MAX_ACTOR` characters."""
    kept = "".join(char for char in who if unicodedata.category(char) not in REFUSED_CATEGORIES)
    return kept.replace("/", "_").replace("\\", "_")[:MAX_ACTOR].strip() or "unknown"


def policy_hash(config: Config) -> str:
    """A SHA-256 of the settings that decide what an action may run: `[resume]` and `[review]`. It
    changes when they do, and says nothing of what they are."""
    settings = {
        "resume": dataclasses.asdict(config.resume),
        "review": dataclasses.asdict(config.review),
    }
    return _digest(settings)


def _digest(value: object) -> str:
    # `default` is for a value that only a hand can have put in a row: it must give a hash that
    # does not match, not an error.
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(text.encode()).hexdigest()


_HASHED = ("seq", "at", "actor", "action", "targets", "policy", "outcome", "prev_hash")


def _row_hash(row: Mapping[str, object] | sqlite3.Row) -> str:
    return _digest([row[column] for column in _HASHED])


def _clean_targets(targets: Mapping[str, object]) -> dict[str, object]:
    """The targets that are what they should be: an id, a number, or a project's name."""
    return {
        key: value
        for key, value in targets.items()
        if (Name() if key == "project" else Ident()).accepts(value) or Count().accepts(value)
    }


class Action:
    """One action, as a context: enter it once it is known what is acted on, and call `allow`
    right before the first thing that has an effect. Leaving it writes what `allow` did not: a
    `refused` row when it was never called, and a `failed` one when an exception came after it."""

    def __init__(self, write: Callable[[Outcome, Mapping[str, object]], None]) -> None:
        self._write = write
        self._allowed = False
        self.targets: dict[str, object] = {}

    def allow(self, outcome: Outcome = "allowed") -> None:
        """Write the row, or raise `AuditError`: then the caller does nothing. Later calls in the
        same action do nothing."""
        if not self._allowed:
            self._write(outcome, self.targets)
            self._allowed = True

    def __enter__(self) -> Action:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if isinstance(error, AuditError) or (self._allowed and error is None):
            return
        try:
            self._write("failed" if self._allowed else "refused", self.targets)
        except AuditError as unwritten:
            # Nothing is left to stop: the answer to the request is why it was refused or failed.
            log.error("audit: a row was lost: %s", unwritten)


class AuditLog:
    """Writes this machine's audit rows. `store` opens `fleet.db`, creating it if needed. With
    `emit`, each row is stored together with its event."""

    def __init__(
        self, store: Callable[[], sqlite3.Connection], machine: str, *, emit: bool
    ) -> None:
        self._store = store
        self._machine = machine
        self._emit = emit

    def action(
        self, name: ActionName, *, actor: str, policy: str, targets: Mapping[str, object]
    ) -> Action:
        """The context to take the action `name` in (`Action`), asked for by `actor`."""

        def write(outcome: Outcome, targets: Mapping[str, object]) -> None:
            self.record(name, outcome, actor=actor, policy=policy, targets=targets)

        action = Action(write)
        action.targets.update(targets)
        return action

    def record(
        self,
        name: ActionName,
        outcome: Outcome,
        *,
        actor: str,
        policy: str,
        targets: Mapping[str, object],
    ) -> None:
        """Add a row, and its event, in one transaction. Raises `AuditError`."""
        try:
            with contextlib.closing(self._store()) as conn:
                # A row must outlive a power cut that comes right after the action.
                conn.execute("PRAGMA synchronous = FULL")
                # The lock is taken before the last row is read, so two rows never follow one.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._insert(conn, name, outcome, clean_actor(actor), policy, targets)
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
        except (OSError, sqlite3.Error) as error:
            raise AuditError(
                "the audit log (fleet.db in vigil's data folder) could not be written "
                f"({type(error).__name__}), and vigil does nothing that it cannot record"
            ) from error

    def _insert(
        self,
        conn: sqlite3.Connection,
        name: ActionName,
        outcome: Outcome,
        actor: str,
        policy: str,
        targets: Mapping[str, object],
    ) -> None:
        last = conn.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        now = datetime.now(UTC)
        kept = _clean_targets(targets)
        row: dict[str, object] = {
            "seq": 1 if last is None else last["seq"] + 1,
            "at": to_db(now),
            "actor": actor,
            "action": name,
            "targets": json.dumps(kept, sort_keys=True),
            "policy": policy,
            "outcome": outcome,
            "prev_hash": "" if last is None else last["hash"],
        }
        digest = row["hash"] = _row_hash(row)
        conn.execute(
            "INSERT INTO audit (seq, at, actor, action, targets, policy, outcome, prev_hash, hash) "
            "VALUES (:seq, :at, :actor, :action, :targets, :policy, :outcome, :prev_hash, :hash)",
            row,
        )
        if not self._emit:
            return
        session = str(kept.get("session", NO_SESSION))
        attrs = {
            "vigil.audit.seq": row["seq"],
            "vigil.audit.action": name,
            "vigil.audit.actor": actor,
            "vigil.audit.outcome": outcome,
            "vigil.audit.hash": digest,
            "vigil.policy.hash": policy,
            "vigil.project": kept.get("project"),
        }
        event = Event(
            id=event_id(self._machine, CLAUDE_CODE, "audit", str(digest), EVENT),
            name=EVENT,
            observed_at=now,
            machine=self._machine,
            harness=CLAUDE_CODE,
            harness_version=None,
            session=session,
            run=NO_RUN,
            parent_run=None,
            source="runner",
            attrs=clean_attrs(attrs),
        )
        # `append` commits what this connection has open, the row above included, or undoes it all.
        append(conn, [event])


@dataclass(frozen=True, slots=True)
class Broken:
    """The first row at which the chain does not hold."""

    row: Mapping[str, object]
    why: str


@dataclass(frozen=True, slots=True)
class Chain:
    """What `verify` found: how many rows hold, and the hash of the last of them."""

    rows: int
    last_hash: str
    broken: Broken | None


def verify(conn: sqlite3.Connection) -> Chain:
    """Read the chain from its first row and stop at the first that does not hold."""
    count, last = 0, ""
    cursor = conn.execute(f"SELECT {', '.join(_HASHED)}, hash FROM audit ORDER BY seq")
    columns = [column[0] for column in cursor.description]
    for values in cursor:
        row = dict(zip(columns, values, strict=True))
        why = None
        if row["seq"] != count + 1:
            why = f"row {count + 1} is missing before it"
        elif row["hash"] != _row_hash(row):
            why = "it was changed: its hash is not that of what it says"
        elif row["prev_hash"] != last:
            why = "it does not follow the row before it, which was written again"
        if why is not None:
            return Chain(count, last, Broken(row, why))
        count, last = count + 1, str(row["hash"])
    return Chain(count, last, None)
