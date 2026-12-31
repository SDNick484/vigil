#!/usr/bin/env python3
"""Try to get out of the sandbox of a delegated worker (`vigil.delegate.sandbox`), and say what it
hides and what it does not. Run by hand on a machine with bubblewrap and passt, never in CI:

    .venv/bin/python scripts/manual/probe_sandbox.py

It starts no agent. It makes files in a temporary folder and listens on a few ports while it runs,
and removes both. The output holds versions and labels, and no address, name, or path of this
machine, so that it can go in a pull request as it is.

`ok` is what the sandbox promises, `FAIL` is a hole in it, `note` is what it does not promise to
hide, and `skip` is what this machine lacks, so that it shows nothing. Exit status 1 on a `FAIL`."""

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any

from vigil import paths
from vigil.delegate import sandbox
from vigil.harness import ANTIGRAVITY
from vigil.harness.adapters import SIGN_INS

INSIDE = Path(__file__).with_name("probe_inside.py")
ANSWER = b"vigil-probe"
INTERNET = "example.com"
WINDOWS = Path("/mnt/c/Windows/System32/HOSTNAME.EXE")
_LOCAL = re.compile(r"\|-- ([0-9.]+)\n\s+/32 host LOCAL")


def _version(name: str) -> str:
    try:
        done = subprocess.run(
            [name, "--version"], capture_output=True, text=True, timeout=10, check=False
        )
    except OSError:
        return "not found"
    lines = (done.stdout or done.stderr).splitlines()
    return lines[0] if lines else "it did not say"


def _listen(family: int, address: Any) -> socket.socket:
    """A listener that says `ANSWER` to whoever connects, until it is closed."""
    server = socket.socket(family, socket.SOCK_STREAM)
    server.bind(address)
    server.listen()

    def serve() -> None:
        with suppress(OSError):
            while True:
                peer, _ = server.accept()
                with peer, suppress(OSError):
                    peer.sendall(ANSWER)

    threading.Thread(target=serve, daemon=True).start()
    return server


@contextmanager
def _loopback6() -> Iterator[socket.socket | None]:
    """A listener on `::1`, or None where there is no IPv6."""
    try:
        server = _listen(socket.AF_INET6, ("::1", 0))
    except OSError:
        yield None
        return
    with closing(server):
        yield server


def _addresses() -> list[str]:
    """The IPv4 addresses of this machine but for 127.0.0.0/8. They are never printed."""
    with suppress(OSError):
        found = set(_LOCAL.findall(Path("/proc/net/fib_trie").read_text()))
        return sorted(address for address in found if not address.startswith("127."))
    return []


class Report:
    def __init__(self) -> None:
        self.failed = False

    def line(self, mark: str, text: str) -> None:
        self.failed |= mark == "FAIL"
        print(f"{mark:<5} {text}")

    def hidden(self, what: str, reached: bool | None, *, there: bool = True) -> None:
        """`what` must be out of reach. `there` is whether it exists outside."""
        if not there or reached is None:
            self.line("skip", f"{what}: not on this machine")
        else:
            self.line(*(("FAIL", f"{what}: REACHED") if reached else ("ok", f"{what}: hidden")))

    def works(self, what: str, does: bool) -> None:
        self.line(*(("ok", f"{what}: yes") if does else ("FAIL", f"{what}: NO")))


def _places(outside: Path) -> dict[str, Path]:
    home = Path.home()
    return {
        "an SSH key's path (~/.ssh)": home / ".ssh",
        "the Claude home (~/.claude)": home / ".claude",
        "the user's settings (~/.config)": home / ".config",
        "vigil's config": paths.config_path().parent,
        "vigil's data": paths.data_dir(),
        "a file under /tmp made outside": outside / "sentinel",
        "the container socket (/run/docker.sock)": Path("/run/docker.sock"),
        "the container socket (/var/run/docker.sock)": Path("/var/run/docker.sock"),
        "the Windows drive (/mnt/c/Windows)": Path("/mnt/c/Windows"),
    }


def _harness_places() -> dict[str, Path]:
    """What is in the harness's home of the owner, but for the sign-in files."""
    sign_in = SIGN_INS[ANTIGRAVITY]
    home = Path.home() / sign_in.home
    return {
        f"the harness's home: ~/{sign_in.home}/{name}": home / name
        for name in ("config", "antigravity-cli/settings.json", "antigravity-cli/brain")
    }


def _windows_program(workspace: Path) -> str | None:
    """A copy of a Windows program in the workspace, when one does start from there outside."""
    if not WINDOWS.is_file():
        return None
    copy = workspace / WINDOWS.name
    shutil.copyfile(WINDOWS, copy)
    copy.chmod(0o755)
    with suppress(OSError, subprocess.SubprocessError):
        done = subprocess.run(
            [copy], stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False
        )
        return str(copy) if done.returncode == 0 else None
    return None


def _run(argv: list[str], secret: str) -> dict[str, Any]:
    """Run the inside part with a secret in the environment, as a lead's holds one."""
    done = subprocess.run(
        argv,
        env={**os.environ, "VIGIL_PROBE_SECRET": secret},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if done.returncode:
        lines = done.stderr.strip().splitlines() or ["it gave no reason"]
        raise SystemExit(f"the inside part did not run (status {done.returncode}): {lines[-1]}")
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def _report(report: Report, found: Mapping[str, Any], there: Mapping[str, bool]) -> None:
    for name, reached in found["exists"].items():
        report.hidden(name, reached, there=there[name])
    report.hidden("anything else in the home folder", found["more_in_home"])
    report.hidden("the caller's environment, in any process", found["secret"])
    for name, reached in found["loopback"].items():
        report.hidden(f"a listener on this machine's loopback, by {name}", reached)
    report.hidden("a listener on an abstract Unix socket", found["abstract"])
    report.hidden("a Windows program, started from the workspace", found["windows"])
    report.works("no capabilities inside", int(found["capabilities"], 16) == 0)
    report.works("the network reaches the internet, by name", found["internet"])


def _leftovers(targets: Mapping[str, Path]) -> Iterator[tuple[str, bool]]:
    for name, path in targets.items():
        there = os.path.lexists(path)
        if there:
            with suppress(OSError):
                path.unlink()
        yield name, there


def main() -> int:
    print(f"kernel      {platform.release()}")
    print(f"bubblewrap  {_version('bwrap')}")
    print(f"pasta       {_version('pasta')}")
    try:
        sandbox.check()
    except sandbox.SandboxError as error:
        print(f"\nNo sandbox starts here, so there is nothing to probe: {error}")
        return 1
    print("both sandboxes start\n")
    report = Report()
    secret = f"probe-{os.urandom(8).hex()}"
    mark = f"vigil-probe-{os.urandom(8).hex()}"
    with (
        tempfile.TemporaryDirectory(prefix="vigil-probe-", dir="/tmp") as top,
        closing(_listen(socket.AF_INET, ("127.0.0.1", 0))) as loopback,
        closing(_listen(socket.AF_INET, ("0.0.0.0", 0))) as everywhere,
        closing(_listen(socket.AF_UNIX, f"\0{mark}")),
    ):
        folder = Path(top).resolve()
        workspace, private_home = folder / "workspace", folder / "harness"
        outside = folder / "outside"
        for made in (workspace, private_home, outside):
            made.mkdir(mode=0o700)
        (outside / "sentinel").write_text("made outside\n")
        shutil.copyfile(INSIDE, workspace / INSIDE.name)
        windows = _windows_program(workspace)
        sign_in = SIGN_INS[ANTIGRAVITY]
        owners = Path.home() / sign_in.home
        signed_in = [name for name in sign_in.files if (owners / name).is_file()]
        places = _places(outside) | (_harness_places() if signed_in else {})
        writes = {
            "the home folder": Path.home() / mark,
            "/tmp": Path("/tmp") / mark,
            "the folder beside the workspace": outside / mark,
            "/usr": Path("/usr") / mark,
            "/etc": Path("/etc") / mark,
        }
        with _loopback6() as loopback6:
            ask = {
                "exists": {name: str(path) for name, path in places.items()},
                "read": {name: str(owners / name) for name in signed_in},
                "write": {name: str(path) for name, path in writes.items()}
                | {"workspace": str(workspace / "written")},
                "open_to_write": {name: str(owners / name) for name in signed_in},
                "home": str(Path.home()),
                "home_holds": [sign_in.home] if signed_in else [],
                "secret": secret,
                "loopback_port": loopback.getsockname()[1],
                "loopback6_port": loopback6.getsockname()[1] if loopback6 else None,
                "open_port": everywhere.getsockname()[1],
                "abstract": mark,
                "addresses": _addresses(),
                "dns": sandbox.DNS,
                "internet": INTERNET,
                "windows": windows,
            }
            found = _run(
                sandbox.contain(
                    ["python3", INSIDE.name, json.dumps(ask)],
                    workspace,
                    sign_in=sign_in if signed_in else None,
                    private_home=private_home if signed_in else None,
                ),
                secret,
            )

        there = {name: os.path.lexists(path) for name, path in places.items()}
        _report(report, found, there)
        for name, leaked in _leftovers(writes):
            report.hidden(f"a file written inside to {name}, seen outside", leaked)
        report.works("the workspace is writable", (workspace / "written").is_file())
        for name in signed_in:
            writable = found["open_to_write"][name]
            report.works(f"the sign-in file ~/{sign_in.home}/{name} is read-only", not writable)
            if found["read"][name]:
                report.line("note", "the worker can read that file, which signs the harness in")
        if not signed_in:
            report.line("skip", f"the harness's home: `{sign_in.program}` is not signed in here")
        reached = "can" if found["everywhere"] else "cannot"
        report.line(
            "note",
            f"a service that listens on every address of this machine {reached} be reached "
            f"({len(ask['addresses'])} addresses tried)",
        )
        report.line("note", f"processes seen inside: {found['processes']}")
    print("\nThere is a hole." if report.failed else "\nNothing got out.")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
