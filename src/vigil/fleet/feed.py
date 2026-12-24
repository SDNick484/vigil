"""What tells the live page's streams that the fleet store has new events."""

import asyncio
import contextlib
import threading

_CLOSED_PAUSE = 0.1
"""Seconds that `wait` takes on a feed already closed, so that a loop around it does not spin."""


def _wake(waiter: asyncio.Future[None]) -> None:
    if not waiter.done():
        waiter.set_result(None)


class FleetFeed:
    """The newest `seq` of the fleet store, and a way to wait for a newer one."""

    def __init__(self) -> None:
        self._cursor = 0
        self._closed = False
        self._lock = threading.Lock()
        self._waiters: set[asyncio.Future[None]] = set()

    @property
    def cursor(self) -> int:
        """The newest `seq` published, or 0."""
        return self._cursor

    def publish(self, cursor: int) -> None:
        """Move the cursor to `cursor` and wake the waiters; one that is not newer is ignored.
        Safe to call from any thread."""
        with self._lock:
            if cursor <= self._cursor:
                return
            self._cursor = cursor
        self._wake_all()

    @property
    def closed(self) -> bool:
        """Whether `close` was called."""
        return self._closed

    def close(self) -> None:
        """The service is stopping: every waiter returns at once. Safe to call from any thread,
        and more than once."""
        with self._lock:
            self._closed = True
        self._wake_all()

    def _wake_all(self) -> None:
        with self._lock:
            waiters, self._waiters = self._waiters, set()
        for waiter in waiters:
            with contextlib.suppress(RuntimeError):  # the waiter's event loop is closed
                waiter.get_loop().call_soon_threadsafe(_wake, waiter)

    async def wait(self, after: int, timeout: float) -> int | None:
        """The cursor, once it is past `after` (at once when it already is), or None when
        `timeout` seconds go by first or the feed is closed."""
        if self._closed and self._cursor <= after:
            await asyncio.sleep(min(timeout, _CLOSED_PAUSE))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            with self._lock:
                if self._cursor > after:
                    return self._cursor
                if self._closed:
                    return None
                waiter = loop.create_future()
                self._waiters.add(waiter)
            try:
                async with asyncio.timeout_at(deadline):
                    await waiter
            except TimeoutError:
                return None
            finally:
                with self._lock:
                    self._waiters.discard(waiter)
