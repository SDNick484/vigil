"""Retention: old events are deleted, so that `fleet.db` stays small.

A hub keeps tool, usage, and state events for `HUB` days, and a collector keeps its events for
`COLLECTOR` days. What is deleted is always:

- an event of a run that has ended, or that never got an end and is over all the same, as far as can
  be told (below), and whose rollup already holds what the event adds to it
  (`vigil.fleet.rollups.fold`, committed before the first event goes);
- on a machine that sends to a hub, an event the hub has acknowledged.

A session that vigil never saw running gets no end. Its newest event is taken for one, in a rollup
marked as a guess, once no run of the session has an event as new as the time that events are kept.
The session is the unit, so an agent that is quiet is not over while its session goes on, nor a
session while an agent of it does. No end is recorded: the run stays as it is drawn, and the next
event goes on with it. `_quiet` has the rest of the rule, which is not the same for both:

- a collector asks the session registry. It leaves a session that is listed there alone, and every
  session of a harness whose registry cannot be read. It also leaves one that the store says was
  ever listed, since the collector ends that one itself, and one whose files may not all be read;
- a hub has no registry. A machine that is silent proves nothing about its runs, so all the hub goes
  by is that their events are old, and that it was sent none of them within the last day.

Any other run with no end keeps everything. So do the start and end of every run, hand-offs, and the
audit log. Of a run that goes on past the cutoff, its last event before it and the state it was in
stay as well, so that what is drawn after the cutoff is whole. Of one whose end is a guess, what is
as new as the guess stays, and the state before it, for as long as the run does not go on.

Nothing here touches the outbox cursor or a `seq`: SQLite never gives a `seq` out twice
(`AUTOINCREMENT`)."""

import asyncio
import contextlib
import functools
import logging
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from vigil.fleet.events import EVENT_NAMES
from vigil.fleet.outbox import HUB as HUB_CURSOR
from vigil.fleet.rollups import ENDS, IN_TIME, fold, refresh
from vigil.fleet.store import epoch, prune_cursors
from vigil.fleet.threads import in_thread
from vigil.harness import Harness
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
SETTLED = timedelta(days=1)
"""How long a hub must not have been sent anything of a run before it guesses that the run is over.
A machine that sends its old events again does so in many batches: a pass can come between two."""

type Listed = Mapping[str, Collection[str]]
"""The sessions that are running, by the id of their harness. One that cannot tell is not in it."""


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


_QUIET = (
    "SELECT machine, run, harness, session FROM runs "
    "WHERE ended_at IS NULL AND last_event_at < :cutoff AND (machine, session) NOT IN "
    "(SELECT machine, session FROM runs WHERE last_event_at >= :cutoff) "
)
# What the collector says of a session that is over and that it will not end itself: it is idle, and
# was never listed. Before its files were all read it has no state. See `idle_sessions`.
_QUIET_HERE = _QUIET + (
    "AND NOT EXISTS (SELECT 1 FROM runs AS main WHERE main.machine = runs.machine "
    "AND main.run = runs.session AND main.ended_at IS NULL "
    "AND (main.state != 'idle' OR main.listed OR main.state_source = 'registry')) "
)
_QUIET_ON_HUB = _QUIET + (
    "AND NOT EXISTS (SELECT 1 FROM events WHERE events.machine = runs.machine "
    "AND events.run = runs.run AND received_at >= :settled) "
)


def _quiet(
    conn: sqlite3.Connection,
    policy: Policy,
    now: datetime,
    listed: Listed,
    only: tuple[str, str] | None = None,
) -> list[tuple[str, str]]:
    """The runs, or whether it is `only` that one, with no end whose newest event may be taken for
    it (see the top of this module)."""
    query = _QUIET_HERE if policy.is_outbox else _QUIET_ON_HUB
    values = {"cutoff": to_db(now - policy.keep), "settled": to_db(now - SETTLED)}
    if only is not None:
        query += "AND machine = :machine AND run = :run"
        values |= {"machine": only[0], "run": only[1]}
    return [
        (row["machine"], row["run"])
        for row in conn.execute(query, values)
        if not policy.is_outbox
        or row["session"] not in listed.get(row["harness"], [row["session"]])
    ]


def _is_guessed(conn: sqlite3.Connection, machine: str, run: str) -> bool:
    """Whether the rollup of a run with no end is that of its newest event."""
    row = conn.execute(
        "SELECT 1 FROM runs JOIN rollups ON rollups.machine = runs.machine "
        "AND rollups.run = runs.run AND rollups.ended_at = runs.last_event_at "
        "WHERE runs.machine = ? AND runs.run = ? AND guessed",
        (machine, run),
    ).fetchone()
    return row is not None


def _has_expired(
    conn: sqlite3.Connection,
    policy: Policy,
    key: tuple[str, str],
    cutoff: datetime,
    acknowledged: int | None,
) -> bool:
    """Whether a run whose end is a guess has events to delete. Most have none: they are looked at
    in every pass, and their detail went in the first."""
    machine, run = key
    row = conn.execute(
        "SELECT last_event_at FROM runs WHERE machine = ? AND run = ?", (machine, run)
    ).fetchone()
    kept = _kept(conn, machine, run, datetime.fromisoformat(row[0]))
    marks = ", ".join("?" * len(kept))
    found = conn.execute(
        f"SELECT 1 FROM events WHERE machine = ? AND run = ? AND {_names(policy)}"
        f"AND observed_at < ? AND (observed_at < ? OR NOT {IN_TIME}) "
        f"AND seq <= ? AND seq NOT IN ({marks}) LIMIT 1",
        (machine, run, to_db(cutoff), row[0], _limit(acknowledged), *kept),
    )
    return found.fetchone() is not None


def _limit(acknowledged: int | None) -> int:
    return 2**63 - 1 if acknowledged is None else acknowledged


def _kept(conn: sqlite3.Connection, machine: str, run: str, folded_to: datetime) -> list[int]:
    """The events from before `folded_to` that stay, because the run went on after it: its last
    one, and its last state. Of a run whose end is a guess, only the state: its newest event is not
    from before `folded_to`."""
    key = {"machine": machine, "run": run, "to": to_db(folded_to)}
    went_on = conn.execute(
        "SELECT ended_at IS NULL FROM runs WHERE machine = :machine AND run = :run "
        "AND (ended_at IS NULL OR ended_at >= :to)",
        key,
    ).fetchone()
    if went_on is None:
        return []
    last = (
        "SELECT seq FROM events WHERE machine = :machine AND run = :run AND observed_at < :to "
        f"AND {IN_TIME}"
    )
    newest = "ORDER BY observed_at DESC, seq DESC LIMIT 1"
    queries = [last + "AND name = 'session.state_changed' " + newest]
    if not went_on[0]:
        queries.append(last + newest)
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


def _trim(
    conn: sqlite3.Connection,
    policy: Policy,
    key: tuple[str, str],
    cutoff: datetime,
    *,
    sends: bool,
    is_over: Callable[[tuple[str, str]], object],
) -> Iterator[int]:
    """Delete what has expired of the run `key` (machine and run) for as long as it `is_over`, which
    is asked in each transaction. Yields as `sweep` does."""
    machine, run = key
    with _writing(conn):
        folded_to = fold(conn, machine, run, cutoff) if is_over(key) else None
        kept = [] if folded_to is None else _kept(conn, machine, run, folded_to)
    yield 0
    deleted = BATCH
    while folded_to is not None and deleted == BATCH:
        with _writing(conn):
            # Asked again each time: a hub that was put back moves the cursor back.
            acknowledged = _acknowledged(conn, policy, sends=sends)
            deleted = 0
            if is_over(key):
                deleted = _delete(conn, policy, machine, run, cutoff, kept, acknowledged)
        yield deleted


def sweep(
    conn: sqlite3.Connection,
    policy: Policy,
    now: datetime,
    *,
    sends: bool = False,
    listed: Listed | None = None,
) -> Iterator[int]:
    """One pass, as of `now`: write the rollups that are missing, then delete what has expired. It
    yields after each transaction, with the number of events deleted in it, and may be left off
    there: the next pass goes on. `sends` says that this machine has a hub to send to, and `listed`
    which sessions are running. A collector takes no run of a harness that is not in it to be over;
    a hub does not look at it."""
    cutoff = now - policy.keep
    quiet = functools.partial(_quiet, conn, policy, now, listed or {})
    with _writing(conn):
        prune_cursors(conn)
    yield 0
    missing = conn.execute(
        "SELECT runs.machine, runs.run FROM runs "
        "LEFT JOIN rollups ON rollups.machine = runs.machine AND rollups.run = runs.run "
        "WHERE runs.ended_at IS NOT NULL AND (rollups.ended_at IS NOT runs.ended_at OR guessed)"
    ).fetchall()
    for machine, run in missing:
        with _writing(conn):
            refresh(conn, machine, run)
        yield 0
    for key in quiet():
        if _is_guessed(conn, *key):
            continue
        with _writing(conn):
            if quiet(key):  # something of it can have arrived since
                refresh(conn, *key, guess=True)
        yield 0
    acknowledged = _acknowledged(conn, policy, sends=sends)
    for key in _expired_runs(conn, policy, cutoff, acknowledged):
        yield from _trim(conn, policy, key, cutoff, sends=sends, is_over=lambda _: True)
    for key in quiet():
        if _has_expired(conn, policy, key, cutoff, acknowledged):
            yield from _trim(conn, policy, key, cutoff, sends=sends, is_over=quiet)


def _listed(harnesses: Iterable[Harness]) -> dict[str, Collection[str]]:
    """The sessions in the registry of each of `harnesses` now. A harness that does not tell which
    of its sessions run, or cannot now, is left out."""
    found: dict[str, Collection[str]] = {}
    for harness in harnesses:
        try:
            # An empty registry and a home that is not there, as on a drive that is not mounted, are
            # read alike.
            if harness.capabilities.live != "yes" or not harness.root().is_dir():
                continue
            running = harness.live(skip_gone=True)
        except Exception as error:
            log.warning("fleet: retention cannot read a registry: %s", type(error).__name__)
            continue
        if running is not None:
            found[harness.id] = running.keys()
    return found


def _pass(
    store: Callable[[], sqlite3.Connection],
    policy: Policy,
    now: datetime,
    stopping: threading.Event,
    *,
    sends: bool,
    harnesses: Collection[Harness],
) -> None:
    deleted = 0
    listed = _listed(harnesses)
    with contextlib.closing(store()) as conn:
        for count in sweep(conn, policy, now, sends=sends, listed=listed):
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
    harnesses: Collection[Harness] = (),
    exists: Callable[[], bool] = lambda: True,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    look_every: float = LOOK_EVERY,
) -> None:
    """Do a pass at once, and then one a day by `clock`, until cancelled. A pass that fails is
    logged by the type of its error, and tried again at the next look. While the store does not
    `exists`, there is nothing to do, and none is created. Each pass of a collector asks its
    `harnesses` which sessions are running: all those the store has runs of, or the runs of the
    others that never got an end keep their events."""
    stopping = threading.Event()
    last: datetime | None = None
    while True:
        now = clock()
        due = last is None or not last <= now < last + EVERY  # also when the clock was set back
        if due and exists():
            work = functools.partial(
                _pass, store, policy, now, stopping, sends=sends, harnesses=harnesses
            )
            try:
                await _until_stopped(work, stopping)
                last = now
            except Exception as error:
                log.warning("fleet: retention failed: %s", type(error).__name__)
        await asyncio.sleep(look_every)
