"""`vigil login-token [--port N]`: print a one-time link that logs a browser on this machine in, for
`server.loopback_actions = "login"` (`vigil.web.login_link`)."""

import argparse
import ipaddress
import sys
import time

from vigil.commands.serve import _port
from vigil.config import Config
from vigil.paths import data_dir


def loopback_host(bind: str) -> str | None:
    """The loopback address, as a URL's host, that a service listening on `bind` answers on."""
    address = ipaddress.ip_address(bind)
    if address.is_unspecified:
        return "127.0.0.1"
    if not address.is_loopback:
        return None
    return f"[{address}]" if address.version == 6 else str(address)


class LoginTokenCommand:
    name = "login-token"
    help = "Print a one-time link that logs a browser on this machine in."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--port",
            type=_port,
            metavar="N",
            help="the port `vigil serve` was given (default: config `port`)",
        )

    def run(self, args: argparse.Namespace, config: Config) -> int:
        if config.server.loopback_actions != "login":
            print(
                "vigil: no login is needed on this machine: `server.loopback_actions` is "
                '"open". Set it to "login" to require one.',
                file=sys.stderr,
            )
            return 2
        host = loopback_host(config.server.bind)
        if host is None:
            print(
                f"vigil: the service listens on {config.server.bind} only, where a browser logs in "
                "with a full token",
                file=sys.stderr,
            )
            return 2
        # Imported here: the web stack takes a noticeable time to import (`vigil.commands.serve`).
        from vigil.web.auth import AuthError
        from vigil.web.login_link import LIFETIME, LoginLinks

        try:
            code = LoginLinks(data_dir()).mint(time.time())
        except AuthError as error:
            print(f"vigil: {error}", file=sys.stderr)
            return 2
        port = args.port if args.port is not None else config.port
        print(f"http://{host}:{port}/login#code={code}")
        print(
            f"Open it in a browser on this machine within {LIFETIME // 60} minutes. "
            "It works once; do not share it.",
            file=sys.stderr,
        )
        return 0


COMMAND = LoginTokenCommand()
