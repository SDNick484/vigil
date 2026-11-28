"""Write the hand-made analysis fixtures (see tests/fixtures/README.md).

Usage:

    python tests/fixtures/transcripts/handmade/analysis/build.py [OUT_DIR]

OUT_DIR defaults to the folder this file is in. The output is deterministic, and the committed
files must equal it (`tests/test_analysis_fixtures.py`). The record shapes follow what spec
`docs/superpowers/specs/2026-11-28-vigil-analysis-design.md` §14 records for Claude Code 2.1.325,
with only the fields it lists (plus the identity fields every record carries). Every content field
(prompt text, tool input and output, `toolUseResult` text, hook command and output, agent
description and prompt) holds the marker `LEAK-MARKER`, so a test can prove none of it reaches a
report.

Times are seconds after `T0`; the comments name the turn, call and exchange numbers the tests use.
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
VERSION = "2.1.325"
CWD = "/home/user/src/retro-repo"
MAIN = "44444444-4444-4444-8444-444444444444"
COPY = "55555555-5555-4555-8555-555555555555"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5-5"
MARK = "LEAK-MARKER"
USAGE = {
    "input_tokens": 10,
    "output_tokens": 20,
    "cache_creation_input_tokens": 100,
    "cache_read_input_tokens": 1000,
}
SUB_USAGE = {
    "input_tokens": 5,
    "output_tokens": 10,
    "cache_creation_input_tokens": 50,
    "cache_read_input_tokens": 500,
}

Record = dict[str, Any]


def ts(seconds: float) -> str:
    at = T0 + timedelta(seconds=seconds)
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


def text(size: int, label: str = "") -> str:
    """A marker string of exactly `size` characters."""
    return (f"{MARK} {label} " + "x" * size)[:size]


def to_line(record: Record) -> str:
    return json.dumps(record, separators=(",", ":"), ensure_ascii=False)


class Transcript:
    """Records of one file, chained by `parentUuid` as Claude Code chains them."""

    def __init__(self, session_id: str, *, sidechain: bool = False, agent_id: str = "") -> None:
        self.session_id = session_id
        self.sidechain = sidechain
        self.agent_id = agent_id
        self.records: list[Record] = []
        self.parent: str | None = None

    def add(self, kind: str, uuid: str, at: float, body: Record) -> Record:
        record: Record = {"parentUuid": self.parent, "isSidechain": self.sidechain}
        if self.agent_id:
            record["agentId"] = self.agent_id
        record.update({"type": kind, **body, "uuid": uuid, "timestamp": ts(at)})
        record.update(
            {
                "userType": "external",
                "entrypoint": "cli",
                "cwd": CWD,
                "sessionId": self.session_id,
                "version": VERSION,
                "gitBranch": "main",
            }
        )
        self.records.append(record)
        self.parent = uuid
        return record

    def bare(self, record: Record) -> None:
        """A record with neither `uuid` nor `timestamp` (permission-mode, cost-state, ...)."""
        self.records.append(record)

    def prompt(self, uuid: str, at: float, content: Any, **fields: Any) -> None:
        self.add("user", uuid, at, {"message": {"role": "user", "content": content}, **fields})

    def assistant(
        self,
        uuid: str,
        at: float,
        turn: Record,
        block: Record,
        stop_reason: str,
        **fields: Any,
    ) -> None:
        message = {
            "model": turn["model"],
            "id": turn["id"],
            "type": "message",
            "role": "assistant",
            "content": [block],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": dict(turn.get("usage", USAGE)),
        }
        body: Record = {"message": message, **fields}
        for key in (
            "requestedModel",
            "effort",
            "attributionSkill",
            "attributionMcpServer",
            "attributionPlugin",
        ):
            if key in turn:
                body[key] = turn[key]
        self.add("assistant", uuid, at, body)

    def tool_use(
        self, uuid: str, at: float, turn: Record, call: str, name: str, tool_input: Record
    ) -> None:
        block = {"type": "tool_use", "id": f"toolu_{call}", "name": name, "input": tool_input}
        self.assistant(uuid, at, turn, block, "tool_use")

    def result(
        self,
        uuid: str,
        at: float,
        call: str,
        content: Any,
        *,
        is_error: bool | None,
        tool_use_result: Any,
        decision: Record | None = None,
        denial: str | None = None,
    ) -> None:
        block: Record = {"tool_use_id": f"toolu_{call}", "type": "tool_result", "content": content}
        if is_error is not None:
            block["is_error"] = is_error
        body: Record = {
            "message": {"role": "user", "content": [block]},
            "toolUseResult": tool_use_result,
        }
        if decision is not None:
            body["permissionDecision"] = decision
        if denial is not None:
            body["toolDenialKind"] = denial
        self.add("user", uuid, at, body)

    def system(self, uuid: str, at: float, subtype: str, **fields: Any) -> None:
        self.add("system", uuid, at, {"subtype": subtype, **fields, "isMeta": False})

    def attachment(self, uuid: str, at: float, attachment: Record) -> None:
        self.add("attachment", uuid, at, {"attachment": attachment})


def turn(n: int, model: str = SONNET, effort: str = "medium", **fields: Any) -> Record:
    return {
        "id": f"msg_T{n}",
        "model": model,
        "requestedModel": fields.pop("requested", model),
        "effort": effort,
        **fields,
    }


def bash(command: str) -> Record:
    return {"command": f"{command} {MARK}", "description": f"{MARK} {command}"}


def bash_result(**extra: Any) -> Record:
    return {
        "stdout": f"{MARK} stdout",
        "stderr": f"{MARK} stderr",
        "interrupted": False,
        "isImage": False,
        **extra,
    }


def read_result() -> Record:
    return {"type": "text", "file": {"filePath": f"{CWD}/{MARK}.md", "content": text(30)}}


def accept(reason: str = "rule") -> Record:
    return {"decision": "accept", "source": "config", "reasonType": reason}


def build_main() -> tuple[list[str], int, int]:
    """MAIN's lines, and the indexes of its first prompt and its interrupt marker."""
    t = Transcript(MAIN)
    t.attachment(
        "h1",
        0,
        {
            "type": "hook_additional_context",
            "content": [f"{MARK} context"],
            "hookName": "SessionStart",
            "toolUseID": "SessionStart",
            "hookEvent": "SessionStart",
        },
    )
    t.bare({"type": "permission-mode", "permissionMode": "auto", "sessionId": MAIN})

    # Exchange 1: turns 1 to 5, calls 1 to 5.
    first = len(t.records)
    t.prompt("p1", 0, f"{MARK} first prompt", promptSource="typed", turnOrigin="human")
    t1 = turn(1)
    thinking = {"type": "thinking", "thinking": f"{MARK} thinking", "signature": "sig"}
    t.assistant("a1-1", 2, t1, thinking, "tool_use", thinkingDurationMs=1500)
    t.tool_use("a1-2", 3, t1, "C1", "Bash", bash("ls"))
    read_input = {"file_path": f"{CWD}/{MARK}.md"}
    t.tool_use("a1-3", 3, t1, "C2", "Read", read_input)
    t.result(
        "r1",
        5,
        "C1",
        text(40, "C1"),
        is_error=False,
        tool_use_result=bash_result(),
        decision=accept("classifier"),
    )
    t.result(
        "r2",
        7,
        "C2",
        text(100, "C2"),
        is_error=None,
        tool_use_result=read_result(),
        decision=accept(),
    )
    t.tool_use("a2-1", 8, turn(2), "C3", "Bash", bash("make"))
    t.result(
        "r3",
        9,
        "C3",
        text(20, "C3"),
        is_error=True,
        tool_use_result=f"Error: {MARK} exit 1",
        decision=accept(),
    )
    t.tool_use("a3-1", 10, turn(3), "C4", "Bash", bash("make all"))
    t.result(
        "r4",
        12,
        "C4",
        text(30, "C4"),
        is_error=False,
        tool_use_result=bash_result(),
        decision=accept(),
    )
    t.tool_use("a4-1", 13, turn(4), "C5", "Read", dict(read_input))  # an exact repeat of call 2
    t.result(
        "r5",
        14,
        "C5",
        text(100, "C5"),
        is_error=False,
        tool_use_result=read_result(),
        decision=accept(),
    )
    t.assistant("a5-1", 15, turn(5), {"type": "text", "text": f"{MARK} done"}, "end_turn")
    t.system(
        "s1", 15, "turn_duration", durationMs=15000, messageCount=12, pendingBackgroundAgentCount=0
    )

    # Exchange 2: a slash command; turns 6 to 9 on another model; calls 6 to 9; an interrupt.
    command = (
        "<command-message>retro</command-message>\n<command-name>/retro</command-name>\n"
        f"<command-args>{MARK} args</command-args>"
    )
    t.prompt("p2", 75, command, promptSource="typed", turnOrigin="human")
    t.prompt("m1", 75, [{"type": "text", "text": f"{MARK} expanded command"}], isMeta=True)
    t6 = turn(6, OPUS, "high", requested=SONNET, attributionSkill="retro")
    t.tool_use("a6-1", 76, t6, "C6", "Skill", {"skill": "fixture-skill", "args": MARK})
    t.result(
        "r6",
        76.5,
        "C6",
        text(30, "C6"),
        is_error=False,
        tool_use_result={"success": True, "commandName": "fixture-skill"},
        decision=accept(),
    )
    t7 = turn(7, OPUS, "high", requested=SONNET, attributionSkill="fixture-skill")
    t.tool_use("a7-1", 77, t7, "C7", "mcp__fixture__echo", {"text": f"{MARK} ping"})
    t.result(
        "r7",
        78,
        "C7",
        [{"type": "text", "text": f"{MARK} ping"}],
        is_error=False,
        tool_use_result=[{"type": "text", "text": f"{MARK} ping"}],
        decision=accept(),
    )
    t8 = turn(8, OPUS, "high", requested=SONNET, attributionMcpServer="fixture")
    t.tool_use("a8-1", 79, t8, "C8", "Bash", bash("curl"))
    t.result(
        "r8",
        79,
        "C8",
        text(40, "C8"),
        is_error=True,
        tool_use_result=f"Error: {MARK} blocked",
        decision={
            "decision": "reject",
            "source": "config",
            "reasonType": "classifier",
            "classifierCategory": "unauthorized_access",
        },
        denial="automode-blocked",
    )
    t9 = turn(9, OPUS, "high", requested=SONNET, attributionPlugin="fixture-plugin")
    write_input = {"file_path": f"{CWD}/{MARK}.txt", "content": MARK}
    t.tool_use("a9-1", 80, t9, "C9", "Write", write_input)
    t.result(
        "r9",
        85,
        "C9",
        text(40, "C9"),
        is_error=True,
        tool_use_result=f"Error: {MARK} rejected",
        decision={"decision": "reject", "source": "user"},
        denial="user-rejected",
    )
    interrupt = len(t.records)
    t.prompt("i1", 85.5, [{"type": "text", "text": "[Request interrupted by user]"}])
    t.bare({"type": "permission-mode", "permissionMode": "plan", "sessionId": MAIN})
    t.bare({"type": "permission-mode", "permissionMode": "auto", "sessionId": MAIN})

    # Exchange 3: turns 10 to 15, calls 10 to 14 (agents, background, a timeout).
    t.prompt("p3", 100, f"{MARK} third prompt", promptSource="typed", turnOrigin="human")
    agent_input = {
        "description": f"{MARK} description",
        "prompt": f"{MARK} agent prompt",
        "subagent_type": "general-purpose",
    }
    t.tool_use("a10-1", 101, turn(10), "C10", "Agent", {**agent_input, "model": "haiku"})
    t.result(
        "r10",
        111,
        "C10",
        [{"type": "text", "text": f"{MARK} agent answer"}],
        is_error=False,
        tool_use_result={
            "status": "completed",
            "prompt": f"{MARK} agent prompt",
            "agentId": "aaaa1111",
            "content": [{"type": "text", "text": f"{MARK} agent answer"}],
            "totalDurationMs": 9500,
            "totalTokens": 5000,
            "totalToolUseCount": 2,
        },
        decision=accept(),
    )
    background_input = {**agent_input, "model": "sonnet", "run_in_background": True}
    t.tool_use("a11-1", 112, turn(11), "C11", "Agent", background_input)
    t.result(
        "r11",
        112.2,
        "C11",
        text(30, "C11"),
        is_error=False,
        tool_use_result={
            "isAsync": True,
            "status": "async_launched",
            "agentId": "bbbb2222",
            "description": f"{MARK} description",
            "prompt": f"{MARK} agent prompt",
        },
        decision=accept(),
    )
    t.tool_use("a12-1", 113, turn(12), "C12", "Agent", {**agent_input, "subagent_type": "nosuch"})
    t.result(
        "r12",
        113.5,
        "C12",
        text(30, "C12"),
        is_error=True,
        tool_use_result=f"Error: {MARK} no such agent",
        decision=accept(),
    )
    t.tool_use("a13-1", 114, turn(13), "C13", "Bash", {**bash("serve"), "run_in_background": True})
    t.result(
        "r13",
        114.1,
        "C13",
        text(30, "C13"),
        is_error=False,
        tool_use_result=bash_result(backgroundTaskId="bash_1"),
        decision=accept(),
    )
    for uuid, duration, code in (("h2", 30, 0), ("h3", 50, 2)):
        t.attachment(
            uuid,
            114.1,
            {
                "type": "hook_success",
                "content": "",
                "hookName": "PostToolUse:Bash",
                "toolUseID": "toolu_C13",
                "hookEvent": "PostToolUse",
                "command": f"{MARK} hook command",
                "stdout": f"{MARK} hook stdout",
                "stderr": f"{MARK} hook stderr",
                "exitCode": code,
                "durationMs": duration,
            },
        )
    t.tool_use("a14-1", 115, turn(14), "C14", "Bash", bash("sleep"))
    t.result(
        "r14",
        117,
        "C14",
        text(30, "C14"),
        is_error=True,
        tool_use_result=bash_result(timedOutAfterMs=2000),
        decision=accept(),
    )
    t.assistant("a15-1", 118, turn(15), {"type": "text", "text": f"{MARK} waiting"}, "end_turn")
    t.system(
        "s2", 118, "turn_duration", durationMs=18000, messageCount=14, pendingBackgroundAgentCount=1
    )
    t.system(
        "s3",
        118,
        "stop_hook_summary",
        hookCount=1,
        hookInfos=[{"command": f"{MARK} stop hook", "durationMs": 7}],
        hookErrors=[f"{MARK} stop hook error"],
        preventedContinuation=True,
        stopReason=f"{MARK} reason",
        level="suggestion",
    )

    # Exchange 4: a task notification (a system prompt) for the background agent; turn 16;
    # then a compaction, its summary, an API error and a refusal.
    notification = (
        "<task-notification>\n<task-id>bbbb2222</task-id>\n"
        f"<summary>{MARK} agent finished</summary>\n</task-notification>"
    )
    t.attachment(
        "h4",
        130,
        {
            "type": "queued_command",
            "prompt": notification,
            "commandMode": "task-notification",
            "origin": {"kind": "task-notification"},
            "usage": {"totalTokens": 3000, "toolUses": 1, "durationMs": 4000},
        },
    )
    t.prompt(
        "p4",
        130,
        notification,
        promptSource="system",
        turnOrigin="task_notification",
        origin={"kind": "task-notification"},
    )
    t.assistant("a16-1", 131, turn(16), {"type": "text", "text": f"{MARK} noted"}, "end_turn")
    t.system(
        "s4", 131, "turn_duration", durationMs=1000, messageCount=3, pendingBackgroundAgentCount=0
    )
    t.system(
        "s5",
        132,
        "compact_boundary",
        content="Conversation compacted",
        compactMetadata={
            "trigger": "auto",
            "preTokens": 200000,
            "postTokens": 20000,
            "durationMs": 5000,
        },
    )
    t.prompt("cs1", 132, f"{MARK} summary of the conversation", isCompactSummary=True)
    t.add(
        "assistant",
        "e1",
        132,
        {
            "message": {
                "model": "<synthetic>",
                "role": "assistant",
                "content": [{"type": "text", "text": f"{MARK} API error"}],
                "stop_reason": "stop_sequence",
            },
            "isApiErrorMessage": True,
            "error": "overloaded_error",
        },
    )
    t.system("s6", 132, "model_refusal_fallback", content=f"{MARK} refused", level="warning")

    # Exchange 5: a prompt queued while Claude worked; turn 17; pull request links.
    t.prompt("p5", 133, f"{MARK} queued prompt", promptSource="queued", turnOrigin="human")
    t.assistant("a17-1", 134, turn(17), {"type": "text", "text": f"{MARK} opened"}, "end_turn")
    t.system(
        "s7", 134, "turn_duration", durationMs=1000, messageCount=3, pendingBackgroundAgentCount=0
    )
    pull = "https://github.com/example-org/example-repo/pull/7"
    for number, url, repository in (
        (7, pull, "example-org/example-repo"),
        (7, pull, "example-org/example-repo"),
        (8, f"https://example.com/{MARK}", MARK),
    ):
        t.bare(
            {
                "type": "pr-link",
                "sessionId": MAIN,
                "prNumber": number,
                "prUrl": url,
                "prRepository": repository,
                "timestamp": ts(134),
            }
        )
    t.bare(
        {
            "type": "cost-state",
            "sessionId": MAIN,
            "totalCostUSD": 1.5,
            "totalAPIDuration": 20000,
            "totalAPIDurationWithoutRetries": 19000,
            "totalToolDuration": 27000,
            "totalLinesAdded": 12,
            "totalLinesRemoved": 3,
            "totalDuration": 134000,
            "modelUsage": {
                SONNET: {
                    "inputTokens": 130,
                    "outputTokens": 260,
                    "cacheReadInputTokens": 13000,
                    "cacheCreationInputTokens": 1300,
                    "costUSD": 1.0,
                },
                OPUS: {
                    "inputTokens": 40,
                    "outputTokens": 80,
                    "cacheReadInputTokens": 4000,
                    "cacheCreationInputTokens": 400,
                    "costUSD": 0.5,
                },
            },
        }
    )
    t.bare({"type": "future-thing", "sessionId": MAIN, "payload": f"{MARK} unknown"})
    lines = [to_line(record) for record in t.records]
    lines.append("not json")
    return lines, first, interrupt


def build_copy(main: list[Record]) -> list[str]:
    """COPY: MAIN's records from the first prompt to the interrupt marker, with COPY's session
    id, then an exchange of its own."""
    t = Transcript(COPY)
    t.records = [{**record, "sessionId": COPY} for record in main]
    t.parent = main[-1]["uuid"]
    t.prompt("p6", 3600, f"{MARK} copied session prompt", promptSource="typed", turnOrigin="human")
    t.assistant("a18-1", 3601, turn(18), {"type": "text", "text": f"{MARK} later"}, "end_turn")
    t.system(
        "s8", 3601, "turn_duration", durationMs=1000, messageCount=2, pendingBackgroundAgentCount=0
    )
    return [to_line(record) for record in t.records]


def build_subagents() -> dict[str, str]:
    """The subagent files of MAIN, by file name."""
    files: dict[str, str] = {}

    a = Transcript(MAIN, sidechain=True, agent_id="aaaa1111")
    a.prompt("sa1", 101.5, f"{MARK} agent prompt")
    ta1 = {"id": "msg_A1", "model": HAIKU, "usage": SUB_USAGE}
    a.tool_use("sa2", 102, ta1, "A1", "Read", {"file_path": f"{CWD}/{MARK}.md"})
    a.tool_use("sa3", 102, ta1, "A2", "Bash", bash("grep"))
    a.result(
        "sa4",
        103,
        "A1",
        text(30, "A1"),
        is_error=False,
        tool_use_result=read_result(),
        decision=accept(),
    )
    a.result(
        "sa5",
        104,
        "A2",
        text(30, "A2"),
        is_error=True,
        tool_use_result=f"Error: {MARK} exit 1",
        decision=accept(),
    )
    ta2 = {"id": "msg_A2", "model": HAIKU, "usage": SUB_USAGE}
    a.assistant("sa6", 110.5, ta2, {"type": "text", "text": f"{MARK} agent answer"}, "end_turn")
    files["agent-aaaa1111.jsonl"] = "".join(to_line(r) + "\n" for r in a.records)
    files["agent-aaaa1111.meta.json"] = to_line(
        {
            "agentType": "general-purpose",
            "description": f"{MARK} description",
            "toolUseId": "toolu_C10",
            "spawnDepth": 1,
            "model": "haiku",
            "finished": True,
        }
    )

    b = Transcript(MAIN, sidechain=True, agent_id="bbbb2222")
    b.prompt("sb1", 112.1, f"{MARK} agent prompt")
    tb1 = {"id": "msg_B1", "model": SONNET, "usage": SUB_USAGE}
    b.assistant("sb2", 116.1, tb1, {"type": "text", "text": f"{MARK} agent answer"}, "end_turn")
    files["agent-bbbb2222.jsonl"] = "".join(to_line(r) + "\n" for r in b.records)
    files["agent-bbbb2222.meta.json"] = to_line(
        {
            "agentType": "general-purpose",
            "description": f"{MARK} description",
            "toolUseId": "toolu_C11",
            "spawnDepth": 1,
            "requestShape": "background",
            "model": "sonnet",
            "finished": True,
        }
    )
    return files


def build(out: Path) -> None:
    main_lines, first, interrupt = build_main()
    main_records = [json.loads(line) for line in main_lines[first : interrupt + 1]]
    partial = '{"parentUuid":"s7","isSidechain":false,"type":"user","message":{"role":"user",'
    partial += f'"content":"{MARK} half wri'
    (out / f"{MAIN}.jsonl").write_bytes(("\n".join(main_lines) + "\n" + partial).encode())
    copy_lines = build_copy(main_records)
    (out / f"{COPY}.jsonl").write_bytes(("\n".join(copy_lines) + "\n").encode())
    subagents = out / MAIN / "subagents"
    subagents.mkdir(parents=True, exist_ok=True)
    for name, content in build_subagents().items():
        (subagents / name).write_bytes(content.encode())


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent)
