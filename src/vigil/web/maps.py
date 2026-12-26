"""The map: which files of a repository agents read, search, and edit.

- `GET /api/v1/map`: one repository as tiles, and what was done in it (`vigil.maps.draw`).
- `GET /map`: the page that draws it (`static/fleet/map.js`).
- `GET /api/v1/map/stream` and `GET /api/v1/map/cursor`, on a hub: when a machine sent map data.

A machine draws its own (`vigil.touches.view`), and the API answers 404 when touches are not kept,
and the page then says so. It draws again when the change stream (`vigil.web.fleet`) has something
new: a tool call's events and its touches are stored together. A hub draws the repositories that
machines share with it (`vigil.maps.store`, ADR 0019)."""

import contextlib
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from vigil.fleet.store import RunRow, last_seq, runs_named
from vigil.maps.store import HubMaps
from vigil.peers import local_machine
from vigil.web import WebState, hub_only, state
from vigil.web.fleet import LIVE_CSP, follow
from vigil.web.pages import render

MAX_COLS = 400
MAX_ROWS = 200

router = APIRouter(tags=["fleet"])


# Not `async`: FastAPI runs it in a worker thread, as it waits for git and the disk.
@router.get("/api/v1/map")
def read_map(
    request: Request,
    cols: Annotated[int, Query(ge=1, le=MAX_COLS)],
    rows: Annotated[int, Query(ge=1, le=MAX_ROWS)],
    minutes: Annotated[int, Query(ge=1, le=1440)] = 180,
    repo: Annotated[str | None, Query(pattern="^[0-9a-f]{12}$")] = None,
    have: Annotated[str | None, Query(max_length=64)] = None,
) -> dict[str, Any]:
    """The repository `repo`, one of `repositories`, as `tiles` and folder `headers` on a grid of
    `cols` by `rows` cells that are twice as tall as wide. Without `repo` it is the one an agent
    used last. `files` are those used in the last `minutes`, the last one first, and `runs` the
    agents that did. When `have` is the `layout` that the caller holds, `tiles` and
    `headers` are null. On a hub, each of `repositories` has its `machine`, and `sent` says when
    that of `repo` last sent something, and whether it is silent."""
    web = state(request)
    if web.hub_maps is not None:
        return _read_shared(web, web.hub_maps, cols, rows, minutes, repo, have)
    if web.maps is None or web.fleet is None:
        raise HTTPException(status_code=404, detail="touches are not kept")
    machine = local_machine(web.config)
    with contextlib.closing(web.fleet()) as conn:
        cursor = last_seq(conn)  # read first: what arrives after it is told by the stream

        def known(runs: list[str]) -> Mapping[str, RunRow]:
            return runs_named(conn, machine, runs)

        found = web.maps.read(
            cols=cols, rows=rows, minutes=minutes, runs=known, repo=repo, have=have
        )
    return found | {"cursor": cursor}


def _read_shared(
    web: WebState,
    maps: HubMaps,
    cols: int,
    rows: int,
    minutes: int,
    repo: str | None,
    have: str | None,
) -> dict[str, Any]:
    assert web.fleet is not None and web.hub is not None  # a hub has both (`create_app`)
    fleet = web.fleet

    def known(machine: str, runs: list[str]) -> Mapping[str, RunRow]:
        with contextlib.closing(fleet()) as conn:
            return runs_named(conn, machine, runs)

    silent = {machine.name for machine in web.hub.machines() if machine.stale}
    return maps.read(
        cols=cols, rows=rows, minutes=minutes, silent=silent, runs=known, repo=repo, have=have
    )


def _shared(request: Request) -> HubMaps:
    maps = state(request).hub_maps
    assert maps is not None  # `hub_only`
    return maps


@router.get("/api/v1/map/cursor", dependencies=[Depends(hub_only)])
def map_cursor(request: Request) -> dict[str, int]:
    """The number of the last map data that a machine sent: when it changes, so has the map."""
    return {"cursor": _shared(request).revision()}


@router.get(
    "/api/v1/map/stream", response_class=StreamingResponse, dependencies=[Depends(hub_only)]
)
async def map_stream(request: Request, after: str | None = None) -> StreamingResponse:
    """`GET /api/v1/stream`, for the map data that machines send."""
    return await follow(request, state(request).map_feed, _shared(request).revision, after)


@router.get("/map", response_class=HTMLResponse)
def map_page(request: Request) -> Any:
    """The page. It holds no data: its script asks the API."""
    page = render(request, "map.html", {})
    page.headers["Content-Security-Policy"] = LIVE_CSP
    return page
