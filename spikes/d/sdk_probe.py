"""Spike D: the same handshake with the published SDK, to compare it with the small client.

Run with a Python that has agent-client-protocol 1.1.0: sdk_probe.py WORKSPACE
"""

import asyncio
import os
import sys

import acp
from acp.schema import AllowedOutcome, RequestPermissionResponse, TextContentBlock


class Client(acp.Client):
    async def request_permission(self, options, session_id, tool_call, **kwargs):
        print("permission:", type(tool_call).__name__, tool_call.kind, tool_call.raw_input,
              "locations:", tool_call.locations, "extra kept:", sorted(tool_call.model_extra or {}))
        reject = next(o.option_id for o in options if o.kind == "reject_once")
        return RequestPermissionResponse(outcome=AllowedOutcome(outcome="selected",
                                                                option_id=reject))

    async def session_update(self, session_id, update, **kwargs):
        print("update:", type(update).__name__)


async def main(workspace):
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG") if k in os.environ}
    async with acp.spawn_agent_process(Client(), "agy", "acp", env=env, cwd=workspace) as (conn, _):
        hello = await conn.initialize(protocol_version=1)
        print("agent:", hello.agent_info)
        session = await conn.new_session(cwd=workspace, mcp_servers=[])
        done = await conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(type="text", text=
            "Run exactly this command once and then stop: uname -s")])
        print("stop:", done.stop_reason, "usage:", done.usage)


asyncio.run(main(sys.argv[1]))
