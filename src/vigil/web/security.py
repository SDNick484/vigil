"""Who may talk to the service. This module is the one place access is decided; route handlers
never check it themselves.

Without remote access (no `server.token_file`, `[[server.tokens]]` or `[server.access]`; the
default, as in v1):

- The service binds to 127.0.0.1 only (`check_bind_address`).
- Every request's `Host` must name loopback (`127.0.0.1`, `localhost` or `[::1]`, any port), so a
  page on another site cannot reach the service through DNS rebinding (400 otherwise).
- Every request other than GET and HEAD must carry an `Origin` whose host and port are the
  request's `Host`, so another site cannot make the browser post to the service (403 otherwise).
- A request that came through a proxy (it carries `Forwarded`, `X-Forwarded-*` or `X-Real-IP`) or
  from a non-loopback address is refused (403): remote access needs a token.

With remote access (v2), the service may also bind to another address, and requests are of two
kinds, decided by the address the connection actually comes from (never by forwarding headers,
which a client can write):

- Local: from a loopback address, with a loopback `Host` and no forwarding headers. The v1 rules
  above apply and no token is needed, so loopback keeps working as before.
- Remote: everything else, including anything relayed by a reverse proxy on this machine. `Host`
  may also be one of `server.allowed_hosts` or the bind address. The request must carry
  `Authorization: Bearer <token>` with a configured token (then no `Origin` is needed: browsers
  never add that header on their own) or the session cookie from `/login` (then the `Origin` rule
  above still applies to anything but GET and HEAD). Without either, a browser asking for a page
  is sent to `/login` (when there is a `full` token to log in with) and anything else gets 401.
  The login page, logout and static files need no credentials. Resume from a remote request
  never opens a terminal on this machine; it returns the attach command
  (`vigil.resume.TERMINAL_ALLOWED`).

With `[server.access]` (Cloudflare Access), a remote request that may have come through a proxy
needs a valid Access assertion (`needs_assertion`): one carrying a proxy header, or one from a
loopback address that is not local (cloudflared on this machine naming the public host), or one
whose peer address the server did not give. For those, only the assertion counts
(`vigil.web.access.AccessVerifier`): its identity's grant, or 403 "Cloudflare Access: <reason>";
`Authorization` and the cookie are not looked at, so a token cannot stand in for Access, and
there is no login page. A user's assertion is sent by the browser on its own, so the `Origin`
rule applies to it as to the cookie; a service token's needs no `Origin`. A direct request (from
another address, without proxy headers) uses tokens and the cookie as above.

`GET` and `HEAD /healthz` (`is_health_check`: that exact path and those two methods), a monitor's
check, are the one exception to both. With remote access on, once the `Host` rule has passed, such
a request is let in whatever credentials it carries, good, bad or none: no token, cookie or
assertion is looked at, so the check neither fails on one nor waits for the Access keys. What it
answers (`vigil.web.healthz`) is only that vigil is up and which commit it runs. Any other method,
`/healthz/` and anything below it follow the rules above, and without remote access nothing
changes: a proxied or non-loopback request is still refused.

With `server.loopback_actions = "login"` (default `open`), with or without remote access, a local
request that may act needs a credential too (`_local`), because any process that reaches
127.0.0.1, a contained worker included, is local. Every method but GET and HEAD acts, whatever the
path, and so does a WebSocket; only login and logout, which the rules above leave open, do not. The
credential is a bearer token, whose scope then counts, or the cookie from `/login`, made with
`vigil login-token`'s one-time link (`vigil.web.login_link`) or a `full` token; with the cookie the
`Origin` rule applies. Without one, the page's script gets a 401 that names the login page, and a
plain form is sent there. GET and HEAD stay open. Nothing else changes: the `Host` rule comes first,
a proxied request is not local, and the terminal still opens here.

Every admitted request has a `Grant`: local requests, the cookie and the public paths are
`full`; a bearer token has the scope it was configured with. `authorize` then decides, from one
table, whether the grant covers the method and path (403 naming the scope needed otherwise;
`/healthz`, as above, needs none):

- `read`: GET and HEAD on `/api/v1/*` only, but for `/api/v1/map`.
- `observe`: GET and HEAD on everything but ingest: the pages, the API, and the stream. Any other
  method is refused before the path is looked at, so no route can be open to it by mistake.
- `push`: `PUT /ingest/{name}/sessions`, `POST /ingest/{name}/heartbeat`, and
  `POST /ingest/{name}/events` for its own `name` only.
- `full`: everything else vigil's pages can do; not ingest.

The guard records how a request was let in as `scope["vigil.access"]` (`local`, `bearer`,
`cookie`, `public` or `access`), its grant as `scope["vigil.grant"]`, whether it is local as
`scope["vigil.desk"]`, and whether it would have to log in to act as `scope["vigil.login"]`.
"""

import ipaddress
import re
import time
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple
from urllib.parse import quote, urlsplit

from starlette.datastructures import Headers
from starlette.requests import cookie_parser
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from vigil.config import ServerConfig
from vigil.resume import TERMINAL_ALLOWED
from vigil.web.access import ASSERTION_HEADER
from vigil.web.auth import FULL, SESSION_COOKIE, AuthError, AuthSettings, Grant, load_token

BIND_ADDRESS = "127.0.0.1"
"""The address vigil binds to by default, and the only one it binds to without a token."""

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})

SAFE_METHODS = frozenset({"GET", "HEAD"})

FORWARDING_HEADERS = frozenset(
    {"forwarded", "x-real-ip", "x-client-ip", "true-client-ip", "cf-connecting-ip"}
)
"""Headers a reverse proxy adds (besides any `X-Forwarded-*`). A request carrying one came
through a proxy, so it is never treated as local, whatever address it arrives from."""

PUBLIC_PATHS = frozenset({"/login", "/logout"})
"""Paths a remote request may use without credentials (with the `Origin` rule for POST), along
with GET and HEAD under `/static/`."""

HEALTH_PATH = "/healthz"
"""The one page or API route a remote request may read without credentials, apart from the paths
above: GET and HEAD, this exact path (`is_health_check`)."""

Access = Literal["local", "bearer", "cookie", "public", "access"]

ACCESS_KEY = "vigil.access"
"""Where the guard records, in the ASGI scope, how a request was let in."""

GRANT_KEY = "vigil.grant"
"""Where the guard records, in the ASGI scope, the `Grant` a request was let in with."""

DESK_KEY = "vigil.desk"
"""Where the guard records, in the ASGI scope, whether a request is local, however it was let in."""

LOGIN_KEY = "vigil.login"
"""Where the guard records, in the ASGI scope, that a local request was let in to read only: the
pages then offer the login page."""

LOGIN_PATH = "/login"

API_PREFIX = "/api/v1/"

MAP_PATH = "/api/v1/map"
"""Under `API_PREFIX`, but it holds file paths, so `read` does not cover it (`vigil.web.maps`)."""

INGEST_PREFIX = "/ingest/"

_INGEST = re.compile(r"/ingest/([^/]+)/(sessions|heartbeat|events|map)")
_INGEST_METHODS = {"sessions": "PUT", "heartbeat": "POST", "events": "POST", "map": "POST"}


class Admitted(NamedTuple):
    """A request the guard lets in: how, and what it may do."""

    how: Access
    grant: Grant
    signed_in_here: bool = False
    """It is local, and was let in on a credential."""
    login: bool = False
    """It is local and may read only: to act, it would need a login."""

    @property
    def desk(self) -> bool:
        """It is local: from this machine, and not through a proxy."""
        return self.how == "local" or self.signed_in_here


class BindRefused(Exception):
    """The service may not bind to the address asked for."""


def check_bind_address(host: str, server: ServerConfig) -> None:
    """Raise BindRefused unless vigil may listen on `host`: 127.0.0.1 always; any other IP
    address only with remote access configured (`server.remote_enabled`) and every configured
    token file one that `vigil.web.auth.load_token` accepts (it exists, is private to the user,
    mode 0600, and holds a long enough token)."""
    if host == BIND_ADDRESS:
        return
    if not server.remote_enabled:
        raise BindRefused(
            f"refusing to listen on {host}: vigil serves on {BIND_ADDRESS} only unless remote "
            "access is configured (server.token_file, [[server.tokens]] or [server.access]; see "
            "Remote access in the README)"
        )
    try:
        ipaddress.ip_address(host)
    except ValueError:
        raise BindRefused(f"refusing to listen on {host}: not an IP address") from None
    files = [server.token_file] if server.token_file is not None else []
    files += [token.file for token in server.tokens]
    for path in files:
        try:
            load_token(path)
        except AuthError as error:
            raise BindRefused(f"refusing to listen on {host}: {error}") from None


def host_name(host: str) -> str | None:
    """The host name of a `Host` header value (`name[:port]` or `[v6]:port`), lowercased, or None
    when it is malformed."""
    host = host.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return None
        name, rest = host[: end + 1], host[end + 1 :]
    else:
        name, sep, port = host.partition(":")
        rest = sep + port
    if rest and not (rest.startswith(":") and rest[1:].isdigit()):
        return None
    return name or None


def is_loopback_host(host: str | None) -> bool:
    """Whether a `Host` header value names this machine's loopback interface."""
    return host is not None and host_name(host) in LOOPBACK_HOSTS


def is_same_origin(origin: str | None, host: str) -> bool:
    """Whether an `Origin` header value is an http(s) origin on exactly `host` (name and port)."""
    if not origin:
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and parts.netloc.lower() == host.strip().lower()
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    )


def is_loopback_address(address: str) -> bool:
    """Whether an IP address (as text) is a loopback address, IPv4-mapped ones included."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def peer_address(scope: Scope) -> str | None:
    """The IP address the connection comes from, as the server saw it; None when the server
    gave none, or something other than an IP address."""
    client = scope.get("client")
    if not client:
        return None
    try:
        return str(ipaddress.ip_address(client[0]))
    except ValueError:
        return None


def is_forwarded(headers: Headers) -> bool:
    """Whether the request carries a header a reverse proxy adds."""
    return any(
        name in FORWARDING_HEADERS or name.startswith("x-forwarded-") for name in headers.keys()
    )


def is_health_check(scope: Scope) -> bool:
    """Whether the request is `GET` or `HEAD /healthz`, which needs no credentials. The path is
    compared whole: `/healthz/` and `/healthz/x` are not it."""
    return (
        scope["type"] == "http" and scope["method"] in SAFE_METHODS and scope["path"] == HEALTH_PATH
    )


@dataclass(frozen=True)
class Refusal:
    """A request the guard turns away: `status` with `{"detail": reason}` (and `login`, where to
    log in, when that would help), or, with `location`, a redirect there."""

    status: int
    reason: str
    headers: dict[str, str] = field(default_factory=dict)
    location: str | None = None
    login: str | None = None

    def response(self) -> Response:
        if self.location is not None:
            return RedirectResponse(self.location, status_code=self.status)
        body = {"detail": self.reason} | ({"login": self.login} if self.login else {})
        return JSONResponse(body, status_code=self.status, headers=self.headers)


def _json(status: int, reason: str, headers: dict[str, str] | None = None) -> Refusal:
    return Refusal(status, reason, headers or {})


_CROSS_ORIGIN = "cross-origin request refused: Origin is missing or not this service"


def _local(
    scope: Scope, headers: Headers, host: str, login: AuthSettings | None
) -> Admitted | Refusal:
    """A request from this machine: the v1 rules, or, with `login`, the rules for another machine
    unless it only reads."""
    reads = scope["type"] == "http" and scope["method"] in SAFE_METHODS
    if login is None:
        if scope["type"] == "http" and not reads:
            if not is_same_origin(headers.get("origin"), host):
                return _json(403, _CROSS_ORIGIN)
        return Admitted("local", FULL)
    if reads:
        if _signed_in(headers, login):
            grant = replace(FULL, who=login.login_name)
            return Admitted("cookie", grant, signed_in_here=True)
        return Admitted("local", FULL, login=True)
    answer = _remote(scope, headers, host, login)
    if isinstance(answer, Admitted):
        return answer._replace(signed_in_here=True)
    if answer.status == 401 and headers.get("authorization") is None:
        return _way_in(scope, headers, answer)
    return answer


def _way_in(scope: Scope, headers: Headers, refusal: Refusal) -> Refusal:
    """What a local request that acts without a credential gets: the login page for a plain form,
    and for anything else a 401 that says where it is."""
    plain_form = (
        scope["type"] == "http"
        and not scope["path"].startswith("/api/")
        and headers.get("hx-request") is None
        and "text/html" in headers.get("accept", "")
    )
    if plain_form:
        return Refusal(303, "login required", location=LOGIN_PATH)
    reason = (
        'login required on this machine too (server.loopback_actions = "login"): open the link '
        "that `vigil login-token` prints, or send Authorization: Bearer <full token>"
    )
    return replace(refusal, reason=reason, login=LOGIN_PATH)


def _wants_page(scope: Scope, headers: Headers) -> bool:
    """Whether an unauthenticated request is a browser loading a page (sent to the login page),
    rather than an API call or an htmx request (which get 401)."""
    return (
        scope["type"] == "http"
        and scope["method"] in SAFE_METHODS
        and not scope["path"].startswith("/api/")
        and headers.get("hx-request") is None
        and "text/html" in headers.get("accept", "")
    )


def _login_redirect(scope: Scope) -> Refusal:
    target = scope["path"]
    if scope.get("query_string"):
        target += "?" + scope["query_string"].decode("latin-1")
    return Refusal(303, "login required", location="/login?next=" + quote(target, safe=""))


def _signed_in(headers: Headers, auth: AuthSettings) -> bool:
    cookie = cookie_parser(headers.get("cookie", "")).get(SESSION_COOKIE)
    return auth.cookie_ok(cookie, time.time())


def _remote(scope: Scope, headers: Headers, host: str, auth: AuthSettings) -> Admitted | Refusal:
    """The rules for a request from another machine (or through a proxy)."""
    authorization = headers.get("authorization")
    if authorization is not None:
        credential = auth.bearer(authorization)
        if credential is not None:
            return Admitted("bearer", credential.grant)
        return _json(
            401,
            "invalid token in the Authorization header",
            {"WWW-Authenticate": 'Bearer realm="vigil", error="invalid_token"'},
        )
    signed_in = _signed_in(headers, auth)
    is_http = scope["type"] == "http"
    safe = is_http and scope["method"] in SAFE_METHODS
    public = is_http and (
        scope["path"] in PUBLIC_PATHS or (safe and scope["path"].startswith("/static/"))
    )
    if signed_in or public:
        # The browser sends the cookie on its own, so it is checked against cross-site requests.
        if not safe and not is_same_origin(headers.get("origin"), host):
            return _json(403, _CROSS_ORIGIN)
        if signed_in:
            return Admitted("cookie", replace(FULL, who=auth.login_name))
        return Admitted("public", FULL)
    if auth.can_log_in and _wants_page(scope, headers):
        return _login_redirect(scope)
    return _json(
        401,
        "authentication required: send Authorization: Bearer <token>, or log in at /login",
        {"WWW-Authenticate": 'Bearer realm="vigil"'},
    )


def _host_allowed(name: str | None, auth: AuthSettings) -> bool:
    return name is not None and (name in LOOPBACK_HOSTS or name in auth.allowed_hosts)


def _is_local(scope: Scope, headers: Headers, name: str) -> bool:
    """With remote access on: from a loopback address, to a loopback name, without proxy
    headers."""
    peer = peer_address(scope)
    return (
        peer is not None
        and is_loopback_address(peer)
        and name in LOOPBACK_HOSTS
        and not is_forwarded(headers)
    )


def needs_assertion(scope: Scope, auth: AuthSettings) -> bool:
    """Whether the request must carry a valid Cloudflare Access assertion: `[server.access]` is
    set, the `Host` is one vigil answers on (else it is refused anyway), the request is not
    local, and it may have come through a proxy: it carries a proxy header, or its peer is a
    loopback address (a tunnel on this machine), or the server gave no peer address. A health
    check (`is_health_check`) never needs one."""
    if auth.access is None or is_health_check(scope):
        return False
    headers = Headers(scope=scope)
    host = headers.get("host")
    name = host_name(host) if host is not None else None
    if name is None or not _host_allowed(name, auth) or _is_local(scope, headers, name):
        return False
    peer = peer_address(scope)
    return is_forwarded(headers) or peer is None or is_loopback_address(peer)


def _through_access(
    scope: Scope, headers: Headers, host: str, assertion: Grant | str | None
) -> Admitted | Refusal:
    """A request that needs an assertion: admitted on its grant, or refused (also when no
    assertion was checked)."""
    if not isinstance(assertion, Grant):
        reason = assertion if isinstance(assertion, str) else "the assertion was not checked"
        return _json(403, f"Cloudflare Access: {reason}")
    safe = scope["type"] == "http" and scope["method"] in SAFE_METHODS
    if assertion.browser and not safe and not is_same_origin(headers.get("origin"), host):
        return _json(403, _CROSS_ORIGIN)
    return Admitted("access", assertion)


def check_request(
    scope: Scope,
    auth: AuthSettings | None,
    assertion: Grant | str | None = None,
    loopback: AuthSettings | None = None,
) -> Admitted | Refusal:
    """How the request in `scope` is let in and with what grant, or why it is refused (the rules
    in this module's docstring). `assertion` is what `AccessVerifier.verify` made of the
    request's Access assertion: its grant, or why it was refused; None when it was not checked.
    It counts only when `needs_assertion`, and then nothing else does. `loopback` is what a local
    request that acts must satisfy (`server.loopback_actions = "login"`); None when it needs no
    login. Whether the grant covers the request is `authorize`'s part."""
    headers = Headers(scope=scope)
    host = headers.get("host")
    if auth is None:
        if host is None or not is_loopback_host(host):
            return _json(
                400, "invalid Host header: vigil only answers on 127.0.0.1, localhost or [::1]"
            )
        peer = peer_address(scope)
        # The server only listens on loopback here, so a peer that is not an IP address (a test
        # client) is local; a proxied or non-loopback one is not.
        if is_forwarded(headers) or (peer is not None and not is_loopback_address(peer)):
            return _json(
                403,
                "remote access is not enabled: set server.token_file or [[server.tokens]] "
                "(see the README)",
            )
        return _local(scope, headers, host, loopback)

    name = host_name(host) if host is not None else None
    if host is None or name is None or not _host_allowed(name, auth):
        return _json(
            400,
            "invalid Host header: vigil only answers on 127.0.0.1, localhost, [::1] "
            "and server.allowed_hosts",
        )
    if _is_local(scope, headers, name):
        return _local(scope, headers, host, loopback)
    if is_health_check(scope):
        return Admitted("public", FULL)
    if needs_assertion(scope, auth):
        return _through_access(scope, headers, host, assertion)
    return _remote(scope, headers, host, auth)


def _needs(scope: str) -> Refusal:
    return _json(403, f"needs scope {scope}")


def authorize(grant: Grant, method: str, path: str) -> Refusal | None:
    """None when `grant` covers `method` on `path`, else a 403 naming the scope needed:

    - `observe` covers no method but GET and HEAD, whatever the path, and those everywhere but
      under `/ingest/`.
    - Ingest (anything under `/ingest/`) is only ever `PUT /ingest/{name}/sessions`,
      `POST` to `heartbeat`, `events`, and `map` beside it, with a `push` grant bound
      to `name`; `full` does not cover it either.
    - `full` covers everything else.
    - `read` covers GET and HEAD under `/api/v1/` only, and not `/api/v1/map`, which has paths.
    - `push` covers nothing else.
    - GET and HEAD on `/healthz` need no grant, so any covers them.
    """
    if grant.scope == "observe" and method not in SAFE_METHODS:
        return _needs("full: observe may only read")
    if path.startswith(INGEST_PREFIX):
        name = path[len(INGEST_PREFIX) :].partition("/")[0]
        ingest = _INGEST.fullmatch(path)
        if (
            ingest is not None
            and method == _INGEST_METHODS[ingest[2]]
            and grant.scope == "push"
            and grant.machine == name
        ):
            return None
        return _needs(f"push for {name}" if name else "push")
    if grant.scope in ("full", "observe") or (method in SAFE_METHODS and path == HEALTH_PATH):
        return None
    api_read = method in SAFE_METHODS and path.startswith(API_PREFIX) and path != MAP_PATH
    if grant.scope == "read" and api_read:
        return None
    if grant.scope == "push" and api_read:
        return _needs("read")
    return _needs("full")


class LoopbackGuard:
    """ASGI middleware applying the rules above to every HTTP and WebSocket request, before any
    route sees it. `auth` is None unless remote access is configured, and `loopback` unless a local
    request needs a login to act (`vigil.web.auth`)."""

    def __init__(
        self,
        app: ASGIApp,
        auth: AuthSettings | None = None,
        loopback: AuthSettings | None = None,
    ) -> None:
        self.app = app
        self.auth = auth
        self.loopback = loopback

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        assertion: Grant | str | None = None
        if self.auth is not None and self.auth.access is not None:
            if needs_assertion(scope, self.auth):
                # Off the event loop when the keys must be fetched: loopback keeps being served.
                header = Headers(scope=scope).get(ASSERTION_HEADER)
                assertion = await self.auth.access.verify(header)
        admitted = check_request(scope, self.auth, assertion, self.loopback)
        if not isinstance(admitted, Refusal):
            # A WebSocket handshake is a GET.
            method = scope["method"] if scope["type"] == "http" else "GET"
            refusal = authorize(admitted.grant, method, scope["path"])
            if refusal is not None:
                admitted = refusal
        if isinstance(admitted, Refusal):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": admitted.reason})
                return
            await admitted.response()(scope, receive, send)
            return
        scope[ACCESS_KEY] = admitted.how
        scope[GRANT_KEY] = admitted.grant
        scope[DESK_KEY] = admitted.desk
        scope[LOGIN_KEY] = admitted.login
        reset = TERMINAL_ALLOWED.set(admitted.desk)
        try:
            await self.app(scope, receive, send)
        finally:
            TERMINAL_ALLOWED.reset(reset)
