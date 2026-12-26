"""The web service: the app factory (`app`), the loopback guard (`security`), the JSON API and the
POST actions (`api`), and the transcript watcher (`watcher`).

What route modules share lives here: `state(request)` gives the service's `WebState`, and
`connection(request)` opens an index connection for the length of a `with` block. Open the
connection inside the handler that uses it: sqlite3 connections belong to the thread that made them.

In hub mode (`mode = "hub"`) there is no index and `claude` is never run: routes that need either
depend on `local_only` (404 on a hub), and the hub's own routes on `hub_only` (404 elsewhere).
"""

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from fastapi import HTTPException, Request

from vigil.config import Config, load_config
from vigil.fleet.audit import AuditLog
from vigil.fleet.feed import FleetFeed
from vigil.fleet.service import FleetTasks
from vigil.harness import LiveRun
from vigil.harness.claude.cli import (
    Capabilities,
    LiveSession,
    capabilities,
    live_sessions_or_none,
)
from vigil.harness.claude.waiting import with_registry
from vigil.hub import HubStore
from vigil.maps.store import HubMaps
from vigil.peers import PeerHub
from vigil.push import HubPusher
from vigil.review.runner import ReviewSlot

if TYPE_CHECKING:
    # A hub's routes must not load these (ADR 0018).
    from vigil.touches.share import MapSender
    from vigil.touches.view import Maps

LIVE_TTL = 5.0
"""How long (seconds) live-session status is reused before `claude agents --json` runs again."""


class LiveStatus:
    """The installed claude's capabilities and its live sessions, cached for `ttl` seconds so a
    burst of requests runs `claude` once. Safe to use from several threads.

    Live sessions of None mean they could not be listed: every status is then unknown, never
    idle. With `claude_home`, each live session also says what its registry file says it waits
    for (`vigil.harness.claude.waiting.with_registry`).

    `checked_at` is the wall time (`wall`) of the last probe, and `peek` gives the cached value
    with that time whatever its age: the push loop (`vigil.push`) uses a probe a page made rather
    than run `claude` again."""

    def __init__(
        self,
        ttl: float = LIVE_TTL,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        claude_home: Path | None = None,
    ) -> None:
        self._ttl = ttl
        self._clock = clock
        self._wall = wall
        self._claude_home = claude_home
        self._runs: Mapping[str, LiveRun] | None = None
        self._lock = threading.Lock()
        self._value: tuple[Capabilities, dict[str, LiveSession] | None] | None = None
        self._at = 0.0
        self._checked_at: datetime | None = None
        """Wall time of the last probe that left a value in `_value`."""

    @property
    def checked_at(self) -> datetime | None:
        """Wall time of the last probe by `get`, or successful one by `probe`; None before the
        first."""
        with self._lock:
            return self._checked_at

    def _list(self, caps: Capabilities) -> dict[str, LiveSession] | None:
        """The live sessions, probed now; None when they could not be listed. The caller holds
        the lock."""
        live = live_sessions_or_none(caps)
        if live is None or self._claude_home is None:
            return live
        live, self._runs = with_registry(self._claude_home, live, self._runs)
        return live

    def get(self, *, fresh: bool = False) -> tuple[Capabilities, dict[str, LiveSession] | None]:
        """`(capabilities, live sessions)`; with `fresh`, probed now rather than from the cache.
        The sessions are None when they could not be listed, which is cached for `ttl` too."""
        with self._lock:
            now = self._clock()
            if fresh or self._value is None or now - self._at >= self._ttl:
                caps = capabilities()
                self._value = (caps, self._list(caps))
                self._at = now
                self._checked_at = self._wall()
            return self._value

    def probe(self) -> dict[str, LiveSession] | None:
        """The live sessions, probed now; None when they could not be listed (the cached value is
        then dropped, not replaced by an empty one)."""
        with self._lock:
            caps = capabilities()
            live = self._list(caps)
            self._value = (caps, live) if live is not None else None
            self._at = self._clock()
            if live is not None:
                self._checked_at = self._wall()
            return live

    def peek(self) -> tuple[Capabilities, dict[str, LiveSession] | None, datetime] | None:
        """The cached `(capabilities, live sessions, checked_at)`, however old; None when nothing
        is cached. Never runs `claude`."""
        with self._lock:
            if self._value is None or self._checked_at is None:
                return None
            caps, live = self._value
            return caps, live, self._checked_at

    def clear(self) -> None:
        """Forget the cached value, so the next `get` probes again."""
        with self._lock:
            self._value = None


@dataclass
class WebState:
    """Everything the service's handlers share; stored as `app.state.vigil`."""

    config: Config
    conn_factory: Callable[[], sqlite3.Connection]
    live: LiveStatus = field(default_factory=LiveStatus)
    last_scan_at: datetime | None = None
    """When the service's watcher last finished a scan; None until it has."""
    watcher_ready: threading.Event = field(default_factory=threading.Event)
    """Set once the watcher is watching: a transcript change after this is picked up."""
    peers: PeerHub = field(default_factory=lambda: PeerHub(()))
    """The configured peers (v2) and their latest sessions."""
    review_slot: ReviewSlot = field(default_factory=ReviewSlot)
    """Taken while a session review runs: one at a time (`vigil.web.review`)."""
    hub: HubStore | None = None
    """The machines' snapshots; set only in hub mode (`mode = "hub"`)."""
    pusher: HubPusher | None = None
    """Sends this machine's sessions to the hub in `[hub]`; None without `[hub]`."""
    commit: str | None = None
    """The commit the service runs, looked up when it started; None when it is not known."""
    fleet: Callable[[], sqlite3.Connection] | None = None
    """Opens the fleet store, `fleet.db` (`vigil.fleet.store`), creating it if needed; None when
    this vigil keeps none."""
    feed: FleetFeed = field(default_factory=FleetFeed)
    """Tells who waits for it that the fleet store has new events."""
    fleet_tasks: FleetTasks | None = None
    """The collector and the sender while they run; None on a hub, and with fleet off."""
    no_waiting: tuple[str, ...] = ()
    """The harnesses on this machine that cannot say that a session waits for a person."""
    audit: AuditLog | None = None
    """Records the control actions, with fleet on or off; None on a hub, which has none."""

    maps: Maps | None = None
    """Makes the maps of `/map`; None on a hub, and when touches are not kept."""

    map_sender: MapSender | None = None
    """Sends the map of the repositories in `hub.maps`; None when there are none."""

    hub_maps: HubMaps | None = None
    """The map data that machines sent; set only in hub mode."""
    map_feed: FleetFeed = field(default_factory=FleetFeed)
    """Tells who waits for it that a machine sent map data. It can come after the events of the same
    calls, so the feed of those does not do."""

    def end_streams(self) -> None:
        """End every open change stream, and those to come: they would hold up the server's stop.
        From any thread."""
        self.feed.close()
        self.map_feed.close()

    def reload_config(self) -> None:
        """Re-read the config file (`vigil.paths.config_path`, where `vigil serve` reads it) after
        vigil changed it (`vigil.config_edit`), and take its `resume` section. The rest stays as
        the service started with it: the watcher, remote access and peers were set up from it
        then. Raises ConfigError when the file does not load."""
        self.config = replace(self.config, resume=load_config().resume)


def state(request: Request) -> WebState:
    """The service state of the app handling `request`."""
    return cast(WebState, request.app.state.vigil)


@contextmanager
def connection(request: Request) -> Iterator[sqlite3.Connection]:
    """An index connection from the app's factory, closed when the block ends."""
    conn = state(request).conn_factory()
    try:
        yield conn
    finally:
        conn.close()


def local_only(request: Request) -> None:
    """A route dependency: 404 on a hub, for routes that run `claude` or need the index."""
    if state(request).config.mode == "hub":
        raise HTTPException(status_code=404, detail="not available on a hub")


def hub_only(request: Request) -> None:
    """A route dependency: 404 unless this vigil is a hub (`mode = "hub"`)."""
    if state(request).config.mode != "hub":
        raise HTTPException(status_code=404, detail="only available on a hub")
