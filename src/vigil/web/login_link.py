"""The one-time login link for a browser on this machine (`vigil login-token`), which
`server.loopback_actions = "login"` needs.

The command and the service meet in a file in the data dir, not over HTTP: whatever listens on
vigil's port while vigil is down, a contained worker included, would get a credential that the
command sent there. The file (mode 0600) holds the code's SHA-256 and when it expires. A code is
random, works once, and for `LIFETIME` seconds; a new one replaces the one before.

The link carries the code in its fragment, `/login#code=...`, which a browser neither sends to a
server nor puts in `Referer`, so the code is in no request line and no log. The login page's script
takes it out of the address and posts it, with the page's `Origin`.
"""

import contextlib
import hmac
import os
import secrets
import threading
from pathlib import Path

from vigil.web.auth import AuthError, _digest, _read_private

LINK_FILE = "login-link"
"""The file's name, in the data dir."""

LIFETIME = 300
"""Seconds that a link works."""


class LoginLinks:
    """Makes and uses up the codes kept in `folder` (vigil's data dir)."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / LINK_FILE
        self._lock = threading.Lock()

    def mint(self, now: float) -> str:
        """A new code; the one before no longer works. Raises AuthError when it cannot be kept."""
        code = secrets.token_urlsafe(32)
        temporary = self.path.with_name(f".{LINK_FILE}.{secrets.token_hex(8)}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                with os.fdopen(os.open(temporary, flags, 0o600), "w") as handle:
                    handle.write(f"{int(now) + LIFETIME} {_digest(code).hex()}\n")
                os.replace(temporary, self.path)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    temporary.unlink()
        except OSError as error:
            raise AuthError(f"cannot write {self.path}: {error.strerror or error}") from error
        return code

    def redeem(self, code: str, now: float) -> bool:
        """Whether `code` is the current one and has not expired; it is used up either way. A
        wrong code leaves the current one as it is, so that nobody can void a link by guessing."""
        with self._lock:
            try:
                text = _read_private(self.path, "login link", os.O_NOFOLLOW, 256).decode("ascii")
            except AuthError, UnicodeDecodeError:
                return False
            expires, _, digest = text.strip().partition(" ")
            if not hmac.compare_digest(digest.encode(), _digest(code).hex().encode()):
                return False
            try:
                self.path.unlink()
            except OSError:
                return False  # it could be used again
        return expires.isdigit() and now < int(expires) <= now + LIFETIME
