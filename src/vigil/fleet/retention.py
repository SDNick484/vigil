"""Retention: old events are deleted, so that `fleet.db` stays small.

A hub keeps tool, usage, and state events for `HUB` days, and a collector keeps its events for
`COLLECTOR` days. What is deleted is always:

- an event of a run that has ended, and whose rollup already holds what the event adds to it
  (`vigil.fleet.rollups.fold`, committed before the first event goes);
- on a machine that sends to a hub, an event the hub has acknowledged.

A run that has not ended keeps everything. So do the start and end of every run, hand-offs, and the
audit log. Of a run that goes on past the cutoff, its last event before it and the state it was in
stay as well, so that what is drawn after the cutoff is whole.

Nothing here touches the outbox cursor or a `seq`: SQLite never gives a `seq` out twice
(`AUTOINCREMENT`)."""

import asyncio
import contextlib
import functools
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from vigil.fleet.events import EVENT_NAMES
from vigil.fleet.outbox import HUB as HUB_CURSOR
from vigil.fleet.rollups import ENDS, IN_TIME, fold, refresh
from vigil.fleet.store import epoch, prune_cursors
from vigil.fleet.threads import in_thread
from vigil.index.db import to_db

log = logging.getLogger(__name__)

BATCH = 500
"""The most events deleted in one transaction."""
PAUSE = 0.01
"""Seconds between two transactions of a pass, for whoever else waits to write."""
EVERY = timedelta(days=1)
"""The time between two passes."""
LOOK_EVERY = 3600.0
"""Seconds between two looks at the clock. A wait of a whole day would not count the time a laptop
is asleep."""


@dataclass(frozen=True, slots=True)
class Policy:
    """What one kind of vigil deletes."""

    keep: timedelta
    names: tuple[str, ...]
    """The events that expire."""
    is_outbox: bool
    """Whether the store is also what is still to be sent."""


HUB = Policy(
    timedelta(days=30),
    ("session.state_changed", "tool.finished", "tool.started", "usage.recorded"),
    is_outbox=False,
)
COLLECTOR = Policy(
    timedelta(days=45),
    tuple(
        sorted(
            EVENT_NAMES
            - {*ENDS, "session.started", "agent.started", "handoff.changed", "audit.recorded"}
        )
    ),
    is_outbox=True,
)


@contextlib.contextmanager
def _writing(conn: sqlite3.Connection) -> Iterator[None]:
    """One transaction that holds the write lock from its start, so nothing it reads can change."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


def _acknowledged(conn: sqlite3.Connection, policy: Policy, *, sends: bool) -> int | None:
    """The last `seq` that may be deleted, or None for no limit: on a hub, and on a machine that
    has no hub and never had one."""
    if not policy.is_outbox:
        return None
    row = conn.execute(
        "SELECT seq FROM cursors WHERE machine = ? AND epoch = ?", (HUB_CURSOR, epoch(conn))
    ).fetchone()
    if row is None:
        return 0 if sends else None
    return int(row[0])


def _names(policy: Policy) -> str:
    return f"name IN {policy.names} "


def _expired_runs(
    conn: sqlite3.Connection, policy: Policy, cutoff: datetime, acknowledged: int | None
) -> list[tuple[str, str]]:
    """The ended runs that have events to delete."""
    rows = conn.execute(
        "SELECT DISTINCT events.machine, events.run FROM events "
        "JOIN runs ON runs.machine = events.machine AND runs.run = events.run "
        f"WHERE {_names(policy)}AND observed_at < ? AND seq <= ? AND ended_at IS NOT NULL",
        (to_db(cutoff), _limit(acknowledged)),
    )
    return [(row[0], row[1]) for row in rows]


def _limit(acknowledged: int | None) -> int:
    return 2**63 - 1 if acknowledged is None else acknowledged


def _kept(conn: sqlite3.Connection, machine: str, run: str, folded_to: datetime) -> list[int]:
    """The events from before `folded_to` that stay, because the run went on after it: its last
    one, and its last state."""
    key = {"machine": machine, "run": run, "to": to_db(folded_to)}
    went_on = conn.execute(
        "SELECT 1 FROM runs WHERE machine = :machine AND run = :run AND ended_at >= :to", key
    ).fetchone()
    if went_on is None:
        return []
    last = (
        "SELECT seq FROM events WHERE machine = :machine AND run = :run AND observed_at < :to "
        f"AND {IN_TIME}"
    )
    newest = "ORDER BY observed_at DESC, seq DESC LIMIT 1"
    queries = (last + newest, last + "AND name = 'session.state_changed' " + newest)
    return [row[0] for query in queries for row in conn.execute(query, key)]


def _delete(
    conn: sqlite3.Connection,
    policy: Policy,
    machine: str,
    run: str,
    cutoff: datetime,
    kept: list[int],
    acknowledged: int | None,
) -> int:
    """Delete up to `BATCH` expired events of `run`, only such as its rollup no longer needs.
    Returns how many. An event too far ahead of the hub's clock was never in the rollup."""
    # `folded_to` is not the cutoff: an old event that reopens the run can arrive after the fold.
    marks = ", ".join("?" * len(kept))
    return conn.execute(
        "DELETE FROM events WHERE seq IN (SELECT seq FROM events "
        "JOIN rollups ON rollups.machine = events.machine AND rollups.run = events.run "
        f"WHERE events.machine = ? AND events.run = ? AND {_names(policy)}AND observed_at < ? "
        f"AND (observed_at < folded_to OR (folded_to IS NOT NULL AND NOT {IN_TIME})) "
        f"AND seq <= ? AND seq NOT IN ({marks}) LIMIT {BATCH})",
        (machine, run, to_db(cutoff), _limit(acknowledged), *kept),
    ).rowcount


def sweep(
    conn: sqlite3.Connection, policy: Policy, now: datetime, *, sends: bool = False
) -> Iterator[int]:
    """One pass, as of `now`: write the rollups that are missing, then delete what has expired. It
    yields after each transaction, with the number of events deleted in it, and may be left off
    there: the next pass goes on. `sends` says that this machine has a hub to send to."""
    cutoff = now - policy.keep
    with _writing(conn):
        prune_cursors(conn)
    yield 0
    missing = conn.execute(
        "SELECT runs.machine, runs.run FROM runs "
        "LEFT JOIN rollups ON rollups.machine = runs.machine AND rollups.run = runs.run "
        "WHERE runs.ended_at IS NOT NULL AND rollups.ended_at IS NOT runs.ended_at"
    ).fetchall()
    for machine, run in missing:
        with _writing(conn):
            refresh(conn, machine, run)
        yield 0
    acknowledged = _acknowledged(conn, policy, sends=sends)
    for machine, run in _expired_runs(conn, policy, cutoff, acknowledged):
        with _writing(conn):
            folded_to = fold(conn, machine, run, cutoff)
            kept = [] if folded_to is None else _kept(conn, machine, run, folded_to)
        yield 0
        deleted = BATCH
        while folded_to is not None and deleted == BATCH:
            with _writing(conn):
                # Asked again each time: a hub that was put back moves the cursor back.
                acknowledged = _acknowledged(conn, policy, sends=sends)
                deleted = _delete(conn, policy, machine, run, cutoff, kept, acknowledged)
            yield deleted


def _pass(
    store: Callable[[], sqlite3.Connection],
    policy: Policy,
    now: datetime,
    stopping: threading.Event,
    *,
    sends: bool,
) -> None:
    deleted = 0
    with contextlib.closing(store()) as conn:
        for count in sweep(conn, policy, now, sends=sends):
            deleted += count
            if stopping.wait(PAUSE):
                break
    if deleted:
        log.info("fleet: retention deleted %d events", deleted)


async def _until_stopped(work: Callable[[], None], stopping: threading.Event) -> None:
    """Run `work` in a thread. When cancelled, set `stopping`, and wait for it to end."""
    task = asyncio.ensure_future(in_thread(work))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        stopping.set()
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # retrieved, or asyncio would log it with its text
        raise


async def run(
    store: Callable[[], sqlite3.Connection],
    policy: Policy,
    *,
    sends: bool = False,
    exists: Callable[[], bool] = lambda: True,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    look_every: float = LOOK_EVERY,
) -> None:
    """Do a pass at once, and then one a day by `clock`, until cancelled. A pass that fails is
    logged by the type of its error, and tried again at the next look. While the store does not
    `exists`, there is nothing to do, and none is created."""
    stopping = threading.Event()
    last: datetime | None = None
    while True:
        now = clock()
        due = last is None or not last <= now < last + EVERY  # also when the clock was set back
        if due and exists():
            work = functools.partial(_pass, store, policy, now, stopping, sends=sends)
            try:
                await _until_stopped(work, stopping)
                last = now
            except Exception as error:
                log.warning("fleet: retention failed: %s", type(error).__name__)
        await asyncio.sleep(look_every)
