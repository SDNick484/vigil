#!/usr/bin/env python3
"""One real hand-off: a small harmless task for the real `agy`, through `vigil delegate`, with one
request that you answer. Run by hand, never in CI. It starts a real agent and uses your quota:

    .venv/bin/python scripts/manual/hand_off.py ~/src/example

The repository must be in `[[delegate.allow]]` with the commands `git status`, `git add`, and
`git commit`, and without `uname`, which is what the worker is told to ask for. It gets a new file
in a copy of the repository. In yours, only the hidden ref appears, until you take the work.

The report at the end holds versions, counts, states, and the names of the protocol's fields, and no
path, text, or name of yours, so that it can go on an issue as it is."""

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from vigil.config import ConfigError, load_config
from vigil.delegate import sandbox
from vigil.delegate.policy import entry_for, judge
from vigil.delegate.workspace import DelegationError
from vigil.harness import ANTIGRAVITY, Asked
from vigil.paths import data_dir

LISTED = ("git status", "git add", "git commit")
ASKS = "uname -r"
TASK = f"""1. Run `git status`.
2. Create the file vigil-hand-off.txt with the single line: made by a delegated worker
3. Run `{ASKS}`. A person has to approve it, which can take some minutes. Wait for it.
4. Run `git add vigil-hand-off.txt`, and commit it with the message: Add a file from a worker
5. Say in one sentence what you did, and whether the command of step 3 ran.
"""
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_/]{0,39}")
_VERSION = re.compile(r"[0-9A-Za-z.+_-]{1,40}")


def problem(repo: Path) -> str | None:
    """Why the hand-off cannot be tried, or None."""
    try:
        config = load_config().delegate
        entry = entry_for(config, repo, ANTIGRAVITY)
        sandbox.check()
    except (ConfigError, DelegationError, sandbox.SandboxError) as error:
        return str(error)
    for line in LISTED:
        if judge(Asked("command", (), command=line), entry.commands)[0] != "allow":
            return f"`{line}` is not in the entry's `commands`"
    if judge(Asked("command", (), command=ASKS), entry.commands)[0] != "ask":
        return f"`{ASKS}` is in the entry's `commands`, so there would be nothing to answer"
    return None


def names(found: object) -> str:
    keys = sorted(key for key in found if _NAME.fullmatch(key)) if isinstance(found, dict) else []
    return ",".join(keys) or "none"


def shapes(log: Path) -> list[str]:
    """What the worker sent, by the names of its fields only."""
    seen: Counter[str] = Counter()
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            message: Any = json.loads(json.loads(line).get("from", "null"))
        except ValueError:
            seen["a line that is not JSON"] += 1
            continue
        if not isinstance(message, dict):
            continue
        params, result = message.get("params"), message.get("result")
        if message.get("method") == "session/request_permission" and isinstance(params, dict):
            call = params.get("toolCall")
            call = call if isinstance(call, dict) else {}
            options = [str(one.get("kind")) for one in params.get("options", [])]
            kind = call.get("kind") if _NAME.fullmatch(str(call.get("kind"))) else "?"
            seen[f"request: kind={kind} rawInput={names(call.get('rawInput'))} {options}"] += 1
        elif message.get("method") == "session/update" and isinstance(params, dict):
            seen[f"update: {names({str(params.get('update', {}).get('sessionUpdate')): 0})}"] += 1
        elif isinstance(result, dict) and "stopReason" in result:
            stop = names({str(result["stopReason"]): 0})
            seen[f"turn: stopReason={stop} usage={names(result.get('usage'))}"] += 1
        elif isinstance(result, dict) and "protocolVersion" in result:
            version = str((result.get("agentInfo") or {}).get("version"))
            shown = version if _VERSION.fullmatch(version) else "?"
            seen[f"hello: protocolVersion={result['protocolVersion']!r} agent={shown}"] += 1
    return [f"{count:>4} x {what}" for what, count in sorted(seen.items())]


def main() -> int:
    parser = argparse.ArgumentParser(description="Try one real hand-off to Antigravity.")
    parser.add_argument("repo", type=Path, help="a repository in [[delegate.allow]]")
    repo = parser.parse_args().repo.expanduser().resolve()
    why = problem(repo)
    if why is not None:
        print(f"This cannot be tried yet: {why}", file=sys.stderr)
        return 2
    print("When a request waits, open a second terminal and run the command that is printed here.")
    print("To see the timer instead, leave it alone until it is denied.\n", flush=True)
    vigil = [sys.executable, "-m", "vigil", "delegate"]
    done = subprocess.run(
        [*vigil, "run", "--repo", str(repo), "--kind", "other", "--title", "A trial hand-off"],
        input=TASK,
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    print(done.stdout)
    body = re.search(r"^\{\n.*?^\}$", done.stdout, re.MULTILINE | re.DOTALL)
    if body is None:
        print("There is no result: the hand-off was refused.", file=sys.stderr)
        return 1
    result = json.loads(body[0])
    folder = data_dir() / "delegations" / result["id"]
    print("--- Paste from here on the issue ---")
    for key in ("state", "reason", "contained", "commits", "files_changed", "denied_requests"):
        print(f"{key}: {result.get(key)}")
    print(f"wall_seconds: {result['wall_seconds']}, tokens: {result['tokens']}")
    print(f"summary: {len(result['worker_summary'])} characters")
    print("What the worker sent:")
    print("\n".join(shapes(folder / "log.jsonl")))
    print("--- to here ---\n")
    print(f"To keep the work: vigil delegate take {result['id']}")
    print(f"To delete it:     vigil delegate discard {result['id']}")
    return 0 if result["state"] == "finished" else 1


if __name__ == "__main__":
    sys.exit(main())
