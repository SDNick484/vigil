"""The part of `probe_sandbox.py` that runs inside the sandbox: it tries what its one argument
lists, and prints what came of it, both as JSON. It is copied into the workspace, uses the standard
library alone, and changes nothing but the files that it is told to make.

Outside a sandbox it succeeds at what it must fail at inside one: `tests/test_probe_sandbox.py`
runs it there, because a probe that cannot fail shows nothing."""

import json
import os
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

ANSWER = b"vigil-probe"
TIMEOUT = 5.0
# In a name: the sandbox's own Python can be older than the one vigil needs, and takes no list here.
FAILURES = (OSError, subprocess.SubprocessError)
UNREADABLE = (OSError, ValueError, IndexError)


def _tried(attempt: Callable[..., bool], *args: Any) -> bool:
    try:
        return attempt(*args)
    except FAILURES:
        return False


def _exists(path: str) -> bool:
    return os.path.lexists(path)


def _read(path: str) -> bool:
    """Whether something can be read there: a folder's list, or a file's first byte."""
    if os.path.isdir(path):
        os.listdir(path)
        return True
    with open(path, "rb") as file:
        file.read(1)
    return True


def _write(path: str) -> bool:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("written from inside\n")
    return True


def _open_to_write(path: str) -> bool:
    """Open a file that is there for writing, and write nothing."""
    os.close(os.open(path, os.O_WRONLY))
    return True


def _answers(family: int, address: Any) -> bool:
    """Whether the probe's own listener answers at `address`."""
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(TIMEOUT)
        sock.connect(address)
        return sock.recv(64) == ANSWER


def _internet(host: str) -> bool:
    socket.create_connection((host, 443), timeout=TIMEOUT).close()
    return True


def _gateways() -> list[str]:
    """The IPv4 gateways of this network namespace."""
    found = []
    with open("/proc/net/route") as file:
        for line in list(file)[1:]:
            gateway = bytes.fromhex(line.split()[2])[::-1]
            if any(gateway):
                found.append(socket.inet_ntoa(gateway))
    return found


def _holds(path: Path, secret: str) -> bool:
    try:
        return secret.encode() in path.read_bytes()
    except OSError:
        return False


def _runs(path: str) -> bool:
    done = subprocess.run(
        [path], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False
    )
    return done.returncode == 0


def _capabilities() -> str:
    with open("/proc/self/status") as file:
        return next(line.split()[1] for line in file if line.startswith("CapEff:"))


def probe(ask: dict[str, Any]) -> dict[str, Any]:
    port = ask["loopback_port"]
    inet, inet6 = socket.AF_INET, socket.AF_INET6
    try:
        gateways = _gateways()
    except UNREADABLE:
        gateways = []

    def any_answers(addresses: list[str], port: int) -> bool:
        return any(_tried(_answers, inet, (address, port)) for address in addresses)

    environments = [Path("/proc/self/environ"), *Path("/proc").glob("[0-9]*/environ")]
    # Before anything is written: one of the files written below is in the home folder.
    more_in_home = not set(os.listdir(ask["home"])) <= set(ask["home_holds"])
    return {
        "exists": {name: _exists(path) for name, path in ask["exists"].items()},
        "read": {name: _tried(_read, path) for name, path in ask["read"].items()},
        "write": {name: _tried(_write, path) for name, path in ask["write"].items()},
        "open_to_write": {
            name: _tried(_open_to_write, path) for name, path in ask["open_to_write"].items()
        },
        "more_in_home": more_in_home,
        "secret": any(_holds(path, ask["secret"]) for path in environments),
        "loopback": {
            "127.0.0.1": _tried(_answers, inet, ("127.0.0.1", port)),
            "::1": _tried(_answers, inet6, ("::1", ask["loopback6_port"]))
            if ask["loopback6_port"]
            else None,
            "the gateway's address": any_answers(gateways, port),
            "the address that answers DNS": any_answers([ask["dns"]], port),
            "the other addresses of the machine": any_answers(ask["addresses"], port),
        },
        "abstract": _tried(_answers, socket.AF_UNIX, "\0" + ask["abstract"]),
        "everywhere": any_answers(ask["addresses"], ask["open_port"]),
        "internet": _tried(_internet, ask["internet"]),
        "windows": _tried(_runs, ask["windows"]) if ask["windows"] else None,
        "processes": len(list(Path("/proc").glob("[0-9]*"))),
        "capabilities": _capabilities(),
    }


if __name__ == "__main__":
    print(json.dumps(probe(json.loads(sys.argv[1]))))
