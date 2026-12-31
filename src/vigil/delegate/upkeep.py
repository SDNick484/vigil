"""What is left when nobody was there to finish it: runs whose command was killed, and work that was
neither taken nor discarded in time. The service looks when it starts and every few hours, and so
does each delegation command."""

import asyncio
import contextlib
import fcntl
import logging
import os
import signal
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from vigil.config import Config
from vigil.delegate import procs
from vigil.delegate.ledger import RUNNING, Books, Run, books
from vigil.delegate.workspace import ROOT, DelegationError
from vigil.fleet.audit import AuditError
from vigil.paths import data_dir

log = logging.getLogger(__name__)

LOCK = "runner.lock"
"""Locked by the command that runs a worker, for as long as it lives."""
EVERY = 6 * 60 * 60.0
"""Seconds between two looks of the service."""
ACTOR = "upkeep"


@contextlib.contextmanager
def held(folder: Path) -> Iterator[bool]:
    """Hold the lock of the run in `folder`, or get False when its command does."""
    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def tidy(on: Books) -> None:
    """Mark the runs whose command was killed, and prune what is too old. It makes nothing where
    nothing was ever delegated, and raises nothing."""
    if not (data_dir() / ROOT).is_dir():
        return
    try:
        for run in on.ledger.all():
            if run.state == RUNNING:
                _recover(on, run)
        done = on.delegations.expire(audit=on.audit, policy=on.policy)
        for ident in done.pruned:
            if (found := on.ledger.get(ident)) is not None:
                on.ledger.handoff(found, "expired")
        for ident, why in done.failed.items():
            log.warning("delegate: %s could not be pruned: %s", ident, why)
    except (sqlite3.Error, OSError, DelegationError, AuditError) as error:
        log.warning("delegate: the upkeep failed (%s)", type(error).__name__)


def _recover(on: Books, run: Run) -> None:
    try:
        folder = on.folder(run.id)
    except DelegationError:
        _mark(on, run)  # with no folder there is no worker
        return
    with held(folder) as gone:
        # Another command may have marked it since.
        if gone and (now := on.ledger.get(run.id)) is not None and now.state == RUNNING:
            _mark(on, now)


def _mark(on: Books, run: Run) -> None:
    targets = {"delegation": run.id, "project": run.project, "reason": "runner-killed"}
    on.audit.record("delegate-end", "failed", actor=ACTOR, policy=on.policy, targets=targets)
    _kill_worker(run)
    waiting = [one.number for one in on.ledger.requests(run.id) if one.allow is None]
    if on.ledger.end(run.id, "failed", "runner-killed"):
        for number in waiting:
            on.ledger.event(
                run,
                "permission.resolved",
                {"vigil.permission.id": f"{run.id}:{number}", "vigil.permission.outcome": "denied"},
                inferred=True,
            )
        on.ledger.ended(run, "failed", inferred=True)


def _kill_worker(run: Run) -> None:
    """End what is left of the worker, when its process is still the one that was started."""
    pid = run.worker_pid
    if pid is None or run.worker_start is None or run.boot != procs.boot():
        return
    if procs.started(pid) == run.worker_start:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)


async def run(config: Config) -> None:
    """`tidy`, now and every few hours, until cancelled."""
    on = books(config)
    while True:
        await asyncio.to_thread(tidy, on)
        await asyncio.sleep(EVERY)
