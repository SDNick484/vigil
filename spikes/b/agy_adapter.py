"""Spike B prototype: observe Antigravity CLI conversations from files. Throwaway.

Prints one JSON event per line, with names from section 6 of the design. Never writes under the
harness home, takes a lock, or opens a SQLite file in place. Events never carry content.

  agy_adapter.py [--home DIR] [--only ID ...] [--state FILE] [--live] [--summaries]

--state keeps byte offsets between runs, so a second run reads only what was appended.
--live adds presence. --summaries adds waiting and idle from an in-memory image of
conversation_summaries.db. The design does not allow that source today, so it is off by default.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import struct
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

HARNESS = "antigravity"
VERIFIED = ("1.6.3", "1.6.4")
SEMCONV = "genai-0.1.0"
TYPES = {"USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "SYSTEM_MESSAGE", "CHECKPOINT"}
STATUSES = {"RUNNING", "DONE", "ERROR", "INVALID", "CANCELED"}
SOURCES = {"USER_EXPLICIT", "MODEL", "SYSTEM"}
REQUIRED = {"step_index", "source", "type", "status", "created_at"}
FIELDS = REQUIRED | {
    "content", "thinking", "tool_calls", "error", "model", "input_tokens", "output_tokens",
    "cache_read_tokens", "exit_code", "truncated_fields", "response_id",
}  # fmt: skip
KINDS = {
    "read_file": "read", "write_file": "edit", "edit_file": "edit", "run_command": "execute",
    "invoke_subagent": "agent", "ask_question": "other",
}  # fmt: skip
TOOL_STATUS = {"DONE": "completed", "ERROR": "failed", "INVALID": "failed", "CANCELED": "cancelled"}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")


def version() -> str:
    try:
        r = subprocess.run(["agy", "--version"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() or "unknown"
    except OSError, subprocess.TimeoutExpired:
        return "unknown"


class Adapter:
    def __init__(self, home: Path, machine: str, ver: str) -> None:
        self.home, self.machine, self.ver = home, machine, ver
        self.drift: Counter[tuple[str, str]] = Counter()
        self.links = self.read_links()

    # sources ------------------------------------------------------------------------------
    def sources(self) -> dict[str, Path]:
        found = self.home.glob("brain/*/.system_generated/logs/transcript.jsonl")
        return {p.parents[2].name: p for p in sorted(found)}

    def read_links(self) -> dict[str, dict]:
        """Child id to parent, from brain/<parent>/.system_generated/subagents/<child>.json."""
        links = {}
        for p in self.home.glob("brain/*/.system_generated/subagents/*.json"):
            try:
                d = json.loads(p.read_text())
                links[d["conversationId"]] = {
                    "parent": p.parents[2].name,
                    "name": d["subagentDescriptor"]["typeName"],
                    "step": d["spawnStepIndex"],
                }
            except OSError, ValueError, KeyError, TypeError:
                self.drift["missing_field", "subagent_link"] += 1
        return links

    def root(self, cid: str) -> tuple[str, int]:
        depth = 0
        while cid in self.links and depth < 20:
            cid, depth = self.links[cid]["parent"], depth + 1
        return cid, depth

    # envelope -----------------------------------------------------------------------------
    def event(self, name: str, cid: str, key: str, at: str, source: str, **attrs: object) -> dict:
        raw = "\0".join((self.machine, HARNESS, cid, name, key))
        ev = {
            "id": hashlib.sha256(raw.encode()).hexdigest()[:32],
            "name": name,
            "observed_at": at,
            "machine": self.machine,
            "harness": HARNESS,
            "harness_version": self.ver,
            "session": self.root(cid)[0],
            "run": cid,
            "parent_run": self.links[cid]["parent"] if cid in self.links else None,
            "source": source,
            "semconv": SEMCONV,
            "attrs": {k.replace("__", "."): v for k, v in attrs.items() if v is not None},
        }
        return ev

    # transcripts --------------------------------------------------------------------------
    def parse(self, cid: str, path: Path, prior: dict) -> tuple[list[dict], dict]:
        """Read complete lines after prior["offset"]. "calls" maps step index to tool name."""
        off, calls = prior.get("offset", 0), dict(prior.get("calls", {}))
        size, mtime = path.stat().st_size, path.stat().st_mtime
        if size < off:  # never seen in the spike, so start again: ids are stable
            off, calls = 0, {}
        with path.open("rb") as f:
            f.seek(off)
            data = f.read()
        data = data[: data.rfind(b"\n") + 1]
        rows = []
        for line in data.splitlines():
            try:
                row = json.loads(line)
                missing = REQUIRED - row.keys()
            except ValueError, AttributeError:
                self.drift["unknown_record", "not_json"] += 1
                continue
            for k in missing:
                self.drift["missing_field", k] += 1
            for k in row.keys() - FIELDS:
                self.drift["unknown_field", k] += 1
            for k, known in (("type", TYPES), ("status", STATUSES), ("source", SOURCES)):
                if k in row and row[k] not in known:
                    self.drift["unknown_record", f"{k}={str(row[k])[:40]}"] += 1
            if not missing:
                rows.append(row)
        out = []
        for i, row in enumerate(rows):
            # created_at is when the step STARTED, to the second. The row is appended when the
            # step ends, so the best end time is the next row's start, or the file's mtime.
            end = rows[i + 1]["created_at"] if i + 1 < len(rows) else iso(mtime)
            out += self.row_events(cid, row, max(end, row["created_at"]), calls)
        return out, {"offset": off + len(data), "calls": calls}

    def row_events(self, cid: str, row: dict, end: str, calls: dict) -> list[dict]:
        n, start = row["step_index"], row["created_at"]
        out = []
        if n == 0:
            if cid in self.links:
                link = self.links[cid]
                out.append(
                    self.event(
                        "agent.started", cid, "0", start, "meta",
                        gen_ai__agent__name=link["name"], vigil__agent__depth=self.root(cid)[1],
                    )
                )  # fmt: skip
            else:
                out.append(
                    self.event("session.started", cid, "0", start, "transcript",
                               vigil__session__origin="new")
                )  # fmt: skip
        if row["type"] == "PLANNER_RESPONSE":
            if "input_tokens" in row:
                out.append(
                    self.event(
                        "usage.recorded", cid, str(n), end, "transcript",
                        gen_ai__usage__input_tokens=row["input_tokens"],
                        gen_ai__usage__output_tokens=row.get("output_tokens"),
                        gen_ai__usage__cache_read__input_tokens=row.get("cache_read_tokens"),
                        gen_ai__response__model=row.get("model"),
                    )
                )  # fmt: skip
            tools = row.get("tool_calls") or []
            for k, call in enumerate(tools, 1):
                name = str(call.get("name", ""))[:80]
                calls[str(n + k)] = name  # results take the step indexes after the request
                out.append(
                    self.event(
                        "tool.started", cid, str(n + k), end, "transcript",
                        gen_ai__tool__name=name, gen_ai__tool__call__id=f"{cid}:{n + k}",
                        vigil__tool__kind=KINDS.get(name, "other"),
                    )
                )  # fmt: skip
            if not tools:  # a subagent or a background command can still wake the conversation
                out.append(
                    self.event("turn.finished", cid, str(n), end, "inferred",
                               gen_ai__response__model=row.get("model"))
                )  # fmt: skip
        elif str(n) in calls and row["status"] in TOOL_STATUS:
            # A RUNNING row is a command sent to the background. Its end is never written with
            # a link to this step, so tool.finished is left out.
            del calls[str(n)]
            out.append(
                self.event("tool.finished", cid, str(n), end, "transcript",
                           gen_ai__tool__call__id=f"{cid}:{n}",
                           vigil__tool__status=TOOL_STATUS[row["status"]])
            )  # fmt: skip
        return out

    # presence -----------------------------------------------------------------------------
    def live(self) -> dict[str, int] | None:
        """Conversation id to pid, for each lock file that a process holds. None: cannot tell."""
        try:
            held = {}
            for line in Path("/proc/locks").read_text().splitlines():
                f = line.split()
                if f[1] != "->" and f[1] == "POSIX" and f[3] == "WRITE":
                    held[f[5]] = int(f[4])
            out = {}
            for p in self.home.glob("presence/*.lock"):
                st = p.stat()
                key = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
                if key in held:
                    out[p.stem] = held[key]
            return out
        except OSError, IndexError, ValueError:
            return None

    def summaries(self) -> dict[str, dict] | None:
        try:
            con = sqlite3.connect(":memory:")
            con.deserialize(read_image(self.home / "conversation_summaries.db"))
            q = "select conversation_id, status, not_fully_idle, has_waiting_steps, step_count"
            rows = con.execute(q + " from conversation_summaries").fetchall()
            return {
                r[0]: dict(zip(("status", "busy", "waiting", "steps"), r[1:], strict=True))
                for r in rows
            }
        except OSError, sqlite3.Error, ValueError, struct.error:
            self.drift["missing_field", "conversation_summaries"] += 1
            return None

    def states(self, use_summaries: bool, waiting_tool: dict[str, str]) -> list[dict]:
        live, now = self.live(), iso(datetime.now(UTC).timestamp())
        summ = self.summaries() if use_summaries else None
        out = []
        for cid in self.sources():
            root = self.root(cid)[0]
            if live is None or root not in live:  # a child has no lock file, so ask its root
                continue
            state, wait, steps = "unknown", None, ""
            if summ and cid in summ:
                s = summ[cid]
                steps = s["steps"]
                if s["waiting"]:
                    state = "requires_action"
                    wait = "question" if waiting_tool.get(cid) == "ask_question" else "permission"
                elif s["status"] == "CASCADE_RUN_STATUS_RUNNING":
                    state = "running"
                elif s["status"] == "CASCADE_RUN_STATUS_IDLE":
                    state = "idle"
            out.append(
                self.event("session.state_changed", cid, f"{state}:{steps}", now, "registry",
                           vigil__state=state, vigil__waiting_on=wait)
            )  # fmt: skip
        return out

    def drift_events(self) -> list[dict]:
        now = iso(datetime.now(UTC).timestamp())
        return [
            self.event("adapter.drift", "-", f"{k}:{n}:{now}", now, "transcript",
                       vigil__drift__kind=k, vigil__drift__name=n, vigil__drift__count=c)
            for (k, n), c in sorted(self.drift.items())
        ]  # fmt: skip


def read_image(db: Path) -> bytes:
    """The database with its committed WAL frames applied, built in memory.

    Nothing is written to disk: the file holds titles and message text. WAL checksums are not
    checked, only salts, so a real adapter must add them.
    """
    wal = db.with_name(db.name + "-wal")

    def stamp() -> list:
        return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None for p in (db, wal)]

    for _ in range(5):
        before = stamp()
        img, log = bytearray(db.read_bytes()), wal.read_bytes() if wal.exists() else b""
        if stamp() == before:
            break
    else:
        raise ValueError("database kept changing")
    if len(log) >= 32:
        page, salt = struct.unpack(">I", log[8:12])[0], log[16:24]
        pending: dict[int, bytes] = {}
        for o in range(32, len(log) - page - 23, page + 24):
            no, commit = struct.unpack(">II", log[o : o + 8])
            if log[o + 8 : o + 16] != salt:
                break
            pending[no] = log[o + 24 : o + 24 + page]
            if commit:
                img = img[: commit * page].ljust(commit * page, b"\0")
                for k, v in pending.items():
                    if k <= commit:
                        img[(k - 1) * page : k * page] = v
                pending = {}
    img[18:20] = b"\x01\x01"  # an in-memory image cannot be in WAL mode
    return bytes(img)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", type=Path, default=Path.home() / ".gemini/antigravity-cli")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--state", type=Path)
    ap.add_argument("--machine", default="spike")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--summaries", action="store_true")
    a = ap.parse_args()
    ver = version()
    if ver not in VERIFIED:
        print(f"unverified version: {ver}", file=sys.stderr)
    ad = Adapter(a.home, a.machine, ver)
    state = json.loads(a.state.read_text()) if a.state and a.state.exists() else {}
    events: list[dict] = []
    for cid, path in ad.sources().items():
        if a.only and cid not in a.only:
            continue
        evs, state[cid] = ad.parse(cid, path, state.get(cid, {}))
        events += evs
    if a.live:
        waiting = {c: next(iter(s["calls"].values()), "") for c, s in state.items()}
        events += [e for e in ad.states(a.summaries, waiting) if not a.only or e["run"] in a.only]
    events += ad.drift_events()
    for e in events:
        print(json.dumps(e))
    if a.state:
        a.state.write_text(json.dumps(state))


if __name__ == "__main__":
    main()
