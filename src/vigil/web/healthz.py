"""`GET` and `HEAD /healthz` (`router`): vigil is up, and which commit it runs. For a monitor.

With remote access on, the guard lets this path in without credentials (`vigil.web.security`), so
the body holds the status and the commit and nothing else: no version, mode, machine names, counts
or paths. The handler opens no index, runs no `claude` and reads no snapshot; it is `async`, so a
caller without credentials takes no worker thread either.
"""

from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from vigil.web import state
from vigil.web.security import HEALTH_PATH

router = APIRouter(tags=["health"])


class HealthzOut(BaseModel):
    """`commit` is left out when it is not known."""

    status: Literal["ok"] = "ok"
    commit: str | None = None


@router.get(HEALTH_PATH, response_model=HealthzOut, response_model_exclude_none=True)
@router.head(HEALTH_PATH, response_model=HealthzOut, response_model_exclude_none=True)
async def healthz(request: Request, response: Response) -> HealthzOut:
    """Whether the service is up, and the commit it runs. Needs no credentials."""
    response.headers["Cache-Control"] = "no-store"
    return HealthzOut(commit=state(request).commit)
