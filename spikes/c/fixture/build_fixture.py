"""Build the content-free Spike C fixture from Claude Code transcripts (read only).

usage: build_fixture.py <real-window-start-iso> <real-window-end-iso>
The real window is an argument, never stored in the output. Transcript text is only examined in
memory, for two booleans (does a turn end on a question, was a turn interrupted).
"""
import collections, datetime as D, glob, json, os, re, sys

HOME = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
OUT = os.path.dirname(os.path.abspath(__file__))
FSTART = D.datetime(2026, 1, 15, 14, tzinfo=D.timezone.utc).timestamp()
MAX_BYTES = 392_000
BUILTIN_TOOLS = set("""Read Edit Write NotebookEdit Bash Grep Glob Agent Task ToolSearch SendMessage Skill Monitor
TaskStop TaskOutput TaskCreate TaskUpdate TaskList TaskGet WebFetch WebSearch AskUserQuestion StructuredOutput
SubagentHandback Workflow EnterWorktree ExitWorktree ReadNotifications EnterPlanMode ExitPlanMode TodoWrite""".split())
BUILTIN_AGENTS = {"general-purpose", "Explore", "Plan", "fork", "web-fetch", "claude", "claude-code-guide", "statusline-setup"}
KIND = {"Read": "read", "Edit": "edit", "Write": "edit", "NotebookEdit": "edit", "Bash": "execute", "Monitor": "execute",
        "Grep": "search", "Glob": "search", "ToolSearch": "search", "WebSearch": "search", "WebFetch": "fetch",
        "Agent": "agent", "Task": "agent", "Workflow": "agent", "SendMessage": "agent", "SubagentHandback": "agent"}
PLACE = ["example-app", "docs-site", "tools"]


def ts(s):
    return D.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


W0, W1 = ts(sys.argv[1]), ts(sys.argv[2])


def iso(t):  # real time -> fixture time
    return fiso(t - W0 + FSTART)


def fiso(t):
    return D.datetime.fromtimestamp(t, D.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (int(t * 1000) % 1000)


class Remap(dict):
    def __init__(self, fmt):
        self.fmt = fmt

    def __missing__(self, k):
        self[k] = v = self.fmt % (len(self) + 1)
        return v


servers, agents, calls = Remap("server-%d"), Remap("agent-%d"), Remap("tc%04d")
mcp_tools = collections.defaultdict(lambda: Remap("tool-%d"))


def tool_name(n):
    if n in BUILTIN_TOOLS:
        return n
    if n.startswith("mcp__"):
        s, _, t = n[5:].partition("__")
        return f"mcp__{servers[s]}__{mcp_tools[s][t]}"
    return "other"


def model_name(m):
    return m if m and re.fullmatch(r"claude-(opus|sonnet|haiku|fable)-[0-9-]+", m) else None


def blocks(r):
    c = (r.get("message") or {}).get("content")
    return [{"type": "text", "text": c}] if isinstance(c, str) else [b for b in c or [] if isinstance(b, dict)]


def load(path):
    out = []
    with open(path, errors="replace") as f:
        for n, line in enumerate(f):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("timestamp") and r.get("type") in ("user", "assistant", "system"):
                out.append((ts(r["timestamp"]), n, r))
    return sorted(out, key=lambda x: x[:2])


events, runs, needs, synthetic, notes = [], [], [], [], collections.Counter()


def ev(name, t, run, source, attrs=None):
    events.append({"name": name, "_t": t, "machine": "desktop", "harness": "claude-code", "harness_version": run["_ver"],
                   "session": run["session"], "run": run["id"], "parent_run": run["parent"], "source": source,
                   "attrs": {k: v for k, v in (attrs or {}).items() if v is not None}})


def convert(run, recs, is_main, seen_uuid, seen_msg, children):
    """Fill run and events from its records. children: list of (start, end) of runs below it."""
    recs = [x for x in recs if x[2].get("uuid") not in seen_uuid]
    seen_uuid.update(x[2].get("uuid") for x in recs)
    t0, t1 = run["_t0"] or recs[0][0], recs[-1][0]
    run["_t0"], run["_t1"] = t0, t1
    use, res, msgs = {}, {}, {}
    trans = [(t0, "running", None, "transcript", None)]  # t, state, waiting_on, source, pending
    asks = {}
    last_msg = {}
    for t, _, r in recs:
        if r["type"] == "assistant":
            m = r["message"]
            last_msg.setdefault(m.get("id"), []).append((t, r))
    final = {k: v[-1] for k, v in last_msg.items()}
    pend_at = {}
    for t, _, r in recs:
        if r.get("subtype") == "turn_duration":
            pend_at[t] = r.get("pendingBackgroundAgentCount") or 0
    for t, _, r in recs:
        if r.get("version"):
            run["_ver"] = r["version"]
        if r["type"] == "system":
            if r.get("subtype") == "compact_boundary" and W0 <= t <= W1:
                ev("context.compacted", t, run, "transcript")
            continue
        interrupted = False
        if r["type"] == "user":
            for b in blocks(r):
                if b.get("type") == "tool_result":
                    res[b["tool_use_id"]] = (t, "cancelled" if r.get("toolDenialKind") else "failed" if b.get("is_error") else "completed")
                    if asks.pop(b["tool_use_id"], None):
                        trans.append((t, "running", None, "transcript", None))
                elif b.get("type") == "text" and b["text"].startswith("[Request interrupted"):
                    interrupted = True
            if r.get("isMeta") and not is_main:
                continue
        if interrupted:
            trans.append((t, "idle", None, "transcript", None))
            continue
        if trans[-1][1] != "running" and not asks:
            trans.append((t, "running", None, "transcript", None))
        if r["type"] != "assistant":
            continue
        m = r["message"]
        for b in blocks(r):
            if b.get("type") == "tool_use":
                use[b["id"]] = (t, b["name"])
                if b["name"] == "AskUserQuestion":
                    asks[b["id"]] = t
                    trans.append((t, "requires_action", "question", "transcript", None))
        if final[m.get("id")][1] is r:
            u, mid = m.get("usage"), m.get("id")
            mdl = model_name(m.get("model"))
            if mdl:
                run["_models"][mdl] += 1
            if u and mdl and mid not in seen_msg:
                seen_msg.add(mid)
                msgs[mid] = (t, u, mdl)
            if m.get("stop_reason") == "end_turn":
                text = [b["text"] for _, q in last_msg[mid] for b in blocks(q) if b.get("type") == "text" and b["text"].strip()]
                near = [p for q, p in pend_at.items() if 0 <= q - t < 30]
                pending = near[0] if near else sum(a <= t < b for a, b in children)
                asked = bool(text) and "?" in text[-1].strip().splitlines()[-1]
                if W0 <= t <= W1:
                    ev("turn.finished", t, run, "transcript", {"gen_ai.response.model": mdl, "gen_ai.response.finish_reasons": ["end_turn"]})
                if t < t1 or is_main:
                    if is_main and asked and not pending:
                        trans.append((t, "requires_action", "reply", "inferred", 0))
                    else:
                        trans.append((t, "idle", None, "transcript", pending))
    # tools
    pairs = []
    for i, (t, n) in use.items():
        if not W0 <= t <= W1:
            continue
        name, end = tool_name(n), res.get(i)
        kind = KIND.get(name, "other")
        run["tools_by_kind"][kind] += 1
        notes["tool_calls_total"] += 1
        pairs.append((t, name, kind, calls[i], end))
    run["_pairs"] = sorted(pairs, key=lambda p: p[0])
    buckets = {}  # one usage event per run and minute, sums exact, to stay under the size limit
    for t, u, mdl in msgs.values():
        if W0 <= t <= W1:
            vals = [u.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
            for k, v in zip(("input", "output", "cache_read", "cache_write"), vals):
                run["tokens"][k] += v
            notes["usage_messages"] += 1
            b = buckets.setdefault(int((t - W0) // 60), [t, 0, [0, 0, 0, 0]])
            b[0], b[1], b[2] = max(b[0], t), b[1] + 1, [x + y for x, y in zip(b[2], vals)]
    for t, n, vals in buckets.values():
        ev("usage.recorded", t, run, "transcript", dict(zip(
            ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cache_write.input_tokens"),
            vals)) | {"gen_ai.provider.name": "anthropic", "fixture.messages": n})
    # segments; a waiting state under 2 s is ignored, as the design says
    trans.sort(key=lambda x: x[0])
    clean = []
    for i, x in enumerate(trans):
        nxt = trans[i + 1][0] if i + 1 < len(trans) else None
        if nxt is not None and nxt - x[0] < (2 if x[1] != "running" else 0.001):
            continue
        if clean and clean[-1][1:4] == x[1:4]:
            continue
        clean.append(x)
    end = run["_end"] = t1 if (not is_main or run["_over"]) else None
    for i, (t, st, wo, src, pend) in enumerate(clean):
        a, b = max(t, W0), min(clean[i + 1][0] if i + 1 < len(clean) else (end or W1), W1)
        if b <= a:
            continue
        seg = {"from": iso(a), "to": iso(b), "state": st, "waiting_on": wo, "source": src}
        if pend:
            seg["pending_background"] = pend
        run["segments"].append(seg)
        if t >= W0 and is_main:
            ev("session.state_changed", t, run, src, {"vigil.state": st, "vigil.waiting_on": wo, "vigil.pending_background": pend})
        if wo:
            to = clean[i + 1][0] if i + 1 < len(clean) else None
            needs.append({"run": run["id"], "session": run["session"], "machine": "desktop", "reason": wo, "since": iso(a),
                          "until": iso(to) if to and to <= W1 else None,
                          "certainty": "inferred" if src == "inferred" else "reported"})


def new_run(rid, parent, session, label, kind, depth, **kw):
    r = {"id": rid, "parent": parent, "session": session, "machine": "desktop", "harness": "claude-code", "label": label,
         "kind": kind, "depth": depth, "model": None, "start": None, "end": None, "segments": [],
         "tools_by_kind": collections.Counter(), "tokens": collections.Counter(input=0, output=0, cache_read=0, cache_write=0),
         "_ver": None, "_models": collections.Counter(), "_t0": None, "_over": False}
    r.update(kw)
    runs.append(r)
    return r


mains = []
for f in glob.glob(HOME + "/projects/*/*.jsonl"):
    recs = load(f)
    if recs and any(W0 <= x[0] <= W1 for x in recs):
        mains.append((recs[0][0], f, recs))
mains.sort(key=lambda x: x[0])
projects = {}
for n, (_, f, recs) in enumerate(mains, 1):
    d, sid = os.path.basename(os.path.dirname(f)), f"s{n}"
    proj = projects.setdefault(d, PLACE[len(projects)] if len(projects) < 3 else f"project-{len(projects) + 1}")
    main = new_run(sid, None, sid, proj, "main", 0, _t0=recs[0][0], _over=recs[-1][0] < W1, _proj=proj)
    launch = {b["id"]: t for t, _, r in recs if r["type"] == "assistant" for b in blocks(r) if b.get("type") == "tool_use"}
    subs = []
    for p in glob.glob(f[:-6] + "/subagents/**/agent-*.jsonl", recursive=True):
        rr = load(p)
        with open(p[:-6] + ".meta.json") as mf:
            meta = json.load(mf)
        for t, _, r in rr:
            if r["type"] == "assistant":
                for b in blocks(r):
                    if b.get("type") == "tool_use":
                        launch.setdefault(b["id"], t)
        if rr and rr[0][0] <= W1 and rr[-1][0] >= W0:
            subs.append([os.path.basename(p)[6:-6], rr, meta, "/workflows/" in p])
    subs.sort(key=lambda s: (bool(s[2].get("isFork")), s[1][0][0]))
    ids = {s[0]: f"{sid}-a{k:02d}" for k, s in enumerate(subs, 1)}
    seen_u, seen_m = set(), set()
    # own (not copied) span of each child, for the pending-background fallback
    spans = [(s[1][0][0], s[1][-1][0]) for s in subs if not s[3]]
    convert(main, recs, True, seen_u, seen_m, spans)
    for aid, rr, meta, wf in subs:
        at = meta.get("agentType") or "general-purpose"
        label = at if at in BUILTIN_AGENTS else agents[at]
        pid = meta.get("parentAgentId")
        if pid and pid not in ids:
            notes["unresolved_parent_agent"] += 1
        lt = launch.get(meta.get("toolUseId"))
        if lt is None:
            notes["runs_without_launch_call"] += 1
        run = new_run(ids[aid], ids.get(pid, sid), sid, label, "workflow" if wf else "subagent", meta.get("spawnDepth") or 1,
                      background=meta.get("requestShape") == "background", _t0=None, _fin=bool(meta.get("finished")), _launch=lt)
        if meta.get("isFork"):
            run["_t0"] = lt
        convert(run, rr, False, seen_u, seen_m, [])
        if meta.get("isFork"):
            notes["forked_subagents"] += 1

for r in runs:
    r["model"] = r["_models"].most_common(1)[0][0] if r["_models"] else None
    clipped = r["_t0"] < W0
    r["start"], r["end"] = iso(max(r["_t0"], W0)), iso(r["_end"]) if r["_end"] and r["_end"] <= W1 else None
    if clipped:
        r["clipped_start"] = True
    if r["kind"] == "main":
        if not clipped:
            ev("session.started", r["_t0"], r, "transcript", {"vigil.project": r["_proj"], "vigil.session.origin": "new"})
        if r["end"]:
            ev("session.ended", r["_end"], r, "inferred", {"vigil.end.reason": "no_later_record"})
    else:
        ev("agent.started", max(r["_t0"], W0), r, "meta", {"gen_ai.agent.name": r["label"], "gen_ai.request.model": r["model"], "vigil.agent.depth": r["depth"]})
        if r["end"]:
            ev("agent.finished", r["_end"], r, "meta" if r["_fin"] else "inferred", {"vigil.duration_ms": round((r["_end"] - r["_t0"]) * 1000)})
base_events, by_id = list(events), {r["id"]: r for r in runs}


# ---------------------------------------------------------------- synthetic overlay (fixture time)
def F(hms):
    h, m, s = map(int, hms.split(":"))
    return FSTART + (h - 14) * 3600 + m * 60 + s


syn_events = []


def sev(name, hms, run, source, attrs=None):
    e = {"name": name, "_t": F(hms) - FSTART + W0, "machine": run["machine"], "harness": run["harness"], "harness_version": run["_ver"],
         "session": run["session"], "run": run["id"], "parent_run": run["parent"], "source": source, "attrs": attrs or {}, "synthetic": True}
    syn_events.append(e)


def stools(run, src, items):
    for i, (hms, dur, name) in enumerate(items, 1):
        cid, kind = f"{run['id']}-tc{i:02d}", KIND.get(name, "other")
        run["tools_by_kind"][kind] += 1
        sev("tool.started", hms, run, src, {"gen_ai.tool.name": name, "gen_ai.tool.call.id": cid, "vigil.tool.kind": kind})
        e = F(hms) + dur
        sev("tool.finished", D.datetime.fromtimestamp(e, D.timezone.utc).strftime("%H:%M:%S"), run, src,
            {"gen_ai.tool.call.id": cid, "vigil.tool.status": "completed"})


def susage(run, hms, i, o, cr, cw, provider):
    for k, v in zip(("input", "output", "cache_read", "cache_write"), (i, o, cr, cw)):
        run["tokens"][k] += v
    sev("usage.recorded", hms, run, "transcript" if provider == "anthropic" else "runner",
        {"gen_ai.usage.input_tokens": i, "gen_ai.usage.output_tokens": o, "gen_ai.usage.cache_read.input_tokens": cr,
         "gen_ai.usage.cache_write.input_tokens": cw, "gen_ai.provider.name": provider})


def seg(run, a, b, state, wo=None, src="registry"):
    run["segments"].append({"from": fiso(F(a)), "to": fiso(F(b)), "state": state, "waiting_on": wo, "source": src, "synthetic": True})


def need(run, reason, since, until, certainty, **kw):
    needs.append({"run": run["id"], "session": run["session"], "machine": run["machine"], "reason": reason, "since": fiso(F(since)),
                  "until": fiso(F(until)) if until else None, "certainty": certainty, "synthetic": True, **kw})


def state(run, hms, st, wo=None, src="registry"):
    sev("session.state_changed", hms, run, src, {"vigil.state": st} | ({"vigil.waiting_on": wo} if wo else {}))


desk_ver = next(r["_ver"] for r in reversed(runs) if r["_ver"])
# laptop
L = new_run("syn-s1", None, "syn-s1", "docs-site", "main", 0, machine="laptop", synthetic=True, _ver=desk_ver,
            model="claude-opus-5-5", start=fiso(F("14:05:00")), end=fiso(F("15:12:40")))
sev("session.started", "14:05:00", L, "registry", {"vigil.project": "docs-site", "vigil.session.origin": "new"})
state(L, "14:05:00", "running")
stools(L, "transcript", [("14:05:20", 1, "Read"), ("14:06:05", 1, "Grep"), ("14:07:30", 2, "Read"), ("14:09:10", 2, "Edit"),
                         ("14:11:00", 38, "Bash"), ("14:14:20", 2, "Edit"), ("14:16:45", 52, "Bash"), ("14:19:30", 1, "Read"),
                         ("15:07:10", 1, "Read"), ("15:08:20", 2, "Edit"), ("15:09:40", 41, "Bash")])
susage(L, "14:09:12", 6, 1850, 84000, 21000, "anthropic")
sev("context.compacted", "14:18:30", L, "transcript")
susage(L, "14:21:50", 8, 2400, 31000, 26000, "anthropic")
susage(L, "15:12:30", 7, 2100, 58000, 9000, "anthropic")
END = {"gen_ai.response.model": "claude-opus-5-5", "gen_ai.response.finish_reasons": ["end_turn"]}
sev("turn.finished", "14:22:00", L, "transcript", END)
state(L, "14:22:00", "requires_action", "reply", "inferred")
sev("machine.resumed", "15:04:00", L, "registry", {"vigil.suspended_ms": 2400000})
syn_events[-1].update(session=None, run=None, parent_run=None)
state(L, "15:06:00", "running")
sev("turn.finished", "15:12:30", L, "transcript", END)
state(L, "15:12:30", "idle")
sev("session.ended", "15:12:40", L, "registry", {"vigil.end.reason": "exit"})
seg(L, "14:05:00", "14:22:00", "running")
seg(L, "14:22:00", "15:06:00", "requires_action", "reply", "inferred")
seg(L, "15:06:00", "15:12:30", "running")
seg(L, "15:12:30", "15:12:40", "idle")
need(L, "reply", "14:22:00", "15:06:00", "inferred", last_known={"from": fiso(F("14:24:00")), "to": fiso(F("15:04:00"))})
# worker: child of the last real session that starts inside the window
lead = [r for r in runs if r["kind"] == "main" and not r.get("synthetic") and not r.get("clipped_start")][-1]
K = new_run("syn-w1", lead["id"], lead["session"], "agy", "worker", 1, harness="antigravity", synthetic=True, _ver="0.0.0-synthetic",
            model="gemini-synthetic", start=fiso(F("16:23:00")), end=fiso(F("16:41:00")))


def hand(hms, st):
    sev("handoff.changed", hms, K, "runner", {"vigil.handoff.id": "syn-h1", "vigil.handoff.state": st, "gen_ai.transfer.target.name": "agy",
                                              "vigil.handoff.kind": "implement", "vigil.policy.hash": "syn-policy-1"})


hand("16:22:55", "offered")
sev("agent.started", "16:23:00", K, "runner", {"gen_ai.agent.name": "agy", "gen_ai.request.model": "gemini-synthetic", "vigil.agent.depth": 1})
hand("16:23:00", "running")
stools(K, "acp", [("16:23:40", 1, "Read"), ("16:24:30", 1, "Grep"), ("16:26:10", 3, "Edit"), ("16:28:00", 45, "Bash"),
                  ("16:34:12", 66, "Bash"), ("16:36:40", 2, "Edit"), ("16:38:30", 58, "Bash")])
sev("permission.requested", "16:31:00", K, "acp", {"vigil.permission.id": "syn-p1", "gen_ai.tool.name": "Bash", "vigil.tool.kind": "execute"})
hand("16:31:00", "waiting")
sev("permission.resolved", "16:34:05", K, "runner", {"vigil.permission.id": "syn-p1", "vigil.permission.outcome": "allowed", "vigil.permission.decided_by": "owner"})
hand("16:34:05", "running")
susage(K, "16:40:50", 41200, 5300, 120000, 0, "synthetic")
sev("agent.finished", "16:41:00", K, "runner", {"vigil.duration_ms": 1080000})
hand("16:41:00", "finished")
hand("16:44:00", "taken")
seg(K, "16:23:00", "16:31:00", "running", src="runner")
seg(K, "16:31:00", "16:34:05", "requires_action", "permission", "acp")
seg(K, "16:34:05", "16:41:00", "running", src="runner")
need(K, "permission", "16:31:00", "16:34:05", "reported")
# failed probe: a marked segment cut into the real run that is alone in the quiet stretch
Q = max((r for r in runs if r["kind"] == "main" and not r.get("synthetic") and not r.get("clipped_start")),
        key=lambda r: len(r["segments"]) if r["start"] < fiso(F("15:40:00")) and not r["end"] else -1)
a, b = fiso(F("15:58:00")), fiso(F("16:00:30"))
host = next(s for s in Q["segments"] if s["from"] <= a and b <= s["to"])
i = Q["segments"].index(host)
Q["segments"][i:i + 1] = [host | {"to": a}, {"from": a, "to": b, "state": "unknown", "waiting_on": None, "source": "registry", "synthetic": True}, host | {"from": b}]
state(Q, "15:58:00", "unknown")
state(Q, "16:00:30", host["state"], host["waiting_on"], host["source"])
synthetic.append(f"{Q['id']}#segment@{a}")
# stall: last event 12 minutes before the window ends, still open
S = new_run("syn-a1", Q["id"], Q["session"], "Explore", "subagent", 1, synthetic=True, background=True, _ver=desk_ver,
            model="claude-haiku-5-5", start=fiso(F("16:46:00")))
sev("agent.started", "16:46:00", S, "meta", {"gen_ai.agent.name": "Explore", "gen_ai.request.model": "claude-haiku-5-5", "vigil.agent.depth": 1})
stools(S, "transcript", [("16:46:20", 1, "Glob"), ("16:46:50", 1, "Grep"), ("16:47:30", 1, "Read"), ("16:47:58", 2, "Read")])
susage(S, "16:47:57", 9, 640, 18000, 14000, "anthropic")
seg(S, "16:46:00", "17:00:00", "running", src="transcript")
need(S, "stalled", "16:58:00", None, "inferred")

# ---------------------------------------------------------------- assemble, thin, write
cut = {}


def assemble(keep):
    evs, kept = list(base_events), 0
    for r in runs:
        ps = r.get("_pairs", [])
        special = [p for p in ps if p[2] == "agent" or p[1] == "AskUserQuestion"]
        rest = [p for p in ps if p not in special]
        n = round(len(rest) * keep) if keep < 1 else len(rest)
        n = max(n, min(2, len(rest)))
        pick = rest if n == len(rest) else [rest[round(k * (len(rest) - 1) / (n - 1))] for k in range(n)] if n > 1 else rest[:n]
        for t, name, kind, cid, end in special + pick:
            kept += 1
            base = {"machine": "desktop", "harness": "claude-code", "harness_version": r["_ver"], "session": r["session"], "run": r["id"],
                    "parent_run": r["parent"], "source": "transcript"}
            evs.append({"name": "tool.started", "_t": t, **base, "attrs": {"gen_ai.tool.name": name, "gen_ai.tool.call.id": cid, "vigil.tool.kind": kind}})
            if end and end[0] <= W1:
                evs.append({"name": "tool.finished", "_t": end[0], **base, "attrs": {"gen_ai.tool.call.id": cid, "vigil.tool.status": end[1]}})
    cut["kept"] = kept
    rank = {"session.started": 0, "agent.started": 1, "agent.finished": 8, "session.ended": 9}
    evs = sorted(evs + syn_events, key=lambda e: (e["_t"], rank.get(e["name"], 5)))
    out, nr, ns = [], 0, 0
    for e in evs:
        if e.get("synthetic"):
            ns += 1
            eid = f"syn-e{ns:03d}"
        else:
            nr += 1
            eid = f"e{nr:04d}"
        out.append({"id": eid, "name": e["name"], "t": iso(e["_t"]), **{k: v for k, v in e.items() if k not in ("name", "_t")}})
    return out


def peak(rs, active=False):
    marks = []
    for r in rs:
        spans = [(s["from"], s["to"]) for s in r["segments"] if s["state"] == "running"] if active else [(r["start"], r["end"] or fiso(W1 - W0 + FSTART))]
        for x, y in spans:
            marks += [(x, 1), (y, -1)]
    c, best, at = 0, 0, None
    for t, d in sorted(marks):
        c += d
        if c > best:
            best, at = c, t
    return {"count": best, "at": at}


runs.sort(key=lambda r: (r["start"], r["depth"], r["id"]))
needs.sort(key=lambda n: n["since"])
for i, n in enumerate(needs, 1):
    n["id"] = f"syn-n{i}" if n.get("synthetic") else f"n{i}"
clean_runs = [{k: (dict(v) if isinstance(v, collections.Counter) else v) for k, v in r.items() if not k.startswith("_")} for r in runs]
real = [r for r in clean_runs if not r.get("synthetic")]
machines = [{"id": "desktop", "label": "desktop", "silent": []},
            {"id": "laptop", "label": "laptop", "synthetic": True, "silent": [
                {"from": fiso(F("14:24:00")), "to": fiso(F("15:04:00")), "kind": "asleep", "synthetic": True}]}]


def build(keep):
    evs = assemble(keep)
    syn = ["laptop"] + [r["id"] for r in clean_runs if r.get("synthetic")] + ["syn-h1", "syn-p1", "syn-policy-1"] + synthetic + \
          [n["id"] for n in needs if n.get("synthetic")] + [e["id"] for e in evs if e.get("synthetic")] + \
          [e["attrs"]["gen_ai.tool.call.id"] for e in evs if e.get("synthetic") and e["name"] == "tool.started"]
    meta = {"schema": 1, "semconv": "genai-0.1.0", "window": {"start": fiso(FSTART), "end": fiso(W1 - W0 + FSTART)}, "spliced": False,
            "counts": {"machines": 2, "sessions": sum(r["kind"] == "main" for r in clean_runs), "runs": len(clean_runs),
                       "runs_by_kind": dict(collections.Counter(r["kind"] for r in clean_runs)), "runs_synthetic": len(clean_runs) - len(real),
                       "events": len(evs), "events_synthetic": len(syn_events), "events_by_name": dict(collections.Counter(e["name"] for e in evs)),
                       "needs_you": len(needs)},
            "peak_concurrent": {"open_runs": peak(clean_runs), "open_runs_real_only": peak(real), "running_runs": peak(clean_runs, True),
                                "child_runs_real_only": peak([r for r in real if r["kind"] != "main"])},
            "thinning": {"applied": keep < 1, "tool_calls_total": notes["tool_calls_total"], "tool_calls_kept": cut["kept"],
                         "note": "Tool calls thinned evenly within each run; agent-kind and AskUserQuestion calls all kept. tools_by_kind and tokens count everything."},
            "usage_rollup": {"messages": notes["usage_messages"], "note": "Usage is counted once per message id, then summed into one event per run per minute; fixture.messages is how many messages it covers."},
            "synthetic": syn}
    return {"meta": meta, "machines": machines, "runs": clean_runs, "needs_you": needs, "events": evs}


keep = 1.0
while True:
    s = json.dumps(build(keep), separators=(",", ":"))
    if len(s) < MAX_BYTES or keep < 0.02:
        break
    keep -= 0.01
with open(OUT + "/fixture.json", "w") as f:
    f.write(s + "\n")
with open(OUT + "/fixture.js", "w") as f:
    f.write("window.VIGIL_FIXTURE = " + s + ";\n")
m = json.loads(s)["meta"]
m["synthetic"] = len(m["synthetic"])
print(json.dumps(m, indent=1), "\nkeep", round(keep, 2), "bytes", len(s), dict(notes), "projects", len(projects), "servers", len(servers), "agents", len(agents))
for r in runs:
    print(r["id"], r["parent"], r["kind"], r["label"], r["depth"], r["model"], r["start"][11:19], (r["end"] or "open")[11:19], sum(r["tools_by_kind"].values()), r["tokens"]["output"],
          "" if r.get("synthetic") or not r.get("_launch") else "launch+%.1fs" % (r["_t0"] - r["_launch"]), [(s["from"][11:19], s["state"], s["waiting_on"], s.get("pending_background")) for s in r["segments"]][:40])
print([(n["id"], n["run"], n["reason"], n["since"][11:19], (n["until"] or "open")[11:19], n["certainty"]) for n in needs])
