"""The outbox sender: a machine's fleet events to its hub, `POST /ingest/{machine}/events`.

The hub's cursor decides what is sent. Every answer names the last `seq` the hub holds without a
gap, and the machine goes on from there, in either direction: a hub that lost its data is sent
everything again. An event the hub's rules refuse is dropped there and counted, and does not hold
up the ones after it."""

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from vigil.fleet.events import to_wire
from vigil.fleet.feed import FleetFeed
from vigil.fleet.store import batch_after, epoch, get_cursor, last_seq, set_cursor
from vigil.push import HubPusher, PushError

log = logging.getLogger(__name__)

EVENTS_FORMAT = 1
MAX_BATCH_BYTES = 262_144
"""Most bytes of events in one batch; the hub takes a body twice this size."""
SEND_EVERY = 2.0
"""Seconds between two looks at the store when nothing says there is more."""
MORE_AFTER = 0.2
"""Seconds between two batches while there is more to send."""
BACKOFF_START = 5.0
"""Seconds to wait after a first failure; each further failure doubles it."""
BACKOFF_MAX = 300.0
"""Most seconds to wait between two tries."""
HUB = "hub"
"""The machine name of the cursor row that says how far the hub has taken this store."""
ERRORS_KEPT = 32
"""How many different errors a sender remembers, so as to log each only once."""


def _count(answer: dict[str, Any], key: str) -> int | None:
    """The whole number from 0 up at `key` in the hub's answer, or None."""
    value = answer.get(key)
    return value if type(value) is int and value >= 0 else None


class EventSender:
    """Sends the events of a store to the hub of `pusher`, one batch for each `step`. `clock`
    (monotonic seconds) times the back-off. One step runs at a time."""

    def __init__(self, pusher: HubPusher, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._pusher = pusher
        self._clock = clock
        self._backoff = 0.0
        """The current back-off in seconds; 0 when the last batch was taken."""
        self._retry_at: float | None = None
        self._last_error: str | None = None
        self._logged: dict[str, None] = {}
        """The errors that were logged, oldest first."""
        self._dropped_total = 0

    @property
    def last_error(self) -> str | None:
        """Why the last batch failed, or how many of its events the hub dropped; else None."""
        return self._last_error

    @property
    def dropped_total(self) -> int:
        """How many events the hub has said it dropped since this sender was made."""
        return self._dropped_total

    @property
    def retry_in(self) -> float:
        """Seconds left of the back-off; 0 when there is none."""
        return 0.0 if self._retry_at is None else max(0.0, self._retry_at - self._clock())

    def step(self, conn: sqlite3.Connection) -> float:
        """Send the next batch, if there is one, and return the seconds until the next step. It
        sends even during a back-off, which the caller keeps to, and it never raises."""
        try:
            return self._send(conn)
        except PushError as error:
            return self._failed(str(error))
        except Exception as error:
            return self.store_failed(error)

    def store_failed(self, error: Exception) -> float:
        """Back off because the store could not be used, and return the seconds to wait. Only the
        type of `error` is kept: its text can hold a path."""
        return self._failed(f"the fleet store failed ({type(error).__name__})")

    def _send(self, conn: sqlite3.Connection) -> float:
        store = epoch(conn)
        cursor = get_cursor(conn, HUB, store)
        batch = batch_after(conn, cursor, max_bytes=MAX_BATCH_BYTES)
        if not batch:
            return SEND_EVERY
        body = {
            "format": EVENTS_FORMAT,
            "epoch": store,
            "first_seq": batch[0][0],
            "events": [to_wire(event) for _, event in batch],
        }
        status, answer = self._pusher.exchange_json("POST", "events", json.dumps(body).encode())
        if status == 404:
            self._wait("the hub does not accept events yet", BACKOFF_MAX)
            return BACKOFF_MAX
        if status != 200:
            return self._failed(f"the hub answered HTTP {status}")
        acked = _count(answer, "acked")
        if acked is None:
            return self._failed("the hub's answer has no valid cursor")
        if acked == cursor:
            return self._failed("the hub took a batch and did not move its cursor")
        # A hub can be ahead when this store was put back from an older copy. The numbers past
        # the batch then belong to events it was never sent, so they are not skipped.
        acked = min(acked, batch[-1][0])
        set_cursor(conn, HUB, store, acked)
        self._backoff = 0.0
        self._retry_at = None
        dropped = min(_count(answer, "dropped") or 0, len(batch))
        self._dropped_total += dropped
        self._note(
            f"the hub dropped {dropped} of the {len(batch)} events in the last batch"
            if dropped
            else None
        )
        return MORE_AFTER if last_seq(conn) > acked else SEND_EVERY

    def _failed(self, reason: str) -> float:
        self._backoff = min(self._backoff * 2, BACKOFF_MAX) if self._backoff else BACKOFF_START
        self._wait(reason, self._backoff)
        return self._backoff

    def _wait(self, reason: str, seconds: float) -> None:
        self._retry_at = self._clock() + seconds
        self._note(reason)

    def _note(self, error: str | None) -> None:
        """Set `last_error`, and log it the first time. None of the texts holds an event or a
        credential: they are fixed words with counts, an HTTP status, or the type of an exception,
        and those of a `PushError`, which can name the hub or the file of a credential."""
        self._last_error = error
        if error is None or error in self._logged:
            return
        if len(self._logged) >= ERRORS_KEPT:
            del self._logged[next(iter(self._logged))]
        self._logged[error] = None
        log.warning("fleet: sending events: %s", error)


async def _in_thread(work: Callable[[], float]) -> float:
    """Run `work` in a thread. When cancelled, even more than once, wait for it to end, so that no
    connection it opened outlives the caller (as `vigil.fleet.collector` does)."""
    task = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # retrieved, or asyncio would log it with its text
        raise


async def run_outbox(
    sender: EventSender, store: Callable[[], sqlite3.Connection], feed: FleetFeed
) -> None:
    """Send events until cancelled: a step, then a wait for the time it asks for or for `feed` to
    pass what it held before the step, whichever is first. New events do not cut a back-off short,
    or a busy machine would ask a failing hub again with every one of them.

    `store` opens the fleet store. It is called in a worker thread for each step, and the
    connection is closed there."""

    def step() -> float:
        try:
            with contextlib.closing(store()) as conn:
                return sender.step(conn)
        except Exception as error:
            return sender.store_failed(error)

    while True:
        seen = feed.cursor
        wait = await _in_thread(step)
        if sender.retry_in > 0:
            await asyncio.sleep(sender.retry_in)
        else:
            await feed.wait(seen, wait)
