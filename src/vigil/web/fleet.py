"""The live view: which agent runs are running, waiting, or idle, on which machine.

- `GET /api/v1/lanes`: the runs of the last `minutes`, or of an earlier window, laid out to be
  drawn (`vigil.fleet.lanes`).
- `GET /api/v1/needs-you`: the runs that need the owner now, and why (`vigil.fleet.needs`).
- `GET /api/v1/stream`: server-sent events, one each time the fleet store has something new.
- `GET /api/v1/fleet/cursor`: the same cursor, for a page the stream does not reach.
- `GET /live`: the page that draws both (`static/fleet/live.js`).

They read the fleet store (`vigil.fleet.store`): every machine's on a hub, and this machine's own
elsewhere. The API answers 404 where vigil keeps none, and the page then says so."""

import asyncio
import contextlib
import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import AwareDatetime

from vigil.fleet.feed import FleetFeed
from vigil.fleet.lanes import layout, to_json
from vigil.fleet.needs import Contact, needs_you
from vigil.fleet.needs import to_json as needs_to_json
from vigil.fleet.needs_facts import read as read_facts
from vigil.fleet.rollups import folded_rollups
from vigil.fleet.store import gaps, last_seq, runs_between, sleeps, state_changes
from vigil.harness.adapters import VERIFIED_VERSIONS
from vigil.index.db import to_db
from vigil.web import state
from vigil.web.pages import render

KEEPALIVE = 15.0
"""Seconds of silence before the stream sends a comment, so that no proxy closes it."""
LIVE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
"""The earliest window end that is taken."""
_CURSOR = re.compile(r"[0-9]{1,18}")

router = APIRouter(tags=["fleet"])


def _store(request: Request) -> Callable[[], sqlite3.Connection]:
    """What opens the fleet store; 404 when this vigil keeps none."""
    fleet = state(request).fleet
    if fleet is None:
        raise HTTPException(status_code=404, detail="fleet is not enabled")
    return fleet


# These are not `async`: FastAPI runs them in a worker thread, where the connection is opened,
# used, and closed.


@router.get("/api/v1/lanes")
def lanes(
    request: Request,
    minutes: Annotated[int, Query(ge=1, le=1440)] = 180,
    end: Annotated[AwareDatetime | None, Query(ge=_EARLIEST)] = None,
) -> dict[str, Any]:
    """The runs of the last `minutes`, or of the `minutes` up to `end`, a time with a zone, as
    lanes, segments, and links, with the `cursor` they were read at. A run with no end is among
    them while it has events in that time, and for as long as it was last reported running or
    waiting on a person; one that has been idle or unknown for longer is not. `now` is this
    service's clock, and the end of the window when `end` is not given or is later.

    A run whose events in the window have expired (`vigil.fleet.retention`) is summarized: its lane
    has a `summary`, with its `start`, its `end`, its seconds per state in `states`, and `guessed`,
    which says that the run never got an end and `end` is its newest event, and segments only for
    what is still known in detail. Of a run's finished children only the newest get a lane: `folds`
    says when the others ran, and how many they are. `sleeps` says when each machine was suspended.

    On a hub, `contact` says of each machine when it was last heard from, and whether it has been
    silent for too long to say that its runs still are as drawn. Elsewhere it is empty: the machine
    is this one. `unverified` names, for each machine, the harnesses that wrote events in the window
    with a version their adapter was not verified with. `no_waiting` names the harnesses on this
    machine that cannot say that a session waits for a person; a hub does not know, and names
    none."""
    now = datetime.now(UTC)
    end = now if end is None else min(end.astimezone(UTC), now)
    start = end - timedelta(minutes=minutes)
    with contextlib.closing(_store(request)()) as conn:
        # Read first: what arrives after it is told by the stream.
        cursor = last_seq(conn)
        runs = runs_between(conn, start, end)
        result = layout(
            runs,
            state_changes(conn, runs, start, end),
            gaps(conn, runs, start, end),
            folded_rollups(conn, [(run.machine, run.run) for run in runs]),
            [
                slept
                for machine in sorted({run.machine for run in runs})
                for slept in sleeps(conn, machine, start)
            ],
            start=start,
            end=end,
        )
        unverified = _unverified(conn, result.machines, start, end)
    extra = {
        "now": now.isoformat(),
        "contact": {
            name: {"at": contact.at.isoformat() if contact.at else None, "silent": contact.silent}
            for name, contact in _contacts(request, result.machines).items()
        },
        "unverified": unverified,
        "no_waiting": list(state(request).no_waiting),
    }
    return to_json(result, cursor=cursor) | extra


def _unverified(
    conn: sqlite3.Connection, machines: Sequence[str], start: datetime, end: datetime
) -> dict[str, list[str]]:
    """The harnesses of each of `machines` with an unverified version from `start` to `end`. A
    harness with no declared range is not marked."""
    rows = conn.execute(
        "SELECT DISTINCT machine, harness, harness_version FROM events "
        "WHERE observed_at BETWEEN ? AND ? AND harness_version IS NOT NULL "
        # A drift event is about files read, which may be old ones.
        "AND name != 'adapter.drift'",
        (to_db(start), to_db(end)),
    )
    found: dict[str, set[str]] = {}
    for machine, harness, version in rows:
        verified = VERIFIED_VERSIONS.get(harness)
        if machine in machines and verified is not None and not verified.holds(version):
            found.setdefault(machine, set()).add(harness)
    return {machine: sorted(harnesses) for machine, harnesses in found.items()}


@router.get("/api/v1/needs-you")
def needs_you_now(request: Request) -> dict[str, Any]:
    """The runs that need you now, in `items`: what is current first, then what a harness reported,
    then what has waited longest. Each says why in `reason`, and in `certainty` whether a harness
    `reported` it or vigil `inferred` it:

    - `permission`: a permission prompt is open, or a worker asks for something (`request` is then
      the id of what it asks);
    - `question`: a question with answers to pick from is open;
    - `waiting`: its harness says that it waits for a person, and not what for;
    - `asked`: its turn ended, nothing runs in the background, and its last message looks like a
      question;
    - `failed`, `timed_out`: how it ended, until it goes on, or what started it does;
    - `stalled`: it is reported running, and neither it nor anything it started did anything for 10
      minutes, not counting the time its machine slept.

    `since` is when that began. With `last_known`, it may be out of date, as its machine is silent
    or its harness cannot be asked: `known_at` is when it was last known, if ever. The list is about
    this moment (`now`), whatever window the page shows. `next_at` is when it changes next if no
    event comes before, or null. `no_waiting` is as in the lanes."""
    now = datetime.now(UTC)
    with contextlib.closing(_store(request)()) as conn:
        cursor = last_seq(conn)
        facts = read_facts(conn)
    machines = sorted({machine for machine, _ in facts.runs})
    needs = needs_you(facts, now=now, contacts=_contacts(request, machines))
    return {
        "items": needs_to_json(needs),
        "now": now.isoformat(),
        "next_at": None if needs.next_at is None else needs.next_at.isoformat(),
        "no_waiting": list(state(request).no_waiting),
        "cursor": cursor,
    }


def _contacts(request: Request, machines: Sequence[str]) -> dict[str, Contact]:
    """When a hub last heard from each of `machines`; empty elsewhere."""
    hub = state(request).hub
    if hub is None:
        return {}
    known = {machine.name: machine for machine in hub.machines()}
    contacts = {}
    for name in machines:
        # One that is no longer in the config is not heard from.
        machine = known.get(name)
        contacts[name] = Contact(
            at=machine.last_seen_at if machine else None,
            silent=machine is None or machine.stale,
        )
    return contacts


@router.get("/api/v1/fleet/cursor")
def cursor(request: Request) -> dict[str, int]:
    """The number of the newest event stored: when it changes, so have the lanes."""
    with contextlib.closing(_store(request)()) as conn:
        return {"cursor": last_seq(conn)}


async def stream_events(
    feed: FleetFeed, after: int, *, keepalive: float = KEEPALIVE
) -> AsyncIterator[bytes]:
    """A message each time `feed` passes `after` and then the last cursor sent, and a comment when
    `keepalive` seconds pass without one. Nothing is queued: a slow reader gets the newest. It
    ends when `feed` is closed. The first bytes come at once: Firefox does not say that a stream
    is open until it has some."""
    if feed.cursor <= after:
        yield b": open\n\n"
    while not feed.closed:
        cursor = await feed.wait(after, keepalive)
        if feed.closed:
            return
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

    return await follow(request, state(request).feed, stored, after)


async def follow(
    request: Request, feed: FleetFeed, stored: Callable[[], int], after: str | None
) -> StreamingResponse:
    """The answer that tells of every change `feed` does, as `stream` says. `stored` reads the
    cursor from the store that the feed is about."""
    # The feed starts at 0 with the service, whatever the store already holds.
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
    page = render(request, "live.html", {})
    page.headers["Content-Security-Policy"] = LIVE_CSP
    return page
