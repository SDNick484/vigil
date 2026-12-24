"""Spike A, throwaway. Watch live Claude Code sessions and print normalized events as JSON lines.

Reads the registry, transcripts, and subagent meta files under the Claude home. Writes nothing there.
Events carry names, ids, counts, kinds, and times only.

    collector.py [--home DIR] [--project SUBSTR] [--once] [--poll SECONDS] [--sweep SECONDS]

Polls only: inotify delivers nothing on a 9p (/mnt/c) mount, see the spike report.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

KINDS = {
    "Read": "read", "NotebookRead": "read", "Edit": "edit", "Write": "edit", "NotebookEdit": "edit",
    "Bash": "execute", "BashOutput": "execute", "Grep": "search", "Glob": "search",
    "WebSearch": "search", "WebFetch": "fetch", "Agent": "agent", "Task": "agent",
    "Workflow": "agent",
}  # fmt: skip
KNOWN = set(
    "user assistant attachment system api-request api-request-blob api-request-shape api-request-route "
    "mode permission-mode last-prompt session-owner atis-latch worktree-state relocated cost-state "
    "ai-title custom-title agent-name queue-operation tools-used call-started data-flow-records pr-link "
    "bridge-session file-history-snapshot file-history-delta derived-from summary started result launched".split()
)
STATES = {"busy": "running", "idle": "idle", "shell": "idle", "waiting": "requires_action"}
WAITS = {"permission prompt": "permission", "input needed": "question"}


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Collector:
    def __init__(self, home: Path, project: str, machine: str = "devbox") -> None:
        self.home, self.project, self.machine = home, project, machine
        self.paths: dict[str, Path] = {}
        self.foreign: set[tuple[str, str]] = set()
        self.offsets: dict[str, int] = {}
        self.emitted: set[str] = set()
        self.reg: dict[str, dict] = {}
        self.metas: dict[str, bool] = {}
        self.version: dict[str, str] = {}
        self.open_tools: dict[str, dict[str, str]] = {}
        self.ended_turn: dict[str, bool] = {}
        self.drift: Counter[str] = Counter()
        self.bad_registry: Counter[str] = Counter()

    def emit(self, name, session, source, key, at=None, run=None, parent=None, **attrs):
        # `key` is the record's own identity. It never includes the path: a transcript moves when its
        # session enters a worktree.
        ident = f"{self.machine}|claude-code|{name}|{key}"
        eid = hashlib.sha256(ident.encode()).hexdigest()[:24]
        if eid in self.emitted:
            return
        self.emitted.add(eid)
        ev = {
            "id": eid, "name": name, "observed_at": at or iso(time.time()), "machine": self.machine,
            "harness": "claude-code", "harness_version": self.version.get(session), "session": session,
            "run": run or session, "parent_run": parent, "source": source, "semconv": "genai-0.1.0",
            "attrs": {k.replace("__", "."): v for k, v in attrs.items() if v is not None},
        }  # fmt: skip
        sys.stdout.write(json.dumps(ev) + "\n")
        sys.stdout.flush()

    # --- registry -------------------------------------------------------------------------------
    @staticmethod
    def alive(d: dict) -> bool:
        try:
            stat = Path(f"/proc/{d['pid']}/stat").read_text().rsplit(")", 1)[1].split()
        except OSError, IndexError, KeyError:
            return False
        return stat[19] == str(d.get("procStart"))

    def registry(self) -> None:
        folder = self.home / "sessions"
        now: dict[str, dict] = {}
        for n in os.listdir(folder):
            if not n.endswith(".json"):
                continue
            if n not in self.reg and not os.path.exists(f"/proc/{n[:-5]}"):
                continue  # stale file of a dead process: most of them, so skip the read
            try:
                d = json.loads((folder / n).read_bytes())
            except FileNotFoundError:
                continue
            except OSError, ValueError:  # torn read: keep the last good value until the next pass
                self.bad_registry[n] += 1
                if n in self.reg:
                    now[n] = self.reg[n]
                continue
            if self.project not in d.get("cwd", ""):
                continue
            if not self.alive(d):
                if n in self.reg:
                    d["_dead"] = True
                else:
                    continue
            now[n] = d
        for n, old in list(self.reg.items()):
            if n not in now or now[n].get("_dead") or now[n]["sessionId"] != old["sessionId"]:
                crash = n in now and now[n].get("_dead")
                self.emit(
                    "session.ended", old["sessionId"], "inferred" if crash else "registry",
                    f"{old['sessionId']}|{old['pid']}|{old['procStart']}|end",
                    vigil__end__reason="process_gone" if crash else "exit",
                )  # fmt: skip
                if crash:
                    now.pop(n)
        for n, d in now.items():
            sid, old = d["sessionId"], self.reg.get(n)
            self.version[sid] = d.get("version")
            base = f"{sid}|{d['pid']}|{d['procStart']}"
            if old is None or old["sessionId"] != sid:
                self.emit("session.started", sid, "registry", base + "|start", at=iso(d["startedAt"] / 1000))
                old = None
            key = (d.get("status"), d.get("waitingFor"), d.get("statusUpdatedAt"))
            if d.get("status") is None:
                continue
            if old is not None and (old.get("status"), old.get("waitingFor"), old.get("statusUpdatedAt")) == key:
                continue
            at = iso(d["statusUpdatedAt"] / 1000)
            k = f"{base}|{d.get('statusUpdatedAt')}|{d.get('status')}|{d.get('waitingFor')}"
            waiting = WAITS.get(d.get("waitingFor") or "")
            state = STATES.get(d["status"], "unknown")
            if d["status"] not in STATES:
                self.drift[f"status:{d['status']}"] += 1
            self.emit("session.state_changed", sid, "registry", k, at=at, vigil__state=state, vigil__waiting_on=waiting)
            was = WAITS.get((old or {}).get("waitingFor") or "")
            if was and old:
                pid = f"{base}|{old['statusUpdatedAt']}"
                self.emit("permission.resolved", sid, "registry", pid, at=at, vigil__permission__id=_short(pid),
                          vigil__permission__outcome="unknown")  # fmt: skip
            if waiting:
                pid = f"{base}|{d['statusUpdatedAt']}"
                names = set(self.open_tools.get(sid, {}).values())
                tool = names.pop() if len(names) == 1 else None
                self.emit("permission.requested", sid, "registry", pid, at=at, vigil__permission__id=_short(pid),
                          gen_ai__tool__name=tool, vigil__tool__kind=tool and KINDS.get(tool, "other"))  # fmt: skip
        self.reg = now

    # --- transcripts and meta files -------------------------------------------------------------
    def files(self):
        root = self.home / "projects"
        for d in os.listdir(root):
            if self.project not in d:
                continue
            for dp, _, fn in os.walk(root / d):
                for f in fn:
                    yield os.path.join(dp, f)

    def scan(self) -> None:
        for p in sorted(self.files(), key=lambda p: not p.endswith(".meta.json")):
            self.one(p)

    def live(self) -> None:
        """Read the transcript tree of each live session only."""
        root = self.home / "projects"
        for d in list(self.reg.values()):
            sid = d["sessionId"]
            path = self.paths.get(sid)
            if path is None or not path.exists():  # new, or moved by a worktree
                path = next(iter(root.glob(f"*/{sid}.jsonl")), None)
                if path is None:
                    continue
                self.paths[sid] = path
            for dp, _, fn in os.walk(path.with_suffix("") / "subagents"):
                for f in sorted(fn, key=lambda f: not f.endswith(".meta.json")):
                    self.one(os.path.join(dp, f))
            self.one(str(path))

    def one(self, p: str) -> None:
        parts = Path(p).parts
        base = parts[-1]
        if base.endswith(".meta.json") and "subagents" in parts:
            self.meta(p, parts[parts.index("subagents") - 1], base[len("agent-") : -len(".meta.json")])
        elif base.endswith(".jsonl") and base != "journal.jsonl":
            if "subagents" in parts:
                self.transcript(p, parts[parts.index("subagents") - 1], base[len("agent-") : -6])
            else:
                self.transcript(p, base[:-6], None)

    def meta(self, p, sid, agent) -> None:
        if self.metas.get(p):
            return
        try:
            m = json.loads(Path(p).read_bytes())
        except OSError, ValueError:
            return
        parent = m.get("parentAgentId") or sid
        self.emit("agent.started", sid, "meta", f"{sid}|{agent}|start", run=agent, parent=parent,
                  gen_ai__agent__name=m.get("agentType"), gen_ai__request__model=m.get("model"),
                  vigil__agent__depth=m.get("spawnDepth"))  # fmt: skip
        if m.get("finished"):
            self.emit("agent.finished", sid, "meta", f"{sid}|{agent}|end", run=agent, parent=parent)
        self.metas[p] = bool(m.get("finished"))

    def transcript(self, p, sid, agent) -> None:
        off = self.offsets.get(p, 0)
        try:
            if os.stat(p).st_size <= off:
                return
            with open(p, "rb") as fh:
                fh.seek(off)
                buf = fh.read()
        except OSError:
            return
        buf = buf[: buf.rfind(b"\n") + 1]  # a partial last line waits for the next pass
        for line in buf.splitlines(keepends=True):
            try:
                self.record(json.loads(line), sid, agent, off)
            except ValueError:
                self.drift["bad_json"] += 1
            off += len(line)
        self.offsets[p] = off

    def record(self, d, sid, agent, off) -> None:
        kind = d.get("type")
        if kind not in KNOWN:
            self.drift[f"record:{kind}"] += 1
        if kind not in ("user", "assistant", "system"):
            return
        self.version[sid] = d.get("version") or self.version.get(sid)
        # A fork copies its source's records, uuid and all. They belong to the source session.
        # Only copied assistant records say so, so copied tool results are matched by their call id.
        if d.get("requestSessionId") not in (None, sid):
            content = (d.get("message") or {}).get("content") or []
            self.foreign.update((sid, b["id"]) for b in content if isinstance(b, dict) and b.get("type") == "tool_use")
            return
        rid, at, run = d.get("uuid") or f"{sid}|{agent}|{off}", d.get("timestamp"), agent or sid
        m = d.get("message") if isinstance(d.get("message"), dict) else {}
        blocks = m.get("content") if isinstance(m.get("content"), list) else []
        ctx = dict(at=at, run=run)
        if kind == "system":
            if d.get("subtype") == "compact_boundary":
                self.emit("context.compacted", sid, "transcript", rid, **ctx)
            return
        for b in blocks:
            if b.get("type") == "tool_use":
                self.open_tools.setdefault(sid, {})[b["id"]] = b["name"]
                self.emit("tool.started", sid, "transcript", b["id"], **ctx, gen_ai__tool__name=b["name"],
                          gen_ai__tool__call__id=b["id"], vigil__tool__kind=KINDS.get(b["name"], "other"))  # fmt: skip
            elif b.get("type") == "tool_result" and (sid, b["tool_use_id"]) not in self.foreign:
                self.open_tools.get(sid, {}).pop(b["tool_use_id"], None)
                status = "cancelled" if d.get("toolDenialKind") else "failed" if b.get("is_error") else "completed"
                self.emit("tool.finished", sid, "transcript", b["tool_use_id"], **ctx,
                          gen_ai__tool__call__id=b["tool_use_id"], vigil__tool__status=status)  # fmt: skip
        u, mid = m.get("usage"), m.get("id")
        if kind == "assistant" and u and mid and m.get("model") != "<synthetic>":
            self.emit("usage.recorded", sid, "transcript", mid, **ctx, gen_ai__provider__name="anthropic",
                      **{"gen_ai.usage.input_tokens": u.get("input_tokens"),
                         "gen_ai.usage.output_tokens": u.get("output_tokens"),
                         "gen_ai.usage.cache_read.input_tokens": u.get("cache_read_input_tokens"),
                         "gen_ai.usage.cache_write.input_tokens": u.get("cache_creation_input_tokens")})  # fmt: skip
            if m.get("stop_reason") not in (None, "tool_use"):
                self.emit("turn.finished", sid, "transcript", mid, **ctx, gen_ai__response__model=m.get("model"),
                          gen_ai__response__finish_reasons=[m["stop_reason"]])  # fmt: skip


def _short(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--home", type=Path, default=Path(os.path.expanduser("~/.claude")).resolve())
    a.add_argument("--project", default="", help="only sessions whose cwd or folder contains this")
    a.add_argument("--once", action="store_true")
    a.add_argument("--poll", type=float, default=0.25, help="interval for live sessions")
    a.add_argument("--sweep", type=float, default=10.0, help="full transcript sweep interval")
    a.add_argument("--seconds", type=float, default=0)
    o = a.parse_args()
    c = Collector(o.home, o.project)
    c.scan()
    c.registry()
    passes: list[float] = []
    if not o.once:
        end = time.time() + o.seconds if o.seconds else float("inf")
        swept = 0.0
        while time.time() < end:
            began = time.monotonic()
            c.live()
            c.registry()
            if time.time() - swept > o.sweep:
                c.scan()
                swept = time.time()
            passes.append(time.monotonic() - began)
            time.sleep(max(0.0, o.poll - passes[-1]))
    if c.drift:
        for k, n in c.drift.items():
            kind = "unknown_record" if k.startswith("record:") else "missing_field"
            c.emit("adapter.drift", "", "transcript", k, vigil__drift__kind=kind, vigil__drift__name=k, vigil__drift__count=n)
    passes.sort()
    stats = {"torn_registry_reads": sum(c.bad_registry.values()), "cpu_s": round(time.process_time(), 2)}
    if passes:
        stats |= {"passes": len(passes), "pass_median_ms": round(passes[len(passes) // 2] * 1000, 1)}
    print(json.dumps(stats), file=sys.stderr)


if __name__ == "__main__":
    main()
