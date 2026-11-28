"""The analysis endpoints (spec `docs/superpowers/specs/2026-11-28-vigil-analysis-design.md`
§8.2): what a session's transcripts record, without their content (`vigil.analysis`).

Read-only and local: a hub holds no transcripts, so every route here is `local_only`. One route
function per endpoint.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from vigil.analysis import load_report, project_report, summary_of
from vigil.analysis.project import DEFAULT_SINCE, parse_when
from vigil.analysis.report import clean_report
from vigil.index.queries import get_session
from vigil.peers import PEER_TIMEOUT, is_session_id
from vigil.web import connection, local_only, state
from vigil.web.api import RefusalOut

router = APIRouter(tags=["api"], dependencies=[Depends(local_only)])

UNREADABLE = "this session's transcript cannot be read"


def _no_session(ident: str) -> str:
    return f"no session matches {ident!r} (unknown, or an ambiguous id prefix)"


@router.get("/api/v1/sessions/{session_id}/analysis", response_model=dict[str, Any])
def session_analysis(
    request: Request,
    session_id: str,
    detail: Annotated[
        Literal["summary", "full"], Query(description="`full` adds the detail lists")
    ] = "summary",
) -> dict[str, Any]:
    """The analysis report of a session (id, unique id prefix or exact title): the summary, or
    with `detail=full` the detail lists too. Cached in the index (`vigil.analysis.load_report`).
    404 when there is no such session or its transcript cannot be read."""
    with connection(request) as conn:
        row = get_session(conn, session_id)
        if row is None:
            raise HTTPException(status_code=404, detail=_no_session(session_id))
        try:
            report = load_report(conn, row)
        except OSError:
            raise HTTPException(status_code=404, detail=UNREADABLE) from None
    return report if detail == "full" else summary_of(report)


# The mirror for a peer's session (`/peers/{peer}/...`), as the review mirrors in
# `vigil.web.review` do it.

PEER_UNREADABLE = "the peer sent an analysis this vigil cannot read"

_PEER_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"model": RefusalOut},
    502: {"model": RefusalOut},
}


@router.get(
    "/peers/{peer}/api/v1/sessions/{session_id}/analysis",
    response_model=dict[str, Any],
    responses=_PEER_RESPONSES,
)
def session_analysis_on_peer(
    request: Request,
    peer: str,
    session_id: str,
    detail: Annotated[
        Literal["summary", "full"], Query(description="`full` adds the detail lists")
    ] = "summary",
) -> dict[str, Any] | JSONResponse:
    """The analysis report of a session of the peer called `peer`, read from the peer's
    `GET /api/v1/sessions/{id}/analysis` (the id and `detail` are all that is sent) and rebuilt
    here by `vigil.analysis.report.clean_report` before it is served, with `"machine": "<peer>"`
    (without the detail lists unless `detail=full`, whatever the peer sent). Nothing is cached
    here. The peer's 404 comes back with its name before the reason; 502 when
    the peer cannot be reached, refuses the request or sends an analysis this vigil cannot read;
    404 when there is no peer called `peer`."""
    if not is_session_id(session_id):
        return JSONResponse({"ok": False, "reason": _no_session(session_id)}, status_code=404)
    path = f"/api/v1/sessions/{quote(session_id, safe='')}/analysis?detail={detail}"
    status, answer = state(request).peers.forward(peer, "GET", path, timeout=PEER_TIMEOUT)
    if not 200 <= status < 300:
        return JSONResponse(answer, status_code=status)  # the peer's refusal, as `forward` made it
    report = clean_report(answer)
    if report is None:
        reason = f"{peer}: {PEER_UNREADABLE}"
        return JSONResponse({"ok": False, "reason": reason}, status_code=502)
    return {**(report if detail == "full" else summary_of(report)), "machine": peer}


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(at: datetime) -> datetime:
    """A query time; one with no offset is UTC."""
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)).astimezone(UTC)


@router.get("/api/v1/analysis", response_model=dict[str, Any])
def project_analysis(
    request: Request,
    project: Annotated[str, Query(description="a project key, as `/api/v1/projects` lists it")],
    since: Annotated[
        datetime | None, Query(description="the window's start (ISO 8601); 14 days ago if absent")
    ] = None,
    until: Annotated[
        datetime | None, Query(description="the window's end (ISO 8601); open if absent")
    ] = None,
) -> dict[str, Any]:
    """The project report (`vigil.analysis.project_report`): the project's sessions in the window
    side by side, with totals that count forked and copied history once. 404 for an unknown
    project, 422 when `until` is before `since`."""
    start = _utc(since) if since is not None else parse_when(DEFAULT_SINCE, _now())
    end = _utc(until) if until is not None else None
    if end is not None and end < start:
        raise HTTPException(status_code=422, detail="until is before since")
    with connection(request) as conn:
        report = project_report(conn, project, start, end)
    if report is None:
        raise HTTPException(status_code=404, detail=f"no project {project}")
    return report
