"""What vigil records of delegations in `fleet.db`: which run, which requests wait for the owner and
how they were answered, and the events that make a worker a run in the live view.

The tables are of this machine alone (migration 0008), and hold no text of the task or the worker.
With the live view off, there are tables and no events. The id of a delegation is also the id of the
worker's session and run."""

import functools
import logging
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from vigil.config import Config
from vigil.delegate.policy import policy_hash
from vigil.delegate.workspace import ROOT, Delegations
from vigil.fleet.audit import AuditLog
from vigil.fleet.events import Event, clean_attrs, event_id
from vigil.fleet.store import append, last_event_at, open_store
from vigil.index.db import from_db, to_db
from vigil.paths import data_dir, fleet_path
from vigil.peers import local_machine

log = logging.getLogger(__name__)

RUNNING = "running"


@dataclass(frozen=True, slots=True)
class Run:
    """A row of the table `delegations`. `state` is `running`, `finished`, `failed`, `timed_out`, or
    `cancelled`: what became of the work is in the workspace's record."""

    id: str
    harness: str
    project: str
    kind: str
    parent_run: str | None
    policy: str
    started_at: datetime
    state: str = RUNNING
    reason: str | None = None
    ended_at: datetime | None = None
    worker_pid: int | None = None
    worker_start: int | None = None
    boot: str | None = None


@dataclass(frozen=True, slots=True)
class Request:
    """A request that the policy does not answer. `allow` is None while it waits."""

    number: int
    kind: str
    rule: str
    asked_at: datetime
    allow: bool | None
    decided_by: str | None


class Ledger:
    """`store` opens `fleet.db`, creating it if needed. Every method but `event` raises
    `sqlite3.Error` or `OSError` when the store cannot be used."""

    def __init__(
        self, store: Callable[[], sqlite3.Connection], machine: str, *, emit: bool
    ) -> None:
        self._store = store
        self._machine = machine
        self._emit = emit

    def start(self, run: Run, limit: int) -> bool:
        """Add `run`, unless `limit` others are running."""
        with closing(self._store()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if _count(conn) >= limit:
                return False
            conn.execute(
                "INSERT INTO delegations (id, harness, project, kind, parent_run, policy, state, "
                "started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    *(run.id, run.harness, run.project, run.kind, run.parent_run, run.policy),
                    *(run.state, to_db(run.started_at)),
                ),
            )
            return True

    def running(self) -> int:
        with closing(self._store()) as conn:
            return _count(conn)

    def set_worker(self, ident: str, pid: int, start: int | None, boot: str) -> None:
        with closing(self._store()) as conn, conn:
            conn.execute(
                "UPDATE delegations SET worker_pid = ?, worker_start = ?, boot = ? WHERE id = ?",
                (pid, start, boot, ident),
            )

    def end(self, ident: str, state: str, reason: str | None) -> bool:
        """Say how the run came out, and deny what still waits. False when it was over already."""
        now = to_db(datetime.now(UTC))
        with closing(self._store()) as conn, conn:
            conn.execute(
                "UPDATE delegation_requests SET allow = 0, decided_by = 'end', decided_at = ? "
                "WHERE delegation = ? AND allow IS NULL",
                (now, ident),
            )
            done = conn.execute(
                "UPDATE delegations SET state = ?, reason = ?, ended_at = ? "
                "WHERE id = ? AND ended_at IS NULL",
                (state, reason, now, ident),
            )
            return done.rowcount == 1

    def get(self, ident: str) -> Run | None:
        with closing(self._store()) as conn:
            row = conn.execute("SELECT * FROM delegations WHERE id = ?", (ident,)).fetchone()
            return None if row is None else _run(row)

    def all(self) -> list[Run]:
        """Every run, oldest first."""
        with closing(self._store()) as conn:
            return [_run(row) for row in conn.execute("SELECT * FROM delegations ORDER BY id")]

    def ask(self, ident: str, number: int, kind: str, rule: str) -> None:
        with closing(self._store()) as conn, conn:
            conn.execute(
                "INSERT INTO delegation_requests (delegation, number, kind, rule, asked_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (ident, number, kind, rule, to_db(datetime.now(UTC))),
            )

    def decide(self, ident: str, number: int, *, allow: bool, by: str) -> bool:
        """Answer a request that waits. False when it does not, or no more: the first answer
        counts."""
        with closing(self._store()) as conn, conn:
            done = conn.execute(
                "UPDATE delegation_requests SET allow = ?, decided_by = ?, decided_at = ? "
                "WHERE delegation = ? AND number = ? AND allow IS NULL",
                (allow, by, to_db(datetime.now(UTC)), ident, number),
            )
            return done.rowcount == 1

    def requests(self, ident: str) -> list[Request]:
        with closing(self._store()) as conn:
            rows = conn.execute(
                "SELECT * FROM delegation_requests WHERE delegation = ? ORDER BY number", (ident,)
            )
            return [
                Request(
                    number=row["number"],
                    kind=row["kind"],
                    rule=row["rule"],
                    asked_at=_time(row["asked_at"]),
                    allow=None if row["allow"] is None else bool(row["allow"]),
                    decided_by=row["decided_by"],
                )
                for row in rows
            ]

    def event(
        self, run: Run, name: str, attrs: Mapping[str, object], *, inferred: bool = False
    ) -> None:
        """Store an event of the worker's run, later than every one before it. An event that cannot
        be stored is lost: it is a view of the run, and the audit log is its record."""
        if not self._emit:
            return
        try:
            with closing(self._store()) as conn:
                last = last_event_at(conn, self._machine, run.id)
                now = datetime.now(UTC)
                if last is not None:
                    # An end is a guess: vigil was not there. Nothing was heard after `last`.
                    after = last + timedelta(microseconds=1)
                    now = after if inferred else max(now, after)
                event = Event(
                    id=event_id(self._machine, run.harness, run.id, secrets.token_hex(8), name),
                    name=name,
                    observed_at=now,
                    machine=self._machine,
                    harness=run.harness,
                    harness_version=None,
                    session=run.id,
                    run=run.id,
                    parent_run=run.parent_run,
                    source="inferred" if inferred else "runner",
                    attrs=clean_attrs(attrs),
                )
                append(conn, [event])
        except (sqlite3.Error, OSError) as error:
            log.warning("delegate: an event was lost (%s)", type(error).__name__)

    def handoff(
        self, run: Run, state: str, *, task: str | None = None, inferred: bool = False
    ) -> None:
        self.event(
            run,
            "handoff.changed",
            {
                "vigil.handoff.id": run.id,
                "vigil.handoff.state": state,
                "vigil.handoff.kind": run.kind,
                "gen_ai.transfer.target.name": run.harness,
                "vigil.policy.hash": run.policy,
                "vigil.handoff.task_sha256": task,
            },
            inferred=inferred,
        )

    def ended(self, run: Run, state: str, *, inferred: bool = False) -> None:
        """The events of a run that came out as `state`."""
        self.handoff(run, state, inferred=inferred)
        error = {"failed": "failed", "timed_out": "timeout"}.get(state)
        self.event(
            run,
            "session.ended",
            {"vigil.end.reason": state} | ({} if error is None else {"error.type": error}),
            inferred=inferred,
        )


def _count(conn: sqlite3.Connection) -> int:
    found = conn.execute("SELECT count(*) FROM delegations WHERE ended_at IS NULL").fetchone()
    return int(found[0])


def _run(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        harness=row["harness"],
        project=row["project"],
        kind=row["kind"],
        parent_run=row["parent_run"],
        policy=row["policy"],
        started_at=_time(row["started_at"]),
        state=row["state"],
        reason=row["reason"],
        ended_at=from_db(row["ended_at"]),
        worker_pid=row["worker_pid"],
        worker_start=row["worker_start"],
        boot=row["boot"],
    )


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


@dataclass(frozen=True, slots=True)
class Books:
    """Everything that a step of a delegation is checked against and written to."""

    config: Config
    policy: str
    delegations: Delegations
    audit: AuditLog
    ledger: Ledger

    def folder(self, ident: str) -> Path:
        """The folder of a delegation, which a worker cannot reach. Raises `DelegationError` when
        there is none."""
        return data_dir() / ROOT / self.delegations.get(ident).id


def books(config: Config) -> Books:
    store = functools.partial(open_store, fleet_path())
    machine = local_machine(config)
    return Books(
        config=config,
        policy=policy_hash(config.delegate),
        delegations=Delegations(data_dir()),
        audit=AuditLog(store, machine, emit=config.fleet.enabled),
        ledger=Ledger(store, machine, emit=config.fleet.enabled),
    )
