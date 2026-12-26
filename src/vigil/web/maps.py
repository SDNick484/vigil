"""The map: which files of a repository the agents on this machine read, search, and edit.

- `GET /api/v1/map`: one repository as tiles, and what was done in it (`vigil.touches.view`).
- `GET /map`: the page that draws it (`static/fleet/map.js`).

Neither exists on a hub, which has no such data (ADR 0018). Elsewhere the API answers 404 when
touches are not kept, and the page then says so. It draws again when the change stream
(`vigil.web.fleet`) has something new: a tool call's events and its touches are stored together."""

import contextlib
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from vigil.fleet.store import RunRow, last_seq, runs_named
from vigil.peers import local_machine
from vigil.web import local_only, state
from vigil.web.fleet import LIVE_CSP
from vigil.web.pages import render

MAX_COLS = 400
MAX_ROWS = 200

router = APIRouter(tags=["fleet"], dependencies=[Depends(local_only)])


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
    `headers` are null."""
    web = state(request)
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


@router.get("/map", response_class=HTMLResponse)
def map_page(request: Request) -> Any:
    """The page. It holds no data: its script asks the API."""
    page = render(request, "map.html", {})
    page.headers["Content-Security-Policy"] = LIVE_CSP
    return page
