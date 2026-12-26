"""Start a new session from a prompt another tool hands over (`router`), after a person confirms.

`GET /start?project=…&prompt=…[&model=…][&effort=…][&name=…]` is a confirm page: it shows the
folder vigil resolved, the flags and the whole prompt, with one Start button, and starts nothing
(it runs no program: it reads the index, the catalog stored there and the filesystem only).
`POST /start` from that page's form starts it (`vigil.resume.plan_start_new`) and answers as a
resume does. Both are local only (404 on a hub, which runs nothing: a hub hands people to the
owning machine's own `/start`, whose address `GET /api/v1/machines` gives as `machine_url`).

The rules, checked on both requests and again by `plan_start_new`:

- The folder is the cwd of an indexed session: `project` is a project key (that project's newest
  indexed session's folder) or an absolute folder that is exactly an indexed session's cwd; the
  POST names the folder the page showed and must match an indexed cwd exactly. The folder must
  still exist.
- The prompt passes `vigil.resume.check_prompt` (at most 4000 characters, no control characters
  but newline and tab, not starting with `-`). It becomes one argv element after `--`, never
  goes through a shell, and is never stored, logged or quoted in a refusal by vigil (`vigil
  serve` drops the query string of `/start` from its access log, `vigil.commands.serve`).
- `model`, `effort` and `name` become `--model`, `--effort` and `--name` and go through
  `vigil.flags.check`, with the installed claude's catalog.
- The POST passes the guard (`vigil.web.security`: same `Origin` for this machine and for the
  cookie or an Access user, so a cross-site POST is refused), must carry `confirm=yes`, and must
  come from a person's browser: a bearer token or an Access service token is refused (403).
- The start is recorded in the audit log (`vigil.fleet.audit`) with the folder's name, and with
  nothing about the prompt.
"""

import logging
import os
import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from vigil.config import ResumeConfig
from vigil.flags import FlagRefused, check
from vigil.harness.claude.catalog import CatalogEntry, current_catalog, refresh_catalog
from vigil.index.queries import is_indexed_cwd, latest_project_cwd
from vigil.projects import normalize_remote
from vigil.resume import (
    ResumeRefused,
    check_cwd,
    check_prompt,
    has_control_character,
    plan_start_new,
    start_flags,
)
from vigil.web import connection, local_only, state
from vigil.web.api import RefusalOut, ResumeOut, launch_plan, refusal_response, resume_answer
from vigil.web.audit import audited
from vigil.web.auth import Grant
from vigil.web.pages import templates
from vigil.web.security import ACCESS_KEY, GRANT_KEY

router = APIRouter(tags=["start"], dependencies=[Depends(local_only)])

START_PATH = "/start"

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
}
"""The confirm page is never cached (its URL and body hold the prompt), never sends its URL on
as a referrer, and cannot be framed by another site (a click on Start in a hidden frame would
pass the `Origin` check)."""


ACCESS_LOGGER = "uvicorn.access"


class DropStartQuery(logging.Filter):
    """Drops the query string (the prompt) of a request to `/start` from an access log line, and
    of one to `/login`, whose `next` may be that same URL.

    uvicorn logs each request as `'%s - "%s %s HTTP/%s" %d'` with the path and query as the
    third argument; for a path whose first segment is `start` (`/start`, `/start/`, `//start`)
    or `login` the query is replaced by `<dropped>`."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path, mark, _ = args[2].partition("?")
            if mark and path.strip("/").split("/")[0] in ("start", "login"):
                record.args = (*args[:2], f"{path}?<dropped>", *args[3:])
        return True


def drop_start_queries(logger_name: str = ACCESS_LOGGER) -> None:
    """Add `DropStartQuery` to the access logger (once). `vigil serve` calls it before uvicorn
    starts; uvicorn's logging setup keeps a logger's filters."""
    logger = logging.getLogger(logger_name)
    if not any(isinstance(item, DropStartQuery) for item in logger.filters):
        logger.addFilter(DropStartQuery())


def requested_flags(
    model: str | None,
    effort: str | None,
    name: str | None,
    catalog: Sequence[CatalogEntry] | None,
) -> list[str]:
    """`--model`, `--effort` and `--name` for the values given (an empty one counts as not
    given), checked with `vigil.flags.check` against `catalog`. Raises ResumeRefused."""
    tokens: list[str] = []
    for flag, value in (("--model", model), ("--effort", effort), ("--name", name)):
        if value:
            tokens += [flag, value]
    try:
        return check(tokens, catalog)
    except FlagRefused as error:
        raise ResumeRefused(error.reason) from error


def indexed_folder(conn: sqlite3.Connection, folder: str) -> str:
    """`folder`, when it is exactly an indexed session's cwd and still exists. Raises
    ResumeRefused."""
    if not os.path.isabs(folder) or not is_indexed_cwd(conn, folder):
        raise ResumeRefused(f"no indexed session ran in the folder {folder}")
    return check_cwd(folder)


def resolve_project(conn: sqlite3.Connection, project: str) -> str:
    """The folder `project` names: an absolute folder that is exactly an indexed session's cwd,
    else the folder of the newest indexed session of the project with that key (as vigil
    normalizes it; a remote URL is normalized first when the key as given is not found). It must
    still exist. Raises ResumeRefused."""
    if os.path.isabs(project) and is_indexed_cwd(conn, project):
        return check_cwd(project)
    cwd = latest_project_cwd(conn, project) if project else None
    if cwd is None and project:
        normalized = normalize_remote(project)
        if normalized and normalized != project:
            cwd = latest_project_cwd(conn, normalized)
    if cwd is None:
        if os.path.isabs(project):
            raise ResumeRefused(f"no indexed session ran in the folder {project}")
        raise ResumeRefused(f"no indexed project has the key {project!r}")
    return check_cwd(cwd)


def _copyable(prompt: str) -> str | None:
    """`prompt` (CRLF made LF) to show for copying by hand, or None when it holds a control
    character other than newline and tab (it is then not shown at all)."""
    text = prompt.replace("\r\n", "\n")
    return None if has_control_character(text) else text


@dataclass
class Proposal:
    """What the confirm page shows: the session that Start would start, or why it will not."""

    folder: str | None = None
    flags: list[str] = field(default_factory=list)
    """Every flag the session gets: the default flags, the requested ones and `--remote-control`."""
    prompt: str | None = None
    """The checked prompt; None when it is refused."""
    reason: str | None = None
    copy: str | None = None
    """The prompt to copy by hand when the start is refused (None when it cannot be shown)."""


def propose(
    conn: sqlite3.Connection,
    cfg: ResumeConfig,
    project: str,
    prompt: str,
    model: str | None,
    effort: str | None,
    name: str | None,
) -> Proposal:
    """The proposal for a confirm page. Runs nothing: the catalog is the one stored in the
    index (any letters pass for a choice while none is stored); `POST /start` checks against
    the installed claude's."""
    try:
        text = check_prompt(prompt)
        stored = current_catalog(conn) or None
        flags = start_flags(cfg, requested_flags(model, effort, name, stored))
        folder = resolve_project(conn, project)
    except ResumeRefused as refused:
        return Proposal(reason=refused.reason, copy=_copyable(prompt))
    return Proposal(folder=folder, flags=flags, prompt=text)


@router.get(START_PATH, response_class=HTMLResponse)
def start_page(
    request: Request,
    project: Annotated[str, Query(description="a project key, or an indexed absolute folder")],
    prompt: Annotated[str, Query(description="the new session's first message")],
    model: Annotated[str | None, Query()] = None,
    effort: Annotated[str | None, Query()] = None,
    name: Annotated[str | None, Query()] = None,
) -> Any:
    """The confirm page for starting a new session with `prompt`: the folder, the flags and the
    whole prompt, with a Start button (`POST /start`). Starts nothing. 409, with the reason and
    the prompt to copy by hand, when vigil will not start it."""
    with connection(request) as conn:
        proposal = propose(conn, state(request).config.resume, project, prompt, model, effort, name)
    context = {
        "proposal": proposal,
        "model": model or None,
        "effort": effort or None,
        "name": name or None,
    }
    status = 409 if proposal.reason is not None else 200
    return templates.TemplateResponse(
        request, "start.html", context, status_code=status, headers=PAGE_HEADERS
    )


def from_a_browser(request: Request) -> bool:
    """Whether the guard let `request` in on a credential a person's browser sends: this
    machine (loopback), the login cookie, or a Cloudflare Access user. Each of those needs this
    service's `Origin` on a POST. A bearer token and an Access service token are not."""
    how = request.scope.get(ACCESS_KEY)
    grant = request.scope.get(GRANT_KEY)
    if how in ("local", "cookie"):
        return True
    return how == "access" and isinstance(grant, Grant) and grant.browser


@router.post(
    START_PATH,
    response_model=ResumeOut,
    response_model_exclude_unset=True,
    responses={
        400: {"model": RefusalOut},
        403: {"model": RefusalOut},
        409: {"model": RefusalOut},
    },
)
def start_session(
    request: Request,
    folder: Annotated[str, Form()],
    prompt: Annotated[str, Form()],
    model: Annotated[str | None, Form()] = None,
    effort: Annotated[str | None, Form()] = None,
    name: Annotated[str | None, Form()] = None,
    confirm: Annotated[str | None, Form()] = None,
) -> dict[str, object] | JSONResponse:
    """Start a new session in `folder` with `prompt` as its first message, from the confirm
    page's form. 400 without `confirm=yes`; 403 unless from a person's browser; 409 with the
    reason when the prompt, a flag or the folder is refused, or the start is (each before
    anything is launched). Otherwise answers as a resume does: the Remote Control link once the
    session has one (from another machine), else `pending`; at the desk, a terminal on it."""
    if confirm != "yes":
        return refusal_response(400, "starting needs confirm=yes")
    if not from_a_browser(request):
        with audited(request, "start"):  # recorded as refused
            return refusal_response(
                403, "a session with a prompt is started only from the confirm page, in a browser"
            )
    web = state(request)
    new_id = str(uuid.uuid4())
    with connection(request) as conn:
        try:
            with audited(request, "start") as action:
                text = check_prompt(prompt)
                # Value rules first, so a bad value is refused before `claude` is asked anything.
                requested_flags(model, effort, name, None)
                cwd = indexed_folder(conn, folder)
                action.targets["project"] = os.path.basename(cwd)
                refresh_catalog(conn)
                flags = requested_flags(model, effort, name, current_catalog(conn))
                caps, _ = web.live.get()
                plan = plan_start_new(
                    cwd, flags, caps, web.config.resume, os.environ, new_id, prompt=text
                )
                started = launch_plan(plan, conn, action)
        except ResumeRefused as refused:
            return refusal_response(409, refused.reason)
    return resume_answer(web, started)
