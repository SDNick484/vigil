"""The live view: which agent runs are running, waiting, or idle, on which machine.

- `GET /api/v1/lanes`: the runs of the last `minutes`, laid out to be drawn (`vigil.fleet.lanes`).
- `GET /api/v1/stream`: server-sent events, one each time the fleet store has something new.
- `GET /api/v1/fleet/cursor`: the same cursor, for a page the stream does not reach.
- `GET /live`: the page that draws them (`static/fleet/live.js`).

They read the fleet store (`vigil.fleet.store`): every machine's on a hub, and this machine's own
elsewhere. The API answers 404 where vigil keeps none, and the page then says so."""

import asyncio
import contextlib
import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from vigil.fleet.feed import FleetFeed
from vigil.fleet.lanes import layout, to_json
from vigil.fleet.store import last_seq, runs_between, state_changes
from vigil.web import state
from vigil.web.pages import _render

KEEPALIVE = 15.0
"""Seconds of silence before the stream sends a comment, so that no proxy closes it."""
LIVE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_CURSOR = re.compile(r"[0-9]{1,18}")

router = APIRouter(tags=["fleet"])


def _store(request: Request) -> Callable[[], sqlite3.Connection]:
    """What opens the fleet store; 404 when this vigil keeps none."""
    fleet = state(request).fleet
    if fleet is None:
        raise HTTPException(status_code=404, detail="fleet is not enabled")
    return fleet


# These two are not `async`: FastAPI runs them in a worker thread, where the connection is opened,
# used, and closed.


@router.get("/api/v1/lanes")
def lanes(request: Request, minutes: Annotated[int, Query(ge=1, le=1440)] = 180) -> dict[str, Any]:
    """The runs of the last `minutes` as lanes, segments, and links, with the `cursor` they were
    read at. `now` is this service's clock, and the end of the window."""
    now = datetime.now(UTC)
    start = now - timedelta(minutes=minutes)
    with contextlib.closing(_store(request)()) as conn:
        # Read first: what arrives after it is told by the stream.
        cursor = last_seq(conn)
        result = layout(
            runs_between(conn, start, now), state_changes(conn, start, now), start=start, end=now
        )
    return to_json(result, cursor=cursor) | {"now": now.isoformat()}


@router.get("/api/v1/fleet/cursor")
def cursor(request: Request) -> dict[str, int]:
    """The number of the newest event stored: when it changes, so have the lanes."""
    with contextlib.closing(_store(request)()) as conn:
        return {"cursor": last_seq(conn)}


async def stream_events(
    feed: FleetFeed, after: int, *, keepalive: float = KEEPALIVE
) -> AsyncIterator[bytes]:
    """A message each time `feed` passes `after` and then the last cursor sent, and a comment when
    `keepalive` seconds pass without one. Nothing is queued: a slow reader gets the newest."""
    while True:
        cursor = await feed.wait(after, keepalive)
        if cursor is None:
            yield b": keepalive\n\n"
        else:
            after = cursor
            yield b'id: %d\ndata: {"cursor": %d}\n\n' % (cursor, cursor)


@router.get("/api/v1/stream", response_class=StreamingResponse)
async def stream(request: Request, after: str | None = None) -> StreamingResponse:
    """Tells of every change after the cursor in `Last-Event-ID` (which a browser sends when it
    reconnects), else in `after`, else from now on. Either is ignored when it is not a number."""
    fleet = _store(request)

    def stored() -> int:
        with contextlib.closing(fleet()) as conn:
            return last_seq(conn)

    # The feed starts at 0 with the service, whatever the store already holds.
    feed = state(request).feed
    feed.publish(await asyncio.to_thread(stored))
    given = (request.headers.get("last-event-id"), after)
    seen = next((int(value) for value in given if value and _CURSOR.fullmatch(value)), feed.cursor)
    if seen > feed.cursor:
        seen = -1  # A cursor into a store that has since been replaced.
    return StreamingResponse(
        stream_events(feed, seen),
        headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/live", response_class=HTMLResponse)
def live_page(request: Request) -> Any:
    """The page. It holds no data: its script asks the API, and says so when the live view is
    off."""
    page = _render(request, "live.html", {})
    page.headers["Content-Security-Policy"] = LIVE_CSP
    return page
