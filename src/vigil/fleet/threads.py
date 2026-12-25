"""Running blocking work of the fleet tasks in a thread."""

import asyncio
import contextlib
from collections.abc import Callable
from concurrent.futures import Executor


async def in_thread[T](work: Callable[[], T], executor: Executor | None = None) -> T:
    """Run `work` in a thread, one of `executor` when it is given. When cancelled, even more than
    once, wait for it to end, so that no connection it opened outlives the caller."""
    task: asyncio.Future[T]
    if executor is None:
        task = asyncio.ensure_future(asyncio.to_thread(work))
    else:
        task = asyncio.get_running_loop().run_in_executor(executor, work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # retrieved, or asyncio would log it with its text
        raise
