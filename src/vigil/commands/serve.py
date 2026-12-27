"""`vigil serve [--port N] [--host ADDRESS]`: run the web UI and JSON API, on 127.0.0.1 unless
remote access is configured (`server.bind` with `server.token_file`, `[[server.tokens]]` or
`[server.access]`; see `vigil.web.security`).

The port is bound first. uvicorn runs the application's startup before it binds, so a second
`vigil serve` would open the databases beside the running one, and only then give up."""

import argparse
import contextlib
import dataclasses
import errno
import logging
import socket
import sys

from vigil.config import Config

STOP_WITHIN = 3
"""Seconds that open requests get to finish when the service stops. A live page's stream
(`vigil.web.fleet`) ends by itself then; this is for what does not."""
STARTUP_FAILURE = 3
"""The exit status when the service could not start (its port is taken, say), as uvicorn's own."""
PROBED_HOSTS = ("127.0.0.1", "0.0.0.0")
"""The addresses whose holder `probe_health`, which asks 127.0.0.1, can tell about."""


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be from 1 to 65535")
    return port


def _address(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def listen(host: str, port: int) -> socket.socket:
    """A socket that listens on `host`:`port`, set up as `loop.create_server` sets up the one
    uvicorn would bind: `SO_REUSEADDR`, and IPv6 only for an IPv6 address. Raises OSError."""
    family, kind, proto, _, address = socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
    )[0]
    sock = socket.socket(family, kind, proto)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind(address)
        # At once, not when the server starts: Linux lets a second socket with SO_REUSEADDR
        # bind the same port while neither listens.
        sock.listen()
    except OSError:
        sock.close()
        raise
    return sock


def _cannot_listen(host: str, port: int, error: OSError) -> str:
    """Why `host`:`port` could not be bound, in one line."""
    reason = error.strerror or str(error)
    if error.errno == errno.EADDRINUSE:
        # Imported here: only this failure needs it.
        from vigil.setup import probe_health

        health = probe_health(port) if host in PROBED_HOSTS else None
        reason = "address already in use"  # the README's troubleshooting entry names this
        if health is not None and health.state == "vigil":
            reason += f": a vigil already runs there (version {health.version})"
        elif health is not None:
            reason += ", by something that does not answer as a vigil"
    return f"vigil: cannot listen on {_address(host, port)}: {reason}"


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
        from vigil.web.security import BindRefused, check_bind_address

        host = args.host if args.host is not None else config.server.bind
        port = args.port if args.port is not None else config.port
        try:
            check_bind_address(host, config.server)
        except BindRefused as refused:
            print(f"vigil: {refused}", file=sys.stderr)
            return 2
        # Before anything that opens a database, starts a thread or a task, or runs a program.
        try:
            listener = listen(host, port)
        except OSError as error:
            print(_cannot_listen(host, port, error), file=sys.stderr)
            return STARTUP_FAILURE
        with listener:
            return self._serve(config, host, port, listener)

    def _serve(self, config: Config, host: str, port: int, listener: socket.socket) -> int:
        # Imported here: the web stack takes a noticeable time to import, and every other command
        # would pay for it otherwise.
        import uvicorn

        from vigil.web import WebState
        from vigil.web.app import create_app
        from vigil.web.auth import AuthError
        from vigil.web.start_pages import drop_start_queries

        try:
            config = dataclasses.replace(
                config, server=dataclasses.replace(config.server, bind=host)
            )
            app = create_app(config)
        except AuthError as refused:
            print(f"vigil: {refused}", file=sys.stderr)
            return 2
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
            async def startup(self, sockets: list[socket.socket] | None = None) -> None:
                await super().startup(sockets=sockets)
                # uvicorn says this only for a socket that it bound itself.
                if self.started:
                    logging.getLogger("uvicorn.error").info(
                        "Uvicorn running on http://%s (Press CTRL+C to quit)", _address(host, port)
                    )

            async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
                # Before uvicorn waits for open requests, which it does before the application's
                # own shutdown. Not in `handle_exit`: a signal handler could interrupt this thread
                # while it holds a feed's lock.
                web.end_streams()
                await super().shutdown(sockets)

        server = Server(server_config)
        # The rest is what `uvicorn.run` does, which cannot be given a server.
        with contextlib.suppress(KeyboardInterrupt):
            server.run(sockets=[listener])
        if not server.started:
            return STARTUP_FAILURE
        return 0


COMMAND = ServeCommand()
