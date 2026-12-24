"""The fleet's tasks inside `vigil serve` on a machine with `[fleet] enabled = true`: the collector,
and, when the machine pushes to a hub, the outbox sender. Nothing that goes wrong in them stops the
service around them."""

import asyncio
import contextlib
import functools
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from vigil.fleet import collector, outbox
from vigil.fleet.feed import FleetFeed
from vigil.push import HubPusher

log = logging.getLogger(__name__)

COLLECTOR = "vigil-fleet-collector"
OUTBOX = "vigil-fleet-outbox"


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
) -> list[asyncio.Task[None]]:
    """Start the collector for `machine`, and the outbox when there is a `pusher` to send with.
    `scanned` is set by the caller after each scan of the index. Call `stop` with the result."""
    # Two connections that create the file at the same moment can fail with "database is locked",
    # so it is made here, before the tasks and the pages use it. If that fails, so will the
    # collector's first pass, which logs it and tries again.
    with contextlib.suppress(Exception):
        store().close()
    work: dict[str, Callable[[], Awaitable[None]]] = {
        COLLECTOR: functools.partial(collector.run, store, claude_home, machine, feed, scanned)
    }
    if pusher is not None:
        sender = outbox.EventSender(pusher)
        work[OUTBOX] = functools.partial(outbox.run_outbox, sender, store, feed)
    return [asyncio.create_task(_contained(name, run), name=name) for name, run in work.items()]


async def stop(feed: FleetFeed, tasks: Sequence[asyncio.Task[None]]) -> None:
    """End the streams that wait on `feed`, then the `tasks`. Each finishes the pass or the step it
    is in, so that no connection is left open."""
    feed.close()
    for task in tasks:
        task.cancel()
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError):
            await task
