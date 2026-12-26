"""A hub's ingest endpoints (`router`): machines push their sessions and events here.

- `PUT /ingest/{name}/sessions`: the machine's whole snapshot (`vigil.wire.parse_snapshot`),
  which replaces the one stored for it.
- `POST /ingest/{name}/heartbeat`: `{"generated_at", "digest"}`; the machine is seen when the
  stored snapshot has that digest, else it is asked for the snapshot (409).
- `POST /ingest/{name}/events`: a batch of the machine's fleet events (`vigil.fleet.events`), which
  the hub keeps in its fleet store. The answer names the hub's cursor, which decides what the
  machine sends next.
- `POST /ingest/{name}/map`: the map data of the repositories that the machine shares
  (`vigil.maps.wire`), which the hub keeps for a day (`vigil.maps.store`).

The guard lets only a `push` credential bound to `{name}` this far (`vigil.web.security`), with
no `Origin` needed: these are not browser requests. `{name}` must also be one of the hub's
`[[machines]]` (403 otherwise). The body is read up to the endpoint's limit and no further
(413), whatever `Content-Length` says. On a vigil that is not a hub all of them answer 404.
"""

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from vigil.fleet.events import EVENTS_FORMAT, Event, EventError, parse_event
from vigil.fleet.store import event_bytes, last_seq
from vigil.fleet.store import ingest as store_batch
from vigil.hub import MAX_SNAPSHOT_BYTES, HubStore
from vigil.index.db import to_db
from vigil.maps import store as map_store
from vigil.maps import wire as map_wire
from vigil.web import hub_only, state
from vigil.wire import SnapshotError, parse_snapshot

router = APIRouter(tags=["ingest"], dependencies=[Depends(hub_only)])

HEARTBEAT_MAX_BYTES = 4096
"""Most a heartbeat's body may hold."""

EVENTS_MAX_BYTES = 524_288
"""Most a batch's body may hold."""
MAX_BATCH_EVENTS = 500
"""Most events in one batch."""

_MAX_SEQ = 2**63 - 1
"""The largest number SQLite gives an event."""
_EPOCH = re.compile(r"[0-9a-f]{16}")
_DIGEST = re.compile(r"[0-9a-f]{64}")

_log = logging.getLogger(__name__)


async def read_capped(request: Request, limit: int) -> bytes | None:
    """The request's body, or None when it is longer than `limit` bytes. A `Content-Length` over
    `limit` is refused before anything is read; otherwise the body is read as it arrives and
    reading stops as soon as it goes over `limit`, so a body without a length (chunked) cannot
    make the service hold more than `limit` plus one chunk."""
    length = request.headers.get("content-length")
    if length is not None and length.strip().isdigit() and int(length) > limit:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


def _answer(status: int, **body: object) -> JSONResponse:
    return JSONResponse(body, status_code=status)


def _refused(status: int, reason: str) -> JSONResponse:
    return _answer(status, ok=False, reason=reason)


def _store(request: Request, name: str) -> HubStore | JSONResponse:
    """The hub's store when `name` is one of its machines, else the 403 to answer with."""
    store = state(request).hub
    if store is None or not store.knows(name):
        return _refused(403, f"no machine called {name!r} on this hub")
    return store


_REFUSALS: dict[int | str, dict[str, Any]] = {
    403: {"description": "`name` is not one of the hub's `[[machines]]`"},
    413: {"description": "the body is larger than the limit"},
    422: {"description": "the body is malformed; `reason` names the first problem"},
}


@router.put("/ingest/{name}/sessions", responses={**_REFUSALS, 500: {}})
async def put_sessions(request: Request, name: str) -> JSONResponse:
    """Replace machine `name`'s stored snapshot with the one in the body. Answers
    `{"ok": true, "received_at": "<ISO>"}`, or `{"ok": false, "reason": "..."}` with 403, 413,
    422 or 500 (the snapshot could not be written; the previous one is kept)."""
    store = _store(request, name)
    if isinstance(store, JSONResponse):
        return store
    body = await read_capped(request, MAX_SNAPSHOT_BYTES)
    if body is None:
        return _refused(413, f"snapshot larger than {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MiB")
    try:
        # Off the event loop: parsing and checking up to 8 MiB takes a moment.
        snapshot = await asyncio.to_thread(parse_snapshot, body, name)
    except SnapshotError as error:
        return _refused(422, str(error))
    try:
        received_at = await asyncio.to_thread(store.replace, snapshot)
    except OSError as error:
        _log.error("hub: could not store the snapshot of %s: %s", name, error)
        return _refused(500, "could not store the snapshot")
    return _answer(200, ok=True, received_at=to_db(received_at))


def _json_object(body: bytes) -> dict[str, Any]:
    """The JSON object in `body`. Raises SnapshotError when it is not one."""
    try:
        data = json.loads(body)
    except RecursionError, ValueError:
        raise SnapshotError("not JSON") from None
    if not isinstance(data, dict):
        raise SnapshotError("the body must be a JSON object")
    return cast(dict[str, Any], data)


def _heartbeat_digest(body: bytes) -> str:
    """The digest of a heartbeat body. Raises SnapshotError naming the problem."""
    heartbeat = _json_object(body)
    generated_at = heartbeat.get("generated_at")
    try:
        datetime.fromisoformat(generated_at if isinstance(generated_at, str) else "")
    except ValueError:
        raise SnapshotError("generated_at: must be an ISO 8601 time") from None
    digest = heartbeat.get("digest")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise SnapshotError("digest: must be 64 lowercase hex digits (SHA-256)")
    return digest


@router.post(
    "/ingest/{name}/heartbeat",
    responses={**_REFUSALS, 409: {"description": "the hub wants the whole snapshot"}},
)
async def heartbeat(request: Request, name: str) -> JSONResponse:
    """Machine `name` is up and its snapshot has not changed: `{"ok": true}` when the stored
    snapshot has `digest`, else 409 `{"ok": false, "need_snapshot": true}` (the machine then
    pushes it). 403, 413 and 422 as for the snapshot."""
    store = _store(request, name)
    if isinstance(store, JSONResponse):
        return store
    body = await read_capped(request, HEARTBEAT_MAX_BYTES)
    if body is None:
        return _refused(413, f"heartbeat larger than {HEARTBEAT_MAX_BYTES} bytes")
    try:
        digest = _heartbeat_digest(body)
    except SnapshotError as error:
        return _refused(422, str(error))
    # In a worker thread: a heartbeat may write when the machine was last seen.
    if await asyncio.to_thread(store.heartbeat, name, digest):
        return _answer(200, ok=True)
    return _answer(409, ok=False, need_snapshot=True)


class _Full(Exception):
    """The machine has as many events stored here as it may."""


@dataclass(frozen=True, slots=True)
class _Batch:
    """A batch whose envelope is well formed."""

    epoch: str
    first_seq: int
    events: list[Event]
    """Those that `parse_event` took."""
    count: int
    """How many events were sent, dropped ones included."""
    after: int | None
    """The number the machine goes on from; None from one too old to say."""
    last: int | None
    """The number of the last event sent; None as above."""
    problem: str | None
    """What was wrong with the first event dropped, naming a field and never what it held."""


def _parse_batch(body: bytes, name: str) -> _Batch:
    """The batch machine `name` sent. Raises SnapshotError naming the problem when its envelope is
    malformed, or when one of its events says it is another machine's. An event that is itself
    malformed is only left out: this hub's rules can be stricter than those of an older machine,
    whose outbox would otherwise never get past it."""
    data = _json_object(body)
    version, epoch = data.get("format"), data.get("epoch")
    first_seq, sent = data.get("first_seq"), data.get("events")
    if type(version) is not int or version != EVENTS_FORMAT:
        raise SnapshotError(f"format: must be {EVENTS_FORMAT}")
    if not isinstance(epoch, str) or not _EPOCH.fullmatch(epoch):
        raise SnapshotError("epoch: must be 16 lowercase hex digits")
    if type(first_seq) is not int or first_seq < 1:
        raise SnapshotError("first_seq: must be an integer of at least 1")
    if not isinstance(sent, list):
        raise SnapshotError("events: must be a list")
    if len(sent) > MAX_BATCH_EVENTS:
        raise SnapshotError(f"events: at most {MAX_BATCH_EVENTS}")
    after, last = data.get("after"), data.get("last_seq")
    if after is not None and (type(after) is not int or not 0 <= after < first_seq):
        raise SnapshotError("after: must be an integer from 0 to below first_seq")
    lowest = first_seq + len(sent) - 1
    if last is not None and (type(last) is not int or not lowest <= last <= _MAX_SEQ):
        raise SnapshotError("last_seq: must be an integer no lower than the events sent reach")
    events: list[Event] = []
    problem: str | None = None
    for item in sent:
        try:
            event = parse_event(item, name)
        except EventError as error:
            problem = problem or str(error)
            continue
        # The wire format has no machine, and `parse_event` puts in the one from the URL.
        if item.get("machine", name) != name:
            raise SnapshotError("machine")
        events.append(event)
    return _Batch(epoch, first_seq, events, len(sent), after, last, problem)


def _take_batch(
    fleet: Callable[[], sqlite3.Connection], name: str, body: bytes, max_bytes: int
) -> tuple[_Batch, int, int]:
    """Parse and store a batch from machine `name`. Returns it with the hub's cursor into that
    machine's events and the store's last `seq`. Raises `_Full` when the events stored for the
    machine already take `max_bytes`, unless the batch only asks for the cursor. Opens a
    connection and closes it, so it runs in one thread."""
    batch = _parse_batch(body, name)
    with contextlib.closing(fleet()) as conn:
        if batch.count and event_bytes(conn, name) >= max_bytes:
            raise _Full
        acked = store_batch(
            conn,
            name,
            batch.epoch,
            batch.first_seq,
            batch.events,
            received_at=datetime.now(UTC),
            count=batch.count,
            after=batch.after,
            last=batch.last,
        )
        return batch, acked, last_seq(conn)


@router.post(
    "/ingest/{name}/events",
    responses={
        **_REFUSALS,
        500: {},
        507: {"description": "the machine's events take all the space it may use here"},
    },
)
async def post_events(request: Request, name: str) -> JSONResponse:
    """Store a batch of machine `name`'s events: `{"format": 1, "epoch": "<16 hex digits>",
    "first_seq": <int>, "events": [...]}`, at most 500, none to only ask for the cursor. A machine
    whose numbers have holes, because it deletes old events, adds `"after"`, the number it goes on
    from, and `"last_seq"`, that of the last event in the batch. Answers
    `{"ok": true, "acked": <int>, "dropped": <int>}`: the last event the hub holds without a gap
    before it, and how many of these it left out as malformed (`acked` counts those too).
    Otherwise `{"ok": false, "reason": "..."}` with 403, 413, 422 (nothing was stored), 500, or
    507 (the machine has `hub_mode.max_events_mb` of events stored, and none of these was)."""
    store = _store(request, name)
    if isinstance(store, JSONResponse):
        return store
    body = await read_capped(request, EVENTS_MAX_BYTES)
    if body is None:
        return _refused(413, f"batch larger than {EVENTS_MAX_BYTES} bytes")
    web = state(request)
    assert web.fleet is not None  # a hub always has one (`create_app`)
    limit = web.config.hub_mode.max_events_mb
    try:
        batch, acked, last = await asyncio.to_thread(
            _take_batch, web.fleet, name, body, limit * 1_000_000
        )
    except _Full:
        _log.warning("hub: refused events from %s: it has %d MB of them stored", name, limit)
        return _refused(507, f"the events stored for {name!r} are at the limit of {limit} MB")
    except SnapshotError as error:
        return _refused(422, str(error))
    except (OSError, sqlite3.Error) as error:
        _log.error("hub: could not store the events of %s: %s", name, type(error).__name__)
        return _refused(500, "could not store the events")
    web.feed.publish(last)
    dropped = batch.count - len(batch.events)
    if dropped:
        _log.warning(
            "hub: dropped %d of %d events from %s: %s", dropped, batch.count, name, batch.problem
        )
    return _answer(200, ok=True, acked=acked, dropped=dropped)


@router.post(
    "/ingest/{name}/map",
    responses={
        **_REFUSALS,
        409: {"description": "the hub wants a message that begins again, with no `base`"},
        500: {},
        507: {"description": "the lists of files take more space than a machine may use here"},
    },
)
async def post_map(request: Request, name: str) -> JSONResponse:
    """Store the map data of the repositories that machine `name` shares (`vigil.maps.wire`): those
    the message does not name are deleted, and the rest adds to what `base` stands for, or begins
    again when it is null. Answers `{"ok": true, "base": "<16 hex digits>"}`, the `base` of the next
    message, or 409 `{"ok": false, "need_all": true}` when it does not fit what is here. Otherwise
    `{"ok": false, "reason": "..."}` with 403, 413, 422, 500, or 507, and nothing has changed."""
    store = _store(request, name)
    if isinstance(store, JSONResponse):
        return store
    body = await read_capped(request, map_wire.MAX_BYTES)
    if body is None:
        return _refused(413, f"map larger than {map_wire.MAX_BYTES // (1024 * 1024)} MiB")
    maps = state(request).hub_maps
    assert maps is not None  # a hub always has them (`create_app`)
    try:
        message = await asyncio.to_thread(map_wire.parse, body)
        taken = await asyncio.to_thread(maps.take, name, message)
    except map_wire.MapError as error:
        return _refused(422, str(error))
    except map_store.NeedsAll:
        return _answer(409, ok=False, need_all=True)
    except map_store.Full:
        return _refused(507, f"the lists of files of {name!r} are too large together")
    except (OSError, sqlite3.Error) as error:
        _log.error("hub: could not store the map of %s: %s", name, type(error).__name__)
        return _refused(500, "could not store the map")
    state(request).map_feed.publish(taken.revision)
    return _answer(200, ok=True, base=taken.base)
