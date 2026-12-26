"""Whether this machine has a harness. It names no adapter, so a hub can import it."""

import asyncio

from vigil.harness import Harness

LOOK_EVERY = 60.0
"""How often (s) a harness that this machine does not have is looked for: one `stat`."""


def is_here(harness: Harness) -> bool:
    """Whether `harness` has kept a session on this machine."""
    return harness.root().is_dir()


async def until_here(harness: Harness, every: float = LOOK_EVERY) -> None:
    """Return when `harness` is on this machine: at once, or when it has its first session."""
    while not await asyncio.to_thread(is_here, harness):
        await asyncio.sleep(every)
