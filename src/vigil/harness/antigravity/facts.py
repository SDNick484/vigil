"""What the index holds of an Antigravity CLI session, from its transcript.

As for Claude Code, a text is cut to `vigil.harness.records.TRUNCATE` characters, and a tool's
result counts as a message. A transcript names no folder, branch, title, or version, so those stay
unknown."""

import copy
import json
import re
from pathlib import Path

from vigil.harness import ParseResult, SessionFacts
from vigil.harness.antigravity.events import MESSAGE, PROMPT, RESPONSE, RESULT, tool_calls
from vigil.harness.records import Record, clip, read_lines, utc_time

_REQUEST = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL)
"""What the person typed. The program adds blocks of its own after it, such as the local time."""


def _prompt(content: object) -> str | None:
    if not isinstance(content, str):
        return None
    typed = "\n".join(_REQUEST.findall(content)) or content
    return clip(typed) if typed.strip() else None


def _argument(call: Record, name: str) -> str | None:
    """An argument of a tool call: each is written as JSON inside a string."""
    given = call.get("args")
    value = given.get(name) if isinstance(given, dict) else None
    try:
        decoded = json.loads(value) if isinstance(value, str) else None
    except ValueError, RecursionError:
        return None
    return decoded if isinstance(decoded, str) and decoded else None


def _apply(facts: SessionFacts, row: Record) -> None:
    at = utc_time(row.get("created_at"))
    if at is not None:
        facts.started_at = min(facts.started_at or at, at)
        facts.last_activity_at = max(facts.last_activity_at or at, at)
    kind = row.get("type")
    if kind == MESSAGE or kind not in (PROMPT, RESPONSE, RESULT):
        return
    facts.message_count += 1
    content = row.get("content")
    if kind == PROMPT:
        text = _prompt(content)
        facts.first_prompt = facts.first_prompt or text
        facts.last_user = text or facts.last_user
    elif kind == RESPONSE:
        model = row.get("model")
        if isinstance(model, str) and model:
            facts.models.add(model)
            facts.features["model", model] += 1
        if isinstance(content, str) and content.strip():
            facts.last_assistant = clip(content)
        for call in tool_calls(row):
            name = call.get("name")
            if not isinstance(name, str) or not name:
                continue
            facts.features["tool", name] += 1
            if name == "invoke_subagent" and (agent := _argument(call, "TypeName")):
                facts.features["subagent", agent] += 1


def read_facts(path: Path, session: str, offset: int, prior: SessionFacts | None) -> ParseResult:
    """The facts in the complete lines of `path`, the transcript of `session`, from byte `offset`,
    merged into a copy of `prior`."""
    facts = SessionFacts(session) if prior is None else copy.deepcopy(prior)
    end = offset
    with path.open("rb") as handle:
        for _, end, row in read_lines(handle, offset):  # noqa: B007 - `end` is used below
            if row is not None:
                _apply(facts, row)
    return ParseResult(facts, end)
