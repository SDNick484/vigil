"""The HTML pages (`router`): the sessions list, the session detail page and the static files.

On a hub (`mode = "hub"`) the sessions list is every machine's pushed sessions (`vigil.hub`), and
a session's page is `/machines/{name}/sessions/{id}` (`vigil.web.hub_pages`).

With peers configured (v2, `vigil.peers`), the sessions list merges in the peers' sessions with a
machine column, filtered here as the index filters this machine's own, and a peer's session has a
detail page under `/peers/{name}/sessions/{id}` built from what the peer last sent.

Pages are server-rendered Jinja2 templates over the same queries the JSON API uses; htmx (vendored
in `static/`) only adds the live search filter and the inline results of Resume and metadata
edits. Viewing works without JavaScript. The state-changing POSTs are the ones in `vigil.web.api`.
"""

import shlex
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from vigil.commands import resume_command
from vigil.harness import CLAUDE_CODE
from vigil.harness.claude.catalog import current_catalog
from vigil.hub import HubSession, hub_rows
from vigil.index.queries import (
    SessionRow,
    chain,
    get_session,
    harnesses,
    list_projects,
    list_sessions,
    vigil_launch_flags,
)
from vigil.peers import (
    PEER_TIMEOUT,
    PeerHub,
    PeerReview,
    PeerSession,
    filter_sessions,
    local_machine,
    newest_first,
    numbers_from_peer,
    review_from_dict,
    with_machine,
)
from vigil.resume import TERMINAL_ALLOWED, attach_argv
from vigil.review.numbers import SessionNumbers, compute_numbers, wall_clock
from vigil.review.store import list_reviews
from vigil.serialize import apply_status
from vigil.usage import build_report, refresh_sources
from vigil.waiting_labels import LABELS, needs_you
from vigil.web import connection, local_only, state
from vigil.wire import display_name

router = APIRouter(tags=["pages"])

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"

LIST_LIMIT = 500
"""Most sessions the sessions page lists."""

PREVIEW_CHARS = 120
"""How much of a session's first prompt a list row shows when it has no name."""


def _when(value: datetime | None) -> str:
    """A time as `YYYY-MM-DD HH:MM` in the machine's local zone, or a dash."""
    return value.astimezone().strftime("%Y-%m-%d %H:%M") if value else "-"


def _preview(text: str | None) -> str:
    """The first line of `text`, shortened for a list row."""
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return first if len(first) <= PREVIEW_CHARS else first[: PREVIEW_CHARS - 1] + "…"


def peer_of(row: SessionRow) -> str | None:
    """The peer a session is on, or None for this machine's own."""
    return row.peer if isinstance(row, PeerSession) else None


def session_url(row: SessionRow, session_id: str | None = None) -> str:
    """The detail page of `row` (or of `session_id` on the same machine)."""
    ident = quote(session_id or row.session_id, safe="")
    if isinstance(row, HubSession):
        return f"/machines/{quote(row.machine, safe='')}/sessions/{ident}"
    peer = peer_of(row)
    return f"/peers/{quote(peer, safe='')}/sessions/{ident}" if peer else f"/sessions/{ident}"


def row_key(row: SessionRow) -> str:
    """A name for `row` that is unique on the page (ids repeat across machines), for element ids
    and for `open_links`."""
    if isinstance(row, HubSession):
        return f"{row.machine}-{row.session_id}"
    peer = peer_of(row)
    return f"{peer}-{row.session_id}" if peer else row.session_id


def open_links(rows: list[SessionRow]) -> dict[str, str]:
    """The Remote Control link to offer for each of `rows` that has one, by `row_key`: the
    `open_url` the owning machine worked out from its live sessions (`apply_status` for this
    machine's own, what the peer sent for a peer's). A stale peer row offers none."""
    return {row_key(r): r.open_url for r in rows if r.open_url is not None and not _stale(r)}


def resume_url(row: SessionRow) -> str:
    """Where Resume on `row` posts: this machine's resume action, or the one forwarding to its
    peer."""
    return session_url(row) + "/resume"


def restart_url(row: SessionRow) -> str:
    """Where Restart with Remote Control on `row` posts: this machine's restart action, or the
    one forwarding to its peer."""
    return session_url(row) + "/restart-remote"


def busy_keys(rows: list[SessionRow]) -> set[str]:
    """The `row_key` of each of `rows` whose live session is working now, as its owning machine
    says (`SessionRow.busy`)."""
    return {row_key(row) for row in rows if row.busy}


templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.filters["when"] = _when
templates.env.globals["session_name"] = display_name
templates.env.globals["preview"] = _preview
templates.env.globals["peer_of"] = peer_of
templates.env.globals["session_url"] = session_url
templates.env.globals["resume_url"] = resume_url
templates.env.globals["restart_url"] = restart_url
templates.env.globals["row_key"] = row_key
templates.env.globals["wall_clock"] = wall_clock
templates.env.globals["resume_command"] = resume_command


def is_claude_code(row: SessionRow) -> bool:
    """Whether vigil can resume, restart, review, and analyze `row`."""
    return row.harness == CLAUDE_CODE


def harness_name(row: SessionRow) -> str:
    """What to call the harness of `row`: its name when vigil knows one, else its id."""
    return "Claude Code" if is_claude_code(row) else row.harness


templates.env.globals["is_claude_code"] = is_claude_code
templates.env.globals["harness_name"] = harness_name


def _stale(row: SessionRow) -> bool:
    return row.stale


def is_active(row: SessionRow) -> bool:
    """Whether `row` is running or in the background right now. A stale peer row is what the peer
    last sent, not what is happening, so it is never active."""
    return row.status in ("running", "background") and not row.stale


templates.env.globals["is_active"] = is_active


def waiting_label(row: SessionRow) -> str | None:
    """What an active row says it waits for from a person ("needs permission", "asked a
    question", "waiting for your reply"), as its owning machine worked it out
    (`SessionRow.waiting_on`); None when it waits for nothing that is known, or is not active."""
    return LABELS[row.waiting_on] if row.waiting_on is not None and is_active(row) else None


def needs_person(row: SessionRow) -> bool:
    """Whether `row` is active and stopped until a person acts: at a permission prompt or a
    question (not a finished turn)."""
    return is_active(row) and needs_you(row.waiting_on)


templates.env.globals["waiting_label"] = waiting_label
templates.env.globals["needs_person"] = needs_person


def attach_command(row: SessionRow) -> str:
    """The command that reattaches a terminal to `row` while it runs in the background, on the
    machine that runs it."""
    return shlex.join(attach_argv(row.session_id))


templates.env.globals["attach_command"] = attach_command


@dataclass(frozen=True)
class ProjectGroup:
    """The sessions of one project, in the order they were listed (newest activity first), except
    that the ones that need a person (`needs_person`) come first."""

    key: str
    label: str
    sessions: list[SessionRow]
    active: bool = False
    """Some session is running or in the background (and not stale)."""
    idle_count: int = 0
    """How many of the sessions are not active."""
    need_you: int = 0
    """How many of the sessions need a person (`needs_person`)."""
    unknown_count: int = 0
    """How many of the sessions that are not active have the status `unknown`."""

    @property
    def running(self) -> int:
        return sum(1 for s in self.sessions if is_active(s) and s.status == "running")

    @property
    def background(self) -> int:
        return sum(1 for s in self.sessions if is_active(s) and s.status == "background")


@dataclass(frozen=True)
class StatusCounts:
    """What the sessions page's summary line shows. `unknown` is the sessions whose status is not
    known and `idle` every other session that is not active; `need_you` counts the active ones
    stopped at a permission prompt or a question (`needs_person`), which are also counted as
    running or background."""

    running: int
    background: int
    idle: int
    projects: int
    need_you: int = 0
    unknown: int = 0


def _unknown(row: SessionRow) -> bool:
    return row.status == "unknown" and not is_active(row)


def group_by_project(rows: list[SessionRow]) -> list[ProjectGroup]:
    """`rows` grouped by project; groups are ordered by their newest session, which comes first
    in `rows`, except that a group with a session that needs a person (`needs_person`) comes
    before those without. In a group, those sessions come first; the rest keep their order."""
    grouped: dict[str, list[SessionRow]] = {}
    for row in rows:
        grouped.setdefault(row.project_key, []).append(row)
    groups = [
        ProjectGroup(
            key,
            sessions[0].project_label,
            sorted(sessions, key=lambda s: not needs_person(s)),
            active=any(is_active(s) for s in sessions),
            idle_count=sum(1 for s in sessions if not is_active(s)),
            need_you=sum(1 for s in sessions if needs_person(s)),
            unknown_count=sum(1 for s in sessions if _unknown(s)),
        )
        for key, sessions in grouped.items()
    ]
    return sorted(groups, key=lambda g: g.need_you == 0)


def split_groups(groups: list[ProjectGroup]) -> tuple[list[ProjectGroup], list[ProjectGroup]]:
    """`groups` as `(active, quiet)`, each in the order given."""
    return [g for g in groups if g.active], [g for g in groups if not g.active]


def count_statuses(rows: list[SessionRow]) -> StatusCounts:
    """The running, background, idle, and unknown sessions in `rows`, how many projects they span,
    and how many need a person."""
    running = sum(1 for r in rows if is_active(r) and r.status == "running")
    background = sum(1 for r in rows if is_active(r) and r.status == "background")
    unknown = sum(1 for r in rows if _unknown(r))
    return StatusCounts(
        running,
        background,
        len(rows) - running - background - unknown,
        len({r.project_key for r in rows}),
        sum(1 for r in rows if needs_person(r)),
        unknown,
    )


def render(request: Request, name: str, context: dict[str, Any], status_code: int = 200) -> Any:
    return templates.TemplateResponse(request, name, context, status_code=status_code)


@router.get("/", response_class=HTMLResponse)
def sessions_page(
    request: Request,
    q: Annotated[str, Query()] = "",
    project: Annotated[str, Query()] = "",
    all_: Annotated[bool, Query(alias="all")] = False,
) -> Any:
    """Sessions grouped by project, newest activity first. A request from htmx (the live search)
    gets just the results, to swap into the page. On a hub, the sessions of every machine as it
    last pushed them."""
    web = state(request)
    offline: list[tuple[str, datetime | None, str]] = []
    last_seen: dict[str, datetime | None] = {}
    quiet_machines: list[tuple[str, datetime | None]] = []
    rows: list[SessionRow]
    if web.hub is not None:
        every = hub_rows(web.hub, web.config)
        present = {row.harness for row in every}
        found = filter_sessions(
            every,
            query=q or None,
            project_key=project or None,
            include_archived=all_,
            collapse_chains=not all_,
        )
        rows = [*found[:LIST_LIMIT]]
        states = web.hub.machines()
        last_seen = {machine.name: machine.last_seen_at for machine in states}
        quiet_machines = [(m.name, m.last_seen_at) for m in states if m.stale]
    else:
        with connection(request) as conn:
            rows = list_sessions(
                conn,
                query=q or None,
                project_key=project or None,
                include_archived=all_,
                collapse_chains=not all_,
                limit=LIST_LIMIT,
            )
            present = harnesses(conn)
        caps, live = web.live.get()
        rows = apply_status(rows, caps, live)
    if web.config.peers:
        merged = with_machine(rows, local_machine(web.config))
        for name, result in web.peers.results().items():
            present |= {row.harness for row in result.sessions}
            merged += filter_sessions(
                result.sessions,
                query=q or None,
                project_key=project or None,
                include_archived=all_,
                collapse_chains=not all_,
            )
            if result.error is not None:
                offline.append((name, result.fetched_at, result.error))
        rows = newest_first(merged)[:LIST_LIMIT]
    groups = group_by_project(rows)
    active, quiet = split_groups(groups)
    context = {
        "groups": groups,
        "active": active,
        "quiet": quiet,
        "counts": count_statuses(rows),
        "searching": bool(q),
        "count": len(rows),
        "q": q,
        "project": project,
        "all": all_,
        "machines": bool(web.config.peers) or web.hub is not None,
        "harnesses": len(present) > 1,
        "hub": web.hub is not None,
        "last_seen": last_seen,
        "quiet_machines": quiet_machines,
        "offline": offline,
        "open_links": open_links(rows),
        "busy": busy_keys(rows),
        "at_desk": TERMINAL_ALLOWED.get(),
    }
    if request.headers.get("hx-request") == "true":
        # Just the results block, to swap into the page without reloading it.
        template = templates.get_template("sessions.html")
        results = template.blocks["results"](template.new_context({"request": request, **context}))
        return HTMLResponse("".join(results))
    return render(request, "sessions.html", context)


def token_numbers(row: SessionRow, flags: list[str]) -> SessionNumbers | None:
    """The session's token numbers, or None when it is not a Claude Code session, or its transcript
    cannot be read or holds no usage (the panel is then left out)."""
    if not is_claude_code(row):
        return None
    try:
        numbers = compute_numbers(Path(row.transcript_path), flags)
    except OSError:
        return None
    return numbers if numbers.turns else None


@router.get(
    "/sessions/{session_id}", response_class=HTMLResponse, dependencies=[Depends(local_only)]
)
def session_page(request: Request, session_id: str) -> Any:
    """Everything indexed about one session, its last exchange, where its tokens went (read from
    the transcript now), its reviews (newest first) with Review this session, the command that
    resumes it by hand, its resume chain, and forms to edit its label, note, pin and archive
    state."""
    with connection(request) as conn:
        row = get_session(conn, session_id)
        links = chain(conn, row.chain_id, row.harness) if row is not None else []
        flags = vigil_launch_flags(conn, row.session_id) if row is not None else []
        reviews = list_reviews(conn, row.session_id, row.harness) if row is not None else []
        present = harnesses(conn)
        catalog = current_catalog(conn)
    if row is None:
        return render(request, "session_detail.html", {"row": None, "ident": session_id}, 404)
    web = state(request)
    caps, live = web.live.get()
    row, *links = apply_status([row, *links], caps, live)
    context = {
        "row": row,
        "chain": links if len(links) > 1 else [],
        "command": resume_command(row),
        "machine": local_machine(web.config),
        "open_links": open_links([row]),
        "busy": busy_keys([row]),
        "at_desk": TERMINAL_ALLOWED.get(),
        "numbers": token_numbers(row, flags),
        "reviews": reviews if is_claude_code(row) else None,
        "harnesses": len(present) > 1,
        "review_peer": None,
        "catalog": catalog,
        "review_budget": web.config.review.max_budget_usd,
        "session_last_activity": row.last_activity_at,
    }
    return render(request, "session_detail.html", context)


def peer_reviews(hub: PeerHub, peer: str, session_id: str) -> tuple[list[PeerReview], str | None]:
    """The reviews of `peer`'s session `session_id`, as the peer sent them (untrusted, checked by
    `review_from_dict`), and the message to show when they could not be read."""
    path = f"/api/v1/sessions/{quote(session_id, safe='')}/reviews"
    status, answer = hub.forward(peer, "GET", path, timeout=PEER_TIMEOUT)
    if status == 200 and isinstance(answer, list):
        found = (review_from_dict(item, peer) for item in answer)
        return [review for review in found if review is not None], None
    if status == 404:
        # A vigil from before reviews has no such path.
        return [], f"{peer} runs an older vigil without reviews."
    reason = answer.get("reason") if isinstance(answer, dict) else None
    reason = reason if isinstance(reason, str) else f"{peer}: not a list of reviews"
    return [], f"The reviews could not be read: {reason}"


@router.get("/peers/{peer}/sessions/{session_id}", response_class=HTMLResponse)
def peer_session_page(request: Request, peer: str, session_id: str) -> Any:
    """A peer's session as the peer last sent it: what it holds, the command that resumes it by
    hand on that machine, and Resume (forwarded to the peer). Unless the peer is stale, it is
    also asked now for where the session's tokens went and for its reviews, which are shown with
    Review this session; reviewing and acting on a suggestion are forwarded to the peer
    (`vigil.web.review`). Label and note are edited on the peer itself."""
    hub = state(request).peers
    result = hub.results().get(peer) if hub.peer(peer) is not None else None
    row = None
    if result is not None:
        row = next((s for s in result.sessions if s.session_id == session_id), None)
    if result is None or row is None:
        context: dict[str, Any] = {"row": None, "ident": session_id}
        return render(request, "session_detail.html", context, 404)
    numbers: SessionNumbers | None = None
    reviews: list[PeerReview] | None = None
    reviews_error: str | None = None
    if not result.stale:
        ident = quote(row.session_id, safe="")
        path = f"/api/v1/sessions/{ident}/numbers"
        status, answer = hub.forward(peer, "GET", path, timeout=PEER_TIMEOUT)
        numbers = numbers_from_peer(answer) if status == 200 else None
        if is_claude_code(row):
            reviews, reviews_error = peer_reviews(hub, peer, row.session_id)
    context = {
        "row": row,
        "chain": [],
        "command": resume_command(row),
        "machine": peer,
        "result": result,
        "harnesses": len({one.harness for one in result.sessions}) > 1,
        "open_links": open_links([row]),
        "busy": busy_keys([row]),
        "at_desk": TERMINAL_ALLOWED.get(),
        "numbers": numbers,
        "reviews": reviews,
        "reviews_error": reviews_error,
        "review_peer": peer,
        "session_last_activity": row.last_activity_at,
    }
    return render(request, "session_detail.html", context)


@router.get("/usage", response_class=HTMLResponse, dependencies=[Depends(local_only)])
def usage_page(request: Request, project: Annotated[str, Query()] = "") -> Any:
    """What you use inside sessions (optionally for one project), how you launch `claude`, and the
    flags and subcommands of the installed version you have never tried."""
    web = state(request)
    with connection(request) as conn:
        refresh_sources(conn, web.config)
        report = build_report(
            conn, project_key=project or None, history_enabled=web.config.usage.shell_history
        )
        projects = list_projects(conn)
    context = {"report": report, "project": project, "projects": projects}
    return render(request, "usage.html", context)


@router.get("/static/{path:path}")
def static_file(path: str) -> Response:
    """A file from the package's `static` folder (stylesheet, htmx), and nothing outside it."""
    target = (STATIC_DIR / path).resolve()
    if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(target)
