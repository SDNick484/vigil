"""The fleet's tasks inside `vigil serve` on a machine with `[fleet] enabled = true`: the collector,
and, when the machine pushes to a hub, the outbox sender. Nothing that goes wrong in them stops the
service around them."""

import asyncio
import contextlib
import functools
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from vigil.fleet import collector, outbox
from vigil.fleet.feed import FleetFeed
from vigil.push import HubPusher

log = logging.getLogger(__name__)

COLLECTOR = "vigil-fleet-collector"
OUTBOX = "vigil-fleet-outbox"


@dataclass(frozen=True, slots=True)
class FleetTasks:
    """What `start` started. A task that died is done, as is one that was stopped."""

    collecting: asyncio.Task[None]
    sending: asyncio.Task[None] | None = None
    """None on a machine that pushes to no hub, as is `sender`."""
    sender: outbox.EventSender | None = None

    def status(self) -> dict[str, object]:
        """What `GET /api/v1/health` says of them. Safe to call from any thread."""
        sending, sender = self.sending, self.sender
        return {
            "collector_running": not self.collecting.done(),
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


def start(
    store: Callable[[], sqlite3.Connection],
    claude_home: Path,
    machine: str,
    feed: FleetFeed,
    scanned: asyncio.Event,
    pusher: HubPusher | None,
) -> FleetTasks:
    """Start the collector for `machine`, and the outbox when there is a `pusher` to send with.
    `scanned` is set by the caller after each scan of the index. The store is first opened by the
    tasks, in their threads, so nothing here waits for it. Call `stop` with the result."""

    def begin(name: str, work: Callable[[], Awaitable[None]]) -> asyncio.Task[None]:
        return asyncio.create_task(_contained(name, work), name=name)

    collecting = begin(
        COLLECTOR,
        functools.partial(collector.run, store, claude_home, machine, feed, scanned),
    )
    if pusher is None:
        return FleetTasks(collecting)
    sender = outbox.EventSender(pusher)
    sending = begin(OUTBOX, functools.partial(outbox.run_outbox, sender, store, feed))
    return FleetTasks(collecting, sending, sender)


async def stop(feed: FleetFeed, tasks: FleetTasks) -> None:
    """End the streams that wait on `feed`, then the `tasks`. Each finishes the pass or the step it
    is in, so that no connection is left open."""
    feed.close()
    running = [task for task in (tasks.collecting, tasks.sending) if task is not None]
    for task in running:
        task.cancel()
    for task in running:
        with contextlib.suppress(asyncio.CancelledError):
            await task
