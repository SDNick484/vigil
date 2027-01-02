"""The scorecard of delegated work (`vigil.fleet.scorecard`).

- `GET /api/v1/scorecard`: its rows.
- `GET /scorecard`: the page, drawn here with no script, in the look of the live page."""

import contextlib
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import AwareDatetime

from vigil.fleet.scorecard import OUTCOMES, Row, scorecard, to_json
from vigil.web import state
from vigil.web.fleet import LIVE_CSP
from vigil.web.pages import render

router = APIRouter()

DAYS = 30
"""The window when none is asked for."""
CHOICES = (7, 30, 90, 365)
"""The windows the page links to."""
PERCENT_FROM = 10
"""A row with fewer runs shows counts alone."""
_EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)


def _rows(request: Request, start: datetime, end: datetime) -> list[Row] | None:
    """None when this vigil keeps no fleet store."""
    fleet = state(request).fleet
    if fleet is None:
        return None
    with contextlib.closing(fleet()) as conn:
        return scorecard(conn, start, end)


# Not `async`: FastAPI runs these in a worker thread, where the connection is opened and closed.


@router.get("/api/v1/scorecard")
def api_scorecard(
    request: Request,
    start: Annotated[AwareDatetime | None, Query(alias="from", ge=_EARLIEST)] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to", ge=_EARLIEST)] = None,
) -> dict[str, Any]:
    """The finished hand-offs that started from `from` up to and without `to`, times with a zone,
    summed in `rows` per harness, model, and kind of task. Without `to` it is now, and without
    `from`, 30 days before `to`.

    Each run is in one of `outcomes`: `taken`, `failed` (it did not finish, and was not taken),
    `discarded`, `expired`, or `open` (nothing was decided yet). `wall_seconds`, `tokens`, and
    `denied_requests` each say in `runs` how many of the row's runs they are about, and are null
    when that is none: not known, which is not zero."""
    now = datetime.now(UTC)
    end = now if end is None else end.astimezone(UTC)
    start = end - timedelta(days=DAYS) if start is None else start.astimezone(UTC)
    if start > end:
        raise HTTPException(status_code=422, detail="`from` is after `to`")
    rows = _rows(request, start, end)
    if rows is None:
        raise HTTPException(status_code=404, detail="fleet is not enabled")
    return {"from": start.isoformat(), "to": end.isoformat(), "rows": [to_json(r) for r in rows]}


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    whole = round(seconds)
    if whole < 60:
        return f"{whole} s"
    if whole < 3600:
        return f"{whole // 60} min {whole % 60:02} s"
    return f"{whole // 3600} h {whole % 3600 // 60:02} min"


def _number(count: int | None) -> str:
    return "unknown" if count is None else f"{count:,}"


def _missing(known: int, runs: int) -> str | None:
    """What a sum leaves out, when it is about some of a row's runs but not all."""
    return f"{runs - known} of {runs} runs unknown" if 0 < known < runs else None


def _shown(row: Row) -> dict[str, Any]:
    """A row as the page's words."""
    outcomes = []
    for name in OUTCOMES:
        count = row.outcomes[name]
        share = f"{round(100 * count / row.runs)}%" if row.runs >= PERCENT_FROM else None
        outcomes.append({"name": name, "count": count, "share": share})
    cached = (row.cache_read_tokens or 0) + (row.cache_write_tokens or 0)
    return {
        "harness": row.harness,
        "kind": row.kind or "unknown",
        "model": row.model or "unknown",
        "runs": row.runs,
        "outcomes": outcomes,
        "median": _duration(row.median_seconds),
        "total": _duration(row.total_seconds),
        "untimed": _missing(row.timed_runs, row.runs),
        "input": _number(row.input_tokens),
        "output": _number(row.output_tokens),
        "cached": _number(cached) if cached else None,
        "untold": _missing(row.token_runs, row.runs),
        "denied": _number(row.denied_requests),
        "uncounted": _missing(row.denied_runs, row.runs),
    }


@router.get("/scorecard", response_class=HTMLResponse)
def scorecard_page(request: Request, days: Annotated[int, Query(ge=1, le=3650)] = DAYS) -> Any:
    """The table of the hand-offs that started in the last `days`."""
    end = datetime.now(UTC)
    rows = _rows(request, end - timedelta(days=days), end)
    context = {
        "days": days,
        "choices": CHOICES,
        "kept": rows is not None,
        "rows": [_shown(row) for row in rows or ()],
        "percent_from": PERCENT_FROM,
    }
    page = render(request, "scorecard.html", context)
    page.headers["Content-Security-Policy"] = LIVE_CSP
    return page
