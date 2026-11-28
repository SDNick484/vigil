"""The analysis endpoints (spec `docs/superpowers/specs/2026-11-28-vigil-analysis-design.md`
§8.2): what a session's transcripts record, without their content (`vigil.analysis`).

Read-only and local: a hub holds no transcripts, so every route here is `local_only`. One route
function per endpoint.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from vigil.analysis import load_report, summary_of
from vigil.index.queries import get_session
from vigil.web import connection, local_only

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
