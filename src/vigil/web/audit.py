"""The audit log for the web's control actions (`vigil.fleet.audit`): who a request is from, and
the answer when a row cannot be written.

An action that a person asks for on a peer's session is recorded by the peer, which carries it
out, under the name of the token this machine sent."""

from fastapi import Request
from fastapi.responses import JSONResponse

from vigil.fleet.audit import Action, ActionName, AuditError, policy_hash
from vigil.web import state
from vigil.web.auth import Grant
from vigil.web.security import ACCESS_KEY, GRANT_KEY

LOOPBACK = "loopback"


def actor(request: Request) -> str:
    """How the guard let `request` in: `loopback`, a token's name, or an Access identity."""
    if request.scope.get(ACCESS_KEY) == "local":
        return LOOPBACK
    grant = request.scope.get(GRANT_KEY)
    return (grant.who if isinstance(grant, Grant) else None) or "unknown"


def audited(request: Request, name: ActionName, **targets: object) -> Action:
    """The context to take the action `name` on `targets` in, for `request`. Raises AuditError
    where vigil keeps no audit log (a hub, which has no control action)."""
    web = state(request)
    if web.audit is None:
        raise AuditError("this vigil keeps no audit log, and does nothing that it cannot record")
    return web.audit.action(
        name, actor=actor(request), policy=policy_hash(web.config), targets=targets
    )


async def refuse_unrecorded(request: Request, error: Exception) -> JSONResponse:
    """The answer to a request whose action was not taken because its row could not be written."""
    return JSONResponse({"ok": False, "reason": f"not done: {error}"}, status_code=500)
