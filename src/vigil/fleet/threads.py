"""Running blocking work of the fleet tasks in a thread."""

import asyncio
import contextlib
from collections.abc import Callable


async def in_thread[T](work: Callable[[], T]) -> T:
    """Run `work` in a thread. When cancelled, even more than once, wait for it to end, so that no
    connection it opened outlives the caller."""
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
