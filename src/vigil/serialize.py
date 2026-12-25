"""Live state on sessions: `apply_status` sets it from the live sessions of the installed claude.

How a session is written, as the JSON API serves it and a machine pushes it, is `vigil.wire`.
"""

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from vigil.harness import CLAUDE_CODE
from vigil.harness.claude.cli import Capabilities, LiveSession
from vigil.harness.claude.waiting import waiting_on
from vigil.index.queries import SessionRow, Status


def apply_status(
    rows: Iterable[SessionRow], caps: Capabilities, live: dict[str, LiveSession] | None
) -> list[SessionRow]:
    """`rows` with `status` set from the live sessions: `running` (open in a terminal),
    `background`, else `idle`, `open_url` from `open_link`, `busy`, and `waiting_on`
    (`vigil.harness.claude.waiting.waiting_on`, which reads the end of the transcript of
    each live session that is not busy, once per call). When the installed claude cannot list
    live sessions, or `live` is None (listing them failed, was too slow, or gave something
    unparseable), every status stays `unknown`, as does that of another harness's session."""
    if not caps.has_agents_json or live is None:
        return list(rows)
    result: list[SessionRow] = []
    for row in rows:
        if row.harness != CLAUDE_CODE:
            result.append(row)
            continue
        running = live.get(row.session_id)
        status: Status = (
            "idle"
            if running is None
            else "running"
            if running.kind == "interactive"
            else "background"
        )
        busy = running is not None and running.busy
        waiting = waiting_on(Path(row.transcript_path), running) if running is not None else None
        result.append(
            replace(
                row,
                status=status,
                open_url=open_link(row, live),
                busy=busy,
                waiting_on=waiting,
            )
        )
    return result


def open_link(row: SessionRow, live: dict[str, LiveSession]) -> str | None:
    """The Remote Control link to send a phone to: `row.remote_url` when the session is live and
    the link was written at or after the live run started (an older link belongs to an earlier
    run, which is over), else None. Without a start time any link counts."""
    running = live.get(row.session_id)
    if running is None or row.remote_url is None:
        return None
    if running.started_at is not None and (
        row.remote_url_at is None or row.remote_url_at < running.started_at
    ):
        return None
    return row.remote_url
