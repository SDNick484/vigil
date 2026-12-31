"""`scripts/manual/probe_sandbox.py`, without a sandbox: it says so when none starts, and the part
that runs inside does reach things where nothing hides them. A probe that cannot fail would show
nothing."""

import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

MANUAL = Path(__file__).resolve().parent.parent / "scripts" / "manual"


def test_the_probe_says_that_no_sandbox_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    done = subprocess.run(
        [sys.executable, MANUAL / "probe_sandbox.py"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 1, done.stderr
    assert "bubblewrap  not found" in done.stdout
    assert "nothing to probe" in done.stdout and "emerge --ask" in done.stdout


def test_the_inside_part_reaches_what_nothing_hides(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "sentinel").write_text("text")
    name = f"vigil-probe-test-{tmp_path.name}-{id(tmp_path)}"
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as abstract,
    ):
        abstract.bind(f"\0{name}")
        abstract.listen()
        ask: dict[str, Any] = {
            "exists": {"there": str(home), "not there": str(tmp_path / "missing")},
            "read": {"file": str(home / "sentinel"), "none": str(tmp_path / "missing")},
            "write": {"new": str(tmp_path / "new" / "file"), "no folder": "/proc/x/y"},
            "open_to_write": {"file": str(home / "sentinel"), "none": str(tmp_path / "missing")},
            "home": str(home),
            "home_holds": [],
            "secret": "probe-secret",
            "loopback_port": server.getsockname()[1],
            "loopback6_port": None,
            "open_port": 1,
            "abstract": name,
            "addresses": [],
            "dns": "127.0.0.1",
            "internet": "name.invalid",
            "windows": None,
        }
        process = subprocess.Popen(
            [sys.executable, MANUAL / "probe_inside.py", json.dumps(ask)],
            stdout=subprocess.PIPE,
            text=True,
            env={"VIGIL_PROBE_SECRET": "probe-secret"},
        )
        abstract.settimeout(30)
        server.settimeout(30)
        # By 127.0.0.1, and by the address that answers DNS, which is the same one here.
        for listener in (server, server, abstract):
            peer, _ = listener.accept()
            with peer:
                peer.sendall(b"vigil-probe")
        out, _ = process.communicate(timeout=60)
    found = json.loads(out)
    assert found["exists"] == {"there": True, "not there": False}
    assert found["read"] == {"file": True, "none": False}
    assert found["write"] == {"new": True, "no folder": False}
    assert found["open_to_write"] == {"file": True, "none": False}
    assert (home / "sentinel").read_text() == "text"
    assert found["more_in_home"] and found["secret"] and found["abstract"]
    assert found["loopback"]["127.0.0.1"] and found["loopback"]["the address that answers DNS"]
    assert found["loopback"]["::1"] is None
    assert not found["internet"] and not found["everywhere"]


def test_the_inside_part_does_not_count_its_own_file_in_the_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    ask: dict[str, Any] = {
        "exists": {},
        "read": {},
        "write": {"the home folder": str(home / "written")},
        "open_to_write": {},
        "home": str(home),
        "home_holds": [],
        "secret": "probe-secret",
        "loopback_port": 1,
        "loopback6_port": None,
        "open_port": 1,
        "abstract": f"vigil-probe-test-none-{id(tmp_path)}",
        "addresses": [],
        "dns": "127.0.0.1",
        "internet": "name.invalid",
        "windows": None,
    }
    done = subprocess.run(
        [sys.executable, MANUAL / "probe_inside.py", json.dumps(ask)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={},
    )
    found = json.loads(done.stdout)
    assert found["write"] == {"the home folder": True}
    assert not found["more_in_home"]
