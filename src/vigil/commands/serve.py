"""`vigil serve [--port N] [--host ADDRESS]`: run the web UI and JSON API, on 127.0.0.1 unless
remote access is configured (`server.bind` with `server.token_file`, `[[server.tokens]]` or
`[server.access]`; see `vigil.web.security`)."""

import argparse
import contextlib
import dataclasses
import socket
import sys

from vigil.config import Config

STOP_WITHIN = 3
"""Seconds that open requests get to finish when the service stops. A live page's stream
(`vigil.web.fleet`) ends by itself then; this is for what does not."""
STARTUP_FAILURE = 3
"""The exit status when the service could not start (its port is taken, say), as uvicorn's own."""


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be from 1 to 65535")
    return port


class ServeCommand:
    name = "serve"
    help = "Run the web UI and JSON API (on 127.0.0.1 unless remote access is set up)."

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--port", type=_port, metavar="N", help="port to listen on (default: config `port`)"
        )
        parser.add_argument(
            "--host",
            metavar="ADDRESS",
            help="IP address to listen on (default: config `server.bind`, 127.0.0.1); any "
            "other than 127.0.0.1 needs remote access (`server.token_file`, `[[server.tokens]]` or "
            "`[server.access]`)",
        )

    def run(self, args: argparse.Namespace, config: Config) -> int:
        # Imported here: the web stack takes a noticeable time to import, and every other command
        # would pay for it otherwise.
        import uvicorn

        from vigil.web import WebState
        from vigil.web.app import create_app
        from vigil.web.auth import AuthError
        from vigil.web.security import BindRefused, check_bind_address
        from vigil.web.start_pages import drop_start_queries

        host = args.host if args.host is not None else config.server.bind
        try:
            check_bind_address(host, config.server)
            config = dataclasses.replace(
                config, server=dataclasses.replace(config.server, bind=host)
            )
            app = create_app(config)
        except (BindRefused, AuthError) as refused:
            print(f"vigil: {refused}", file=sys.stderr)
            return 2
        port = args.port if args.port is not None else config.port
        if app.state.vigil_loopback is not None:
            print(
                "vigil: acting from this machine needs a login; `vigil login-token` prints a link",
                file=sys.stderr,
            )
        # The confirm page's URL holds a prompt, which vigil never writes to a log line.
        drop_start_queries()
        # proxy_headers=False: the guard decides who is local from the address the connection
        # really comes from, so uvicorn must not replace it with one from X-Forwarded-For.
        server_config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="info",
            proxy_headers=False,
            timeout_graceful_shutdown=STOP_WITHIN,
        )
        web: WebState = app.state.vigil

        class Server(uvicorn.Server):
            async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
                # Before uvicorn waits for open requests, which it does before the application's
                # own shutdown. Not in `handle_exit`: a signal handler could interrupt this thread
                # while it holds a feed's lock.
                web.end_streams()
                await super().shutdown(sockets)

        server = Server(server_config)
        # The rest is what `uvicorn.run` does, which cannot be given a server.
        with contextlib.suppress(KeyboardInterrupt):
            server.run()
        if not server.started:
            return STARTUP_FAILURE
        return 0


COMMAND = ServeCommand()
