"""The fleet's tasks inside `vigil serve` on a machine with `[fleet] enabled = true`: the collector,
retention, and, when the machine pushes to a hub, the outbox sender. A hub runs retention alone.
Nothing that goes wrong in them stops the service around them."""

import asyncio
import contextlib
import functools
import logging
import sqlite3
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from vigil.fleet import collector, outbox, retention
from vigil.fleet.feed import FleetFeed
from vigil.harness import Harness
from vigil.harness.here import until_here
from vigil.push import HubPusher

log = logging.getLogger(__name__)

COLLECTOR = "vigil-fleet-collector"
OUTBOX = "vigil-fleet-outbox"
RETENTION = "vigil-fleet-retention"


@dataclass(frozen=True, slots=True)
class Observed:
    """A harness besides Claude Code, and what its watcher tells its collector (`start`)."""

    harness: Harness
    scanned: asyncio.Event
    changes: deque[Path]


@dataclass(frozen=True, slots=True)
class FleetTasks:
    """What `start` started. A task that died is done, as is one that was stopped."""

    collecting: asyncio.Task[None]
    retaining: asyncio.Task[None]
    sending: asyncio.Task[None] | None = None
    """None on a machine that pushes to no hub, as is `sender`."""
    sender: outbox.EventSender | None = None
    observing: tuple[asyncio.Task[None], ...] = ()
    """The collector of each other harness. It waits while this machine does not have it."""

    def status(self) -> dict[str, object]:
        """What `GET /api/v1/health` says of them. Safe to call from any thread."""
        sending, sender = self.sending, self.sender
        return {
            "collector_running": not any(
                task.done() for task in (self.collecting, *self.observing)
            ),
            "sender_running": None if sending is None else not sending.done(),
            "last_error": None if sender is None else sender.last_error,
            "dropped_total": 0 if sender is None else sender.dropped_total,
        }


async def _contained(name: str, work: Callable[[], Awaitable[None]]) -> None:
    """Do `work`, and log its failure by type only: the text can hold a path or a transcript
    line. It is not started again."""
    try:
        await work()
    except Exception as error:
        log.error("%s stopped (%s): restart vigil to start it again", name, type(error).__name__)


def _begin(name: str, work: Callable[[], Awaitable[None]]) -> asyncio.Task[None]:
    return asyncio.create_task(_contained(name, work), name=name)


def start(
    store: Callable[[], sqlite3.Connection],
    harness: Harness,
    machine: str,
    feed: FleetFeed,
    scanned: asyncio.Event,
    pusher: HubPusher | None,
    changes: deque[Path] | None = None,
    touches: Callable[[], collector.TouchKeeper] | None = None,
    others: Sequence[Observed] = (),
) -> FleetTasks:
    """Start the collector for `machine`, retention, and the outbox when there is a `pusher` to
    send with. `scanned` is set by the caller after each scan of every transcript, and `changes`
    gets the files it sees change in between. `touches` makes what keeps the files that tool calls
    used, when they are kept: neither the feed nor the outbox gets them. Each collector has one of
    its own, as each works in a thread of its own. Each of `others` gets a collector once this
    machine has it. The store is first opened by the tasks, in their threads, so
    nothing here waits for it. Call `stop` with the result."""

    collecting = _begin(
        COLLECTOR,
        functools.partial(
            collector.run,
            store,
            harness,
            machine,
            feed,
            scanned,
            changes=changes,
            touches=None if touches is None else touches(),
        ),
    )

    async def observe(other: Observed) -> None:
        await until_here(other.harness)
        await collector.run(
            store,
            other.harness,
            machine,
            feed,
            other.scanned,
            changes=other.changes,
            touches=None if touches is None else touches(),
        )

    observing = tuple(
        _begin(f"vigil-{other.harness.id}-collector", functools.partial(observe, other))
        for other in others
    )
    retaining = _begin(
        RETENTION,
        functools.partial(
            retention.run,
            store,
            retention.COLLECTOR,
            sends=pusher is not None,
            harnesses=(harness, *(other.harness for other in others)),
        ),
    )
    if pusher is None:
        return FleetTasks(collecting, retaining, observing=observing)
    sender = outbox.EventSender(pusher)
    sending = _begin(OUTBOX, functools.partial(outbox.run_outbox, sender, store, feed))
    return FleetTasks(collecting, retaining, sending, sender, observing)


def start_hub(store: Callable[[], sqlite3.Connection], path: Path) -> asyncio.Task[None]:
    """Start the one task a hub has, retention, which leaves it to the first batch to create the
    store at `path`. End it with `end`."""
    work = functools.partial(retention.run, store, retention.HUB, exists=path.is_file)
    return _begin(RETENTION, work)


async def end(*tasks: asyncio.Task[None] | None) -> None:
    """Cancel the `tasks` that are not None, and wait for each to finish what it is doing."""
    running = [task for task in tasks if task is not None]
    for task in running:
        task.cancel()
    for task in running:
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def stop(feed: FleetFeed, tasks: FleetTasks) -> None:
    """End the streams that wait on `feed`, then the `tasks`. Each finishes the pass or the step it
    is in, so that no connection is left open."""
    feed.close()
    await end(tasks.collecting, *tasks.observing, tasks.sending, tasks.retaining)
