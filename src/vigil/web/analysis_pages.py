"""The analysis pages (spec `docs/superpowers/specs/2026-11-28-analysis-in-the-browser-design.md`,
section 8): a session's analysis report in full, at `/sessions/{id}/analysis`, and for a peer's
session at `/peers/{peer}/sessions/{id}/analysis`.

HTML only; the JSON is `vigil.web.analysis`. A page shows report fields (names, ids, counts,
sizes, timings, line numbers, validated pull request links) and nothing else from the
transcript. Every figure that was not recorded reads `not recorded`, never 0 (the filters
below, and `vigil.analysis.render`'s). A hub holds no transcripts, so both routes are
`local_only`. One handler per route, each building one context dict for its template, so a
change adds a key to that dict.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from vigil.analysis import NotAnalysed, load_report, project_report
from vigil.analysis.project import DEFAULT_SINCE, parse_when
from vigil.analysis.render import NOT_RECORDED, count, duration
from vigil.harness.claude.catalog import current_catalog
from vigil.index.queries import get_session
from vigil.peers import PeerReview, local_machine
from vigil.review.store import list_reviews
from vigil.web import connection, local_only, state
from vigil.web.analysis import fetch_peer_report
from vigil.web.pages import peer_reviews, templates

router = APIRouter(tags=["pages"])

CANNOT_BE_READ = "This session's transcript cannot be read."


def _stamp(value: Any) -> str:
    """A report time (ISO 8601) in the machine's local time, or `not recorded`."""
    if not isinstance(value, str):
        return NOT_RECORDED
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return NOT_RECORDED


def _cost(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return NOT_RECORDED
    return f"${value:,.2f}" if value == 0 or abs(value) >= 0.01 else f"${value:.4f}"


def _share(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return NOT_RECORDED
    return f"{value:.0%}"


def _flex(value: Any) -> int:
    """A bar segment's weight: a whole number of milliseconds, 0 when not recorded."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return 0
    return int(value)


def _weight(value: Any, key: str | None) -> float:
    if key is not None:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _ranked(mapping: Any, key: str | None = None) -> list[tuple[str, Any]]:
    """`(name, entry)` pairs of a report's name map, largest first by `entry[key]` (by the entry
    itself when `key` is None); a figure that is not a number counts as 0 for the order only."""
    if not isinstance(mapping, dict):
        return []
    return sorted(mapping.items(), key=lambda item: _weight(item[1], key), reverse=True)


def _top(items: Any, key: str) -> list[Any]:
    """The report records `items` (a list), largest first by `key`."""
    found = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    return sorted(found, key=lambda item: _weight(item, key), reverse=True)


templates.env.filters["duration"] = duration
templates.env.filters["count"] = count
templates.env.filters["stamp"] = _stamp
templates.env.filters["cost"] = _cost
templates.env.filters["share"] = _share
templates.env.filters["flex"] = _flex
templates.env.filters["ranked"] = _ranked
templates.env.filters["top"] = _top


def _render(request: Request, context: dict[str, Any], status_code: int = 200) -> Any:
    return templates.TemplateResponse(request, "analysis_session.html", context, status_code)


@router.get(
    "/sessions/{session_id}/analysis",
    response_class=HTMLResponse,
    dependencies=[Depends(local_only)],
)
def session_analysis_page(request: Request, session_id: str) -> Any:
    """A session's analysis report in full (`detail=full`, from the index's cache), then its
    newest review with the button that starts one (the verdict). 404 when there is no such
    session, and, with the page's own message, when its transcript cannot be read; 409 when
    it is not a Claude Code session."""
    web = state(request)
    report: dict[str, Any] | None = None
    error: str | None = None
    status = 404
    with connection(request) as conn:
        row = get_session(conn, session_id)
        if row is None:
            return _render(request, {"row": None, "ident": session_id}, 404)
        try:
            report = load_report(conn, row)
        except OSError:
            error = CANNOT_BE_READ
        except NotAnalysed as refused:
            error, status = str(refused), 409
        reviews = list_reviews(conn, row.session_id, row.harness)
        catalog = current_catalog(conn)
    context = {
        "row": row,
        "report": report,
        "machine": local_machine(web.config),
        "peer": None,
        "reviews": reviews,
        "review_peer": None,
        "catalog": catalog,
        "review_budget": web.config.review.max_budget_usd,
        "error": error,
        "session_last_activity": row.last_activity_at,
    }
    return _render(request, context, status if error else 200)


@router.get(
    "/peers/{peer}/sessions/{session_id}/analysis",
    response_class=HTMLResponse,
    dependencies=[Depends(local_only)],
)
def peer_session_analysis_page(request: Request, peer: str, session_id: str) -> Any:
    """The analysis of a peer's session, asked of the peer now (it has `ANALYSIS_PEER_TIMEOUT`
    seconds) and rebuilt here before it is drawn, with the peer's newest review and the button
    that starts one on the peer. There is no project link: the project page is local only."""
    hub = state(request).peers
    result = hub.results().get(peer) if hub.peer(peer) is not None else None
    row = None
    if result is not None:
        row = next((s for s in result.sessions if s.session_id == session_id), None)
    if result is None or row is None:
        return _render(request, {"row": None, "ident": session_id}, 404)
    report, error = fetch_peer_report(request, peer, row.session_id)
    reviews: list[PeerReview] = []
    reviews_error: str | None = None
    if report is not None:
        reviews, reviews_error = peer_reviews(hub, peer, row.session_id)
    context = {
        "row": row,
        "report": report,
        "machine": peer,
        "peer": peer,
        "reviews": reviews,
        "reviews_error": reviews_error,
        "review_peer": peer,
        "catalog": None,
        "review_budget": None,
        "error": error,
        "session_last_activity": row.last_activity_at,
    }
    return _render(request, context, 502 if error else 200)


def _now() -> datetime:
    return datetime.now(UTC)


@router.get(
    "/projects/analysis",
    response_class=HTMLResponse,
    dependencies=[Depends(local_only)],
)
def project_analysis_page(
    request: Request, project: str = "", since: str = "", until: str = ""
) -> Any:
    """This machine's sessions of one project side by side over a window (the project report,
    `vigil.analysis.project_report`). `since` (default `DEFAULT_SINCE`) and `until` (default
    open) take what the CLI takes. A window that cannot be read, or that ends before it starts,
    gives the page with a plain message and 422; an unknown project gives 404."""
    since_text = since.strip() or DEFAULT_SINCE
    until_text = until.strip()
    context: dict[str, Any] = {
        "project": project,
        "since_text": since_text,
        "until_text": until_text,
        "report": None,
        "error": None,
    }
    now = _now()
    try:
        start = parse_when(since_text, now)
        end = parse_when(until_text, now) if until_text else None
        if end is not None and end < start:
            raise ValueError("until is before since")
    except ValueError as error:
        context["error"] = str(error)
        return templates.TemplateResponse(request, "analysis_project.html", context, 422)
    with connection(request) as conn:
        report = project_report(conn, project, start, end)
    context["report"] = report
    status = 200 if report is not None else 404
    return templates.TemplateResponse(request, "analysis_project.html", context, status)
