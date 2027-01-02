"""The FastAPI application: `create_app` wires the routers, the loopback guard and the watcher."""

import asyncio
import contextlib
import functools
import sqlite3
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, FastAPI

import vigil
from vigil.commit import running_commit
from vigil.config import Config
from vigil.fleet import service as fleet_service
from vigil.fleet.audit import AuditError, AuditLog
from vigil.fleet.store import open_store
from vigil.harness.adapters import claude_code, others
from vigil.harness.here import until_here
from vigil.hub import HUB_DIR, HubStore
from vigil.index.db import connect
from vigil.index.scanner import ScanStats
from vigil.maps import store as hub_maps
from vigil.mounts import WatchMode
from vigil.paths import data_dir, fleet_path, index_path, maps_path, touches_path
from vigil.peers import CACHE_DIR, PeerHub, local_machine
from vigil.push import HubPusher, build_snapshot, run_push_loop
from vigil.review.runner import STOPPED
from vigil.review.store import fail_if_running, fail_running
from vigil.touches import share
from vigil.touches import store as touches
from vigil.touches.view import Maps
from vigil.web import (
    LiveStatus,
    WebState,
    analysis,
    analysis_pages,
    api,
    auth,
    fleet,
    healthz,
    hub_pages,
    ingest,
    maps,
    pages,
    review,
    scorecard,
    start_pages,
    watcher,
)
from vigil.web.audit import refuse_unrecorded
from vigil.web.security import LoopbackGuard

# Append point: include a router by appending one line.
ROUTERS: list[APIRouter] = [
    api.router,
    api.actions,
    pages.router,
    auth.router,
    review.router,
    ingest.router,
    hub_pages.router,
    analysis.router,
    analysis_pages.router,
    start_pages.router,
    healthz.router,
    fleet.router,
    maps.router,
    scorecard.router,
]

FLEET_CHANGES_KEPT = 4096
"""How many changed files wait for the fleet collector at most; older ones are dropped."""


def _no_index() -> sqlite3.Connection:
    """A hub's index connection factory: a hub has no index."""
    raise RuntimeError("hub mode has no index")


def create_app(
    config: Config,
    *,
    conn_factory: Callable[[], sqlite3.Connection] | None = None,
    start_watcher: bool = True,
    peer_transport: httpx.BaseTransport | None = None,
    access_transport: httpx.BaseTransport | None = None,
    hub_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """The vigil web service.

    `conn_factory` opens an index connection (default: the index in the data dir); handlers open
    one per request and close it. With `start_watcher`, the app scans the transcripts under
    `config.claude_home` on startup and keeps the index current while it runs (`watcher.run`).
    Every request passes `LoopbackGuard` first. With `config.server.token_file` set, remote
    access is on: the token is read and the cookie signing key loaded (or created) in the data
    dir now, and AuthError is raised when either cannot be used (`vigil.web.auth.load_auth`).
    `config.peers` are asked for their sessions when a page lists them (`vigil.peers`);
    `peer_transport` replaces the network for those requests (tests). On startup, reviews left
    `running` by an earlier run of the service are marked failed (`vigil.review.store`); on
    shutdown, a review in progress has its `claude` stopped and is marked failed. The commit that
    is running is looked up here, once (`vigil.commit.running_commit`).

    In hub mode (`config.mode == "hub"`) there is no index (`conn_factory` defaults to one that
    raises RuntimeError), no watcher and no review, and nothing runs `claude`; `start_watcher`
    is ignored. The machines' snapshots (`vigil.hub.HubStore`, in the data dir's `hub/`) are
    read on startup, and when each was last seen is written on shutdown. The events they send go
    into the fleet store (`vigil.fleet.store`), which the first batch creates; old ones are deleted
    from it (`vigil.fleet.retention`). The map data they send is kept apart, for a day
    (`vigil.maps.store`).

    With `config.hub`, this machine's sessions are pushed to that hub while the service runs
    (`vigil.push.run_push_loop`, started after the watcher, whose scans it follows; stopped on
    shutdown); `hub_transport` replaces the network for those requests (tests). The map of the
    repositories in `config.hub.maps` is sent there too (`vigil.touches.share`).

    With `config.fleet.enabled`, a vigil that is not a hub keeps a fleet store of its own, made by
    the first pass, and collects this machine's events into it while it runs; with `config.hub`
    too, they are sent to that hub (`vigil.fleet.service`). A hub does neither, whatever the
    setting says. Which files the sessions used is kept apart from the events, for a day
    (`vigil.touches`); without `config.fleet.keeps_touches`, that store is deleted.

    Another harness than Claude Code (`vigil.harness.adapters.others`) is only observed: its
    sessions are indexed, and its events collected with `config.fleet.enabled`, from the time this
    machine has it. Until then one `stat` a minute looks for it.

    Every control action is recorded in the audit log (`vigil.fleet.audit`), which is in the fleet
    store too: with fleet off, the first such action creates it. A hub has no such action.
    """
    remote = auth.load_auth(config.server, data_dir(), access_transport=access_transport)
    loopback = auth.load_loopback_login(config.server, data_dir(), remote)
    is_hub = config.mode == "hub"
    factory = conn_factory or (_no_index if is_hub else functools.partial(connect, index_path()))
    harness = claude_code(config.claude_home)
    hub = PeerHub(config.peers, cache_dir=data_dir() / CACHE_DIR, transport=peer_transport)
    web = WebState(
        config=config,
        conn_factory=factory,
        live=LiveStatus(claude_home=config.claude_home),
        peers=hub,
        commit=running_commit(),
    )
    if is_hub:
        web.hub = HubStore(data_dir() / HUB_DIR, config.machines, config.hub_mode.stale_after)
        web.hub_maps = hub_maps.HubMaps(maps_path(), [one.name for one in config.machines])
    if is_hub or config.fleet.enabled:
        web.fleet = functools.partial(open_store, fleet_path())
    observed = [] if is_hub else others(config)
    web.no_waiting = tuple(one.id for one in observed if one.capabilities.waiting != "yes")
    if not is_hub:
        web.audit = AuditLog(
            functools.partial(open_store, fleet_path()),
            local_machine(config),
            emit=config.fleet.enabled,
        )
    tells = {one.id: one.capabilities.touches for one in (harness, *observed)}
    if not is_hub and config.fleet.keeps_touches:
        web.maps = Maps(touches_path(), tells)
    hub_config = config.hub if not is_hub else None
    map_sender: share.MapSender | None = None
    if hub_config is not None:
        web.pusher = HubPusher(hub_config, local_machine(config), transport=hub_transport)
        # Also with nothing to share: the hub may have something from before.
        map_sender = share.MapSender(
            hub_config.maps,
            touches_path() if config.fleet.keeps_touches else None,
            tells,
            web.pusher,
        )
        web.map_sender = map_sender if hub_config.maps else None
    changed: asyncio.Event | None = None
    """Set after each scan while the push loop runs: the snapshot is built again."""
    fleet_scanned: asyncio.Event | None = None
    """Set after each scan of every transcript while the collector runs: it sweeps."""
    fleet_changes: deque[Path] | None = None
    """The files the watcher saw change, while the collector runs: it reads those."""

    def scanned(stats: ScanStats) -> None:
        web.last_scan_at = datetime.now(UTC)
        if changed is not None:
            changed.set()
        if fleet_scanned is not None and stats.everything:
            fleet_scanned.set()

    def files_changed(paths: list[Path]) -> None:
        if fleet_changes is not None:
            fleet_changes.extend(paths)

    async def observe(other: fleet_service.Observed) -> None:
        """Index the sessions of another harness, once this machine has it. It is polled whatever
        its folder is on: its files are few, and what it keeps open says which to look at."""

        def other_scanned(stats: ScanStats) -> None:
            if changed is not None:
                changed.set()
            if stats.everything:
                other.scanned.set()

        await until_here(other.harness)
        await watcher.run(
            factory,
            other.harness,
            on_scan=other_scanned,
            on_change=other.changes.extend,
            mode=WatchMode(True, f"{other.harness.id} is polled"),
        )

    def snapshot_now() -> dict[str, Any]:
        conn = factory()
        try:
            return build_snapshot(conn, config, web.live, datetime.now(UTC))
        finally:
            conn.close()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal changed, fleet_scanned, fleet_changes
        if web.hub is not None:
            store = web.hub
            await asyncio.to_thread(store.load)
            assert web.fleet is not None and web.hub_maps is not None  # set above
            expiring = asyncio.create_task(hub_maps.run(web.hub_maps), name="vigil-maps")
            retaining = fleet_service.start_hub(web.fleet, fleet_path())
            try:
                yield
            finally:
                await fleet_service.end(retaining, expiring)
                await asyncio.to_thread(store.flush, force=True)
            return
        # A review still marked running was cut off when the service last stopped.
        conn = factory()
        try:
            fail_running(conn)
        finally:
            conn.close()
        task: asyncio.Task[None] | None = None
        observing: list[asyncio.Task[None]] = []
        sources = [
            fleet_service.Observed(one, asyncio.Event(), deque(maxlen=FLEET_CHANGES_KEPT))
            for one in observed
        ]
        if start_watcher:
            task = asyncio.create_task(
                watcher.run(
                    factory,
                    harness,
                    on_scan=scanned,
                    on_change=files_changed,
                    on_ready=web.watcher_ready.set,
                ),
                name="vigil-watcher",
            )
            observing = [
                asyncio.create_task(observe(one), name=f"vigil-{one.harness.id}-watcher")
                for one in sources
            ]
        pushing: asyncio.Task[None] | None = None
        if web.pusher is not None and hub_config is not None:
            changed = asyncio.Event()
            pushing = asyncio.create_task(
                run_push_loop(
                    web.pusher, snapshot_now, web.live, hub_config.live_interval, changed
                ),
                name="vigil-push",
            )
        if web.fleet is not None:
            fleet_scanned = asyncio.Event()
            # More than a collector that has stopped leaves behind; a sweep reads what is dropped.
            fleet_changes = deque(maxlen=FLEET_CHANGES_KEPT)
            keeper = functools.partial(touches.Keeper, touches_path())
            web.fleet_tasks = fleet_service.start(
                web.fleet,
                harness,
                local_machine(config),
                web.feed,
                fleet_scanned,
                web.pusher,
                fleet_changes,
                keeper if config.fleet.keeps_touches else None,
                sources,
            )
        sharing: asyncio.Task[None] | None = None
        if map_sender is not None:
            sharing = asyncio.create_task(share.run(map_sender, web.feed), name="vigil-maps")
        # In the background: nothing waits for a store that somebody else holds.
        keep_or_discard = touches.run if config.fleet.keeps_touches else touches.discard
        expiring = asyncio.create_task(keep_or_discard(touches_path()), name="vigil-touches")
        # Here, because a hub loads this module and nothing that could start a worker.
        from vigil.delegate import upkeep

        tidying = asyncio.create_task(upkeep.run(config), name="vigil-delegations")
        try:
            yield
        finally:
            await fleet_service.end(expiring, sharing, tidying)
            if web.fleet_tasks is not None:
                await fleet_service.stop(web.feed, web.fleet_tasks)
                web.fleet_tasks = None
                fleet_scanned = None
                fleet_changes = None
            if pushing is not None:
                pushing.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pushing
                changed = None
            await fleet_service.end(*observing)
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            # End a review's `claude` rather than leave it running without the service.
            stopped = await asyncio.to_thread(web.review_slot.stop)
            if stopped is not None:
                conn = factory()
                try:
                    fail_if_running(conn, stopped, STOPPED)
                finally:
                    conn.close()

    app = FastAPI(title="vigil", version=vigil.__version__, lifespan=lifespan)
    app.state.vigil = web
    app.state.vigil_auth = remote
    app.state.vigil_loopback = loopback
    for router in ROUTERS:
        app.include_router(router)
    app.add_exception_handler(AuditError, refuse_unrecorded)
    app.add_middleware(LoopbackGuard, auth=remote, loopback=loopback)
    return app
