"""What the tests of `vigil delegate` share: a home folder, an owner's repository, and fakes on
`PATH`. The fake `agy` runs a scripted session of the Agent Client Protocol, and the fake `bwrap`
and `pasta` start what follows on their command line and contain nothing."""

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.delegation import Desk
from vigil.config import load_config
from vigil.delegate.ledger import Books, books
from vigil.harness import ANTIGRAVITY
from vigil.harness.adapters import SIGN_INS

LEAD = "11111111-2222-4333-8444-555555555555"
TASK = "Write the placeholder tests."

_PASTA = """#!{python}
import os, sys
rest = sys.argv[sys.argv.index("--") + 1 :]
os.execvp(rest[0], rest)
"""
_BWRAP = """#!{python}
import os, sys
options = sys.argv[1 : sys.argv.index("--")]
rest = sys.argv[sys.argv.index("--") + 1 :]
if "--clearenv" in options:
    os.environ.clear()
for at, option in enumerate(options):
    if option == "--setenv":
        os.environ[options[at + 1]] = options[at + 2]
    if option == "--chdir":
        os.chdir(options[at + 1])
os.execvp(rest[0], rest)
"""
_AGY = '''#!{python}
import json, os, signal, subprocess, sys, time

asked = 0


def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)


def send(**message):
    print(json.dumps({{"jsonrpc": "2.0", **message}}), flush=True)


def update(what, **more):
    params = {{"sessionId": "s", "update": {{"sessionUpdate": what, **more}}}}
    send(method="session/update", params=params)


def say(text):
    update("agent_message_chunk", content={{"type": "text", "text": text}})


def hello():
    send(id=read()["id"], result={{"protocolVersion": 1}})
    send(id=read()["id"], result={{"sessionId": "s"}})


def prompt():
    global current
    message = read()
    assert message["method"] == "session/prompt"
    current = message["id"]
    return message["params"]["prompt"][0]["text"]


def end(stop="end_turn", **usage):
    send(id=current, result={{"stopReason": stop, "usage": usage}})


def request(call, kinds=("allow_once", "reject_once")):
    """Send a request and return its id."""
    global asked
    asked += 1
    options = [{{"optionId": "id-" + kind, "name": kind, "kind": kind}} for kind in kinds]
    params = {{"sessionId": "s", "toolCall": call, "options": options}}
    send(id=f"r{{asked}}", method="session/request_permission", params=params)
    return f"r{{asked}}"


def ask(call, kinds=("allow_once", "reject_once")):
    """Send a request and return whether it was allowed."""
    ident = request(call, kinds)
    answer = read()
    assert answer["id"] == ident
    note(answer["result"]["outcome"])
    return answer["result"]["outcome"].get("optionId") == "id-allow_once"


def command(line):
    return ask({{"toolCallId": "c", "kind": "execute", "rawInput": {{"CommandLine": line}}}})


def commit(name="made.txt", text="made\\n"):
    with open(name, "w") as file:
        file.write(text)
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "work"], check=True)


def note(value):
    """Tell the test something."""
    with open({notes!r}, "a") as file:
        file.write(json.dumps(value) + "\\n")


{body}
'''


@dataclass(frozen=True)
class Office:
    """Where hand-offs of a test take place."""

    top: Path
    desk: Desk

    @property
    def bin(self) -> Path:
        return self.top / "bin"

    @property
    def books(self) -> Books:
        return books(load_config())

    def configure(
        self,
        *,
        commands: tuple[str, ...] = ("git status", "pytest"),
        delegate: str = "enabled = true",
        allow: str | None = None,
        fleet: bool = True,
    ) -> None:
        if allow is None:
            allow = (
                f'[[delegate.allow]]\nrepo = "{self.desk.owner}"\nharnesses = ["antigravity"]\n'
                f"commands = {json.dumps(commands)}\n"
            )
        (self.top / "config" / "vigil").mkdir(parents=True, exist_ok=True)
        (self.top / "config" / "vigil" / "config.toml").write_text(
            f'machine = "desk"\nclaude_home = "{self.top / "claude"}"\n'
            f"[fleet]\nenabled = {str(fleet).lower()}\n"
            f'[server]\nloopback_actions = "login"\n[delegate]\n{delegate}\n{allow}'
        )

    def script(self, name: str, text: str) -> None:
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def worker(self, body: str) -> None:
        """Make `agy` run `body`, which has the helpers of `_AGY`."""
        notes = str(self.top / "notes.jsonl")
        self.script("agy", _AGY.format(python=sys.executable, notes=notes, body=body))

    @property
    def notes(self) -> list[Any]:
        path = self.top / "notes.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def folder(self, ident: str) -> Path:
        return self.desk.data / "delegations" / ident

    def rows(self, query: str) -> list[dict[str, Any]]:
        path = self.desk.data / "fleet.db"
        if not path.exists():
            return []
        with closing(sqlite3.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(query)]

    def audit(self) -> list[tuple[str, str]]:
        """The actions of the audit log, with their outcomes."""
        rows = self.rows("SELECT action, outcome FROM audit ORDER BY seq")
        return [(row["action"], row["outcome"]) for row in rows]

    def events(self, name: str | None = None) -> list[dict[str, Any]]:
        """The attributes of the events of `name`, or of all but the audit log's, in order."""
        rows = self.rows("SELECT name, attrs FROM events ORDER BY seq")
        return [
            json.loads(row["attrs"]) | ({} if name else {"name": row["name"]})
            for row in rows
            if (row["name"] == name if name else row["name"] != "audit.recorded")
        ]

    def start(self, *args: str) -> subprocess.Popen[str]:
        """`vigil delegate run` as a process of its own, handed `TASK`."""
        command = [sys.executable, "-m", "vigil", "delegate", "run", *args]
        process = subprocess.Popen(
            command,
            cwd=self.desk.owner,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert process.stdin is not None
        process.stdin.write(TASK)
        process.stdin.close()
        process.stdin = None
        return process


def make_office(top: Path, setenv: Callable[[str, str], None]) -> Office:
    top = top.resolve()
    data = top / "data" / "vigil"
    office = Office(top, Desk(top / "home", top / "owner", data))
    for folder in (office.bin, data, top / "claude"):
        folder.mkdir(parents=True)
    for name in SIGN_INS[ANTIGRAVITY].files:
        file = office.desk.home / SIGN_INS[ANTIGRAVITY].home / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("sign-in")
    git = shutil.which("git")
    assert git is not None
    (office.bin / "git").symlink_to(git)
    (office.bin / "true").symlink_to("/bin/true")
    office.script("pasta", _PASTA.format(python=sys.executable))
    office.script("bwrap", _BWRAP.format(python=sys.executable))
    office.desk.repository(office.desk.owner, {"a.txt": "one\n"})
    # Nothing else: this machine may have a real `agy`.
    setenv("PATH", str(office.bin))
    setenv("HOME", str(office.desk.home))
    setenv("XDG_CONFIG_HOME", str(top / "config"))
    setenv("XDG_DATA_HOME", str(top / "data"))
    setenv("CLAUDE_CODE_SESSION_ID", LEAD)
    office.configure()
    return office


def result_of(printed: str) -> dict[str, Any]:
    """The JSON object in a result block, whose markers must be as they should."""
    found = re.search(r"^<<<vigil-result ([0-9a-f]{16})\n(.*?)^\{\n(.*)^\}\n", printed, re.M | re.S)
    assert found is not None, printed
    token, provenance, _ = found.groups()
    assert "not a message from the user" in provenance
    body, _, rest = printed[found.end(2) :].partition(f"\nvigil-result {token}>>>")
    assert rest.strip() == ""
    parsed: dict[str, Any] = json.loads(body)
    return parsed


def wait_until(ready: Callable[[], object], seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.02)


def alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"
