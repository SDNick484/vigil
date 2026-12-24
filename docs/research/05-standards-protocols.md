# Standards and protocols: telemetry, agent-to-agent, agent-to-tool

Research date: 2026-12-23. Feeds two decisions: what the normalized event model aligns with, and
what the coordination surface is built on.

## Short answers

- **Event model:** use OpenTelemetry (OTel) GenAI names for identity, model, tool, usage, and
  transfer fields. Take the session-state words from Agent Client Protocol (ACP) v2. Put everything
  neither covers under `vigil.*`. Store append-only events, not spans, and do not use OTLP between
  the collector and the hub.
- **Coordination:** an MCP server that needs **tools only**. No other part of MCP works across the
  harnesses. Waking an idle agent needs a separate adapter per harness.
- **Do not adopt A2A.** Only one surveyed harness implements it, and only as a client of remote agents.
- **ACP is real, but it is a control channel.** The client owns the agent process, so ACP cannot
  watch a terminal session that somebody else started.

## Method and evidence grades

- **VERIFIED**: read in the spec, the official docs, or the source at the version listed below.
  It does not mean the feature was run.
- **UNVERIFIED**: from a secondary source, inferred, or not found but not ruled out.
- **SHIPPING**, **EXPERIMENTAL** (beta, preview, or behind a flag), and **ASPIRATIONAL** describe
  availability, separately from the evidence grade.
- "Not found" means a source or docs search found nothing. It is weaker than a documented "no".

Only Claude Code was installed on the research machine. **No protocol was exercised live**:
channels, MCP Events, the messaging socket, ACP, and OTLP export all still need a spike.

| Harness | Version read | Source |
|---|---|---|
| Claude Code | 2.1.355 (installed), docs of 2026-12-23 | [docs](https://code.claude.com/docs/en/mcp) |
| Codex CLI | rust-v0.180.0, 2026-12-23 | [openai/codex](https://github.com/openai/codex/tree/rust-v0.180.0) |
| Gemini CLI | v0.74.1, 2026-12-17 | [google-gemini/gemini-cli](https://github.com/google-gemini/gemini-cli/tree/v0.74.1) |
| Antigravity CLI | docs of 2026-12-23 (closed source) | [docs](https://antigravity.google/docs/mcp) |
| opencode | v2.6.7, 2026-12-22 | [anomalyco/opencode](https://github.com/anomalyco/opencode/tree/v2.6.7) |
| Goose | v1.64.0, 2026-12-17 | [aaif-goose/goose](https://github.com/aaif-goose/goose/tree/v1.64.0) |
| Pi | v1.11.0, 2026-12-21 | [earendil-works/pi](https://github.com/earendil-works/pi/tree/v1.11.0) |
| Cursor, now Grok Build | docs of 2026-12-23 (closed source) | [docs](https://docs.grok.com/build/features/mcp-servers) |
| Aider | v0.86.0, 2025-08-09; last push 2026-05-22 | [Aider-AI/aider](https://github.com/Aider-AI/aider) |

Two of these products changed identity this year:

- **Gemini CLI**: consumer access ended on 2026-06-18, and Google moved those users to the
  closed-source Antigravity CLI (`agy`). Paid API keys and enterprise use continue.
  [Announcement](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/), VERIFIED.
- **Cursor**: `cursor.com/docs` redirects to `docs.grok.com` (VERIFIED). Press reports date the
  rename to Grok Build to 2026-11-30 (UNVERIFIED, the primary post was not opened).

## 1. Status table

| Protocol | Steward | Current version | Purpose | Maturity | Implemented today by | Relevance to vigil |
|---|---|---|---|---|---|---|
| [MCP](https://modelcontextprotocol.io/specification/2026-07-28/changelog) | Agentic AI Foundation (AAIF), Linux Foundation | 2026-07-28 (previous: 2025-11-25) | Agent to tool | Stable, with a large break in the current revision | Every surveyed harness except Aider. SHIPPING, VERIFIED | **Coordinate** |
| [MCP Events](https://github.com/modelcontextprotocol/ext-events) (`io.modelcontextprotocol/events`) | MCP Tasks and Events WG | Beta; SEP-3415, created 2026-10-05 | Server pushes events to a client | Beta; may break under the same identifier | opencode (push, on by default), Claude Code (poll and push, behind a flag). VERIFIED | **Coordinate** (optional wake) |
| [A2A](https://github.com/a2aproject/A2A) | AAIF, Linux Foundation | v1.0.1, 2026-05-28 | Agent service to agent service | Stable spec | Gemini CLI only: remote subagents through a pre-1.0 SDK, plus an experimental server. VERIFIED | None now |
| [Agent Client Protocol](https://agentclientprotocol.com) | Own governance, led by Zed and JetBrains | v1 stable; v2 Preview since 2026-11-20; schema v1.39.1 | Editor to agent | v1 stable, v2 preview | Native: Gemini CLI, Antigravity, opencode, Goose, Grok Build. Adapters: Claude Code, Codex, Pi. SHIPPING, VERIFIED | **Control**; vocabulary for observe |
| Agent Communication Protocol (IBM, BeeAI) | [i-am-bee/acp](https://github.com/i-am-bee/acp) | v1.0.3, 2025-08-21 | Agent to agent | **Dead**: merged into A2A, archived August 2025 | None | None |
| Agent Connect Protocol (AGNTCY) | [agntcy/acp-spec](https://github.com/agntcy/acp-spec) | Last push 2025-05-23 | Agent to agent | **Dead**: archived | None | None |
| [OTel GenAI conventions](https://github.com/open-telemetry/semantic-conventions-genai) | OpenTelemetry, CNCF | v0.1.0, 2026-11-21 | Telemetry names | **Every item is Development**; none is stable | Goose closest; most others partial. See table 3 | **Observe** (names) |
| [OTLP](https://github.com/open-telemetry/opentelemetry-proto) | OpenTelemetry, CNCF | Python package 1.46.2 | Telemetry transport | Mature | Claude Code, Codex, Gemini CLI, opencode, Goose. SHIPPING, VERIFIED | Observe (optional input) |

Three unrelated protocols have used the name "ACP". In this document it always means Agent
Client Protocol, the only live one.

## 2. MCP

### What changed this year

The current revision, [2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/changelog),
is a break, not an increment. VERIFIED.

- **Stateless.** Protocol sessions, `Mcp-Session-Id`, and the `initialize` handshake are gone.
  Version and capabilities travel in `_meta` on each request, and `server/discover` is required.
  A server must not use the MCP session as an agent's identity.
- **No server-initiated requests.** A server that needs input returns
  `resultType: "input_required"`, and the client retries with the answer.
- **Subscriptions replaced.** `resources/subscribe` and the HTTP GET stream became one long-lived
  `subscriptions/listen` request. SSE resumability is gone.
- **Tasks left the core** for the extension `io.modelcontextprotocol/tasks`: `tasks/get`,
  `tasks/update`, and `tasks/cancel`, by polling, with no `tasks/list`.
- **Deprecated:** Roots, Sampling, Logging, Dynamic Client Registration, and the HTTP+SSE
  transport. For the first three and registration, the earliest removal is a revision on or after
  2027-07-28.
- **Auth:** Client ID Metadata Documents replace dynamic registration, issuer validation is
  required, and credentials are bound to the issuer.
- **Trace context** (`traceparent`) now has a defined place in `_meta`.

Related pieces:

- MCP Apps (`io.modelcontextprotocol/ui`) renders server UI in a host. It suits editors, not
  terminal harnesses, and Claude Code hides `ui://` resources in the CLI.
- The [registry](https://modelcontextprotocol.io/registry/about) says it is **still in preview**.
  vigil does not need it.
- The Python SDK is at 2.4.1 (2026-12-23) and supports 2026-07-28. Its own example pages mark
  [Events](https://github.com/modelcontextprotocol/python-sdk/blob/main/examples/stories/events/README.md)
  as "not yet implemented" and Tasks as "deferred". A Python hub would have to write Events by hand.

### Ways to wake or push to an agent

| Mechanism | Harness | Status | Limits |
|---|---|---|---|
| [Channels](https://code.claude.com/docs/en/channels-reference) (`notifications/claude/channel`) | Claude Code | EXPERIMENTAL (research preview), VERIFIED | Allowlisted plugin, or a development flag with a warning dialog. Session must be open. No acknowledgement. The server must negotiate a pre-2026-07-28 protocol |
| [MCP Events](https://code.claude.com/docs/en/mcp) | Claude Code | EXPERIMENTAL (`CLAUDE_CODE_EXPERIMENTAL_MCP_EVENTS=1`), VERIFIED | Interactive local terminal on a claude.ai plan. Stops after 20 responses without a user message, and at exit or `/clear` |
| MCP Events | opencode | SHIPPING, VERIFIED | Push only, feeding "automations". Payload is fenced as untrusted data |
| [Cross-session messaging](https://code.claude.com/docs/en/cross-session-messaging) | Claude Code | SHIPPING, on by default, VERIFIED | Local Unix socket per session, usable from scripts. Claude Code only. Cannot approve permissions. The receiver can hold or refuse |
| [App-server](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/app-server/README.md) `turn/start` | Codex | SHIPPING, VERIFIED | A Codex API, not MCP. The client must be connected to the app-server that owns the thread |
| Agent message board | Codex | In source, under development, off by default, VERIFIED | Codex agents only. Its README says it does not push or start turns |

Channels and MCP Events conflict: a channel server must speak the old protocol, and an Events
server must speak the new one. One Claude Code server entry cannot do both.

## 3. Harness by MCP client feature

Y = supported. N = documented or coded as unsupported. "nf" = not found. "exp" = flag or beta.
Cells are VERIFIED unless marked "?".

| Feature | Claude Code | Codex | Gemini CLI | Antigravity CLI | opencode | Goose | Pi | Grok Build | Aider |
|---|---|---|---|---|---|---|---|---|---|
| **Tools** | **Y** | **Y** | **Y** | **Y** | **Y** | **Y** | **Y** | **Y** | nf |
| stdio | Y | Y | Y | Y | Y | Y | Y | Y | nf |
| Streamable HTTP | Y | Y | Y | Y | Y | Y | Y | Y | nf |
| 2026-07-28 protocol | Y, with fallback | exp, off | N | nf | Y, with fallback | Y, with fallback | Y, as fallback | nf | nf |
| OAuth | Y | Y | Y | Y | Y | Y | Y | Y | nf |
| Resources (read) | Y | Y | Y | Y | Y | Y | Y | Y? | nf |
| Prompts | Y | nf | Y | nf | Y | Y | nf | Y? | nf |
| Tool list changes honored | Y | exp, off | Y | nf | Y | Y | Y | nf | nf |
| Progress | Y | logged only | Y | nf | nf | Y | resets timeout | nf | nf |
| Elicitation | Y, form and URL | Y | N | nf | Y, form and URL | Y | N | Y? | nf |
| Sampling | nf in docs | nf | N | nf | nf | nf | N | nf | nf |
| Roots | Y | nf | Y | nf | old protocol only | Y | Y | Y? | nf |
| Tasks extension | Y | in source, status unclear | N | nf | N | nf | nf | nf | nf |
| Events extension | exp | app-server API only | N | nf | Y, push | N | N | nf | nf |
| MCP Apps | N in CLI | exp, off | N | nf | nf | Y | nf | Y? | nf |

"Y?" for Grok Build: its feature table describes the Agents Window. The terminal docs confirm only
tools, stdio, HTTP, and OAuth.

**Reading:** tools over stdio or streamable HTTP is the only row that is solid everywhere MCP
exists. Resources come next, but the harness or the user usually decides when to read them.

Sources: the version table above, the [extension client matrix](https://modelcontextprotocol.io/extensions/client-matrix), and:

- Codex: [`protocol_mode.rs`](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rmcp-client/src/protocol_mode.rs),
  [`logging_client_handler.rs`](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rmcp-client/src/logging_client_handler.rs),
  [`features/src/lib.rs`](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/features/src/lib.rs)
- Gemini CLI: [`mcp-client.ts`](https://github.com/google-gemini/gemini-cli/blob/v0.74.1/packages/core/src/tools/mcp-client.ts)
- opencode: [`client.ts`](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/core/src/mcp/client.ts),
  [`event.ts`](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/core/src/automation/event.ts)
- Goose: [`client.rs`](https://github.com/aaif-goose/goose/blob/v1.64.0/crates/oi-kit-agent/src/mcp/client.rs)
- Pi: [`packages/mcp/README.md`](https://github.com/earendil-works/pi/blob/v1.11.0/packages/mcp/README.md)

### Gateways as an observation point

[agentgateway](https://github.com/agentgateway/agentgateway) (v1.8.1, 2026-12-01) and
[ContextForge](https://github.com/IBM/mcp-context-forge) (v1.1.4, 2026-12-22) are active.
`docker/mcp-gateway` is archived. A gateway sees only MCP traffic, so it misses built-in file edits,
shell commands, model calls, and permission prompts. Hooks and transcripts see more. Not recommended.

## 4. A2A

- v1.0.0 shipped on 2026-03-12, and v1.0.1 followed in May. The Python SDK is at 1.4.1 (2026-12-08). VERIFIED.
- The model is an HTTP service with an agent card, tasks, and push notification configs. It assumes
  each agent is an addressable server. A terminal harness on a laptop that sleeps is not one.
- [Gemini CLI remote agents](https://github.com/google-gemini/gemini-cli/blob/v0.74.1/docs/core/remote-agents.md)
  consume A2A through `@a2a-js/sdk` 0.3.11, which predates 1.0. Its `packages/a2a-server` calls itself experimental.
- No A2A client or server found in Codex, opencode, or Goose source, or in the Claude Code docs or binary.

Worth borrowing: the idea of a task with an explicit owner and a terminal state. Not the wire format.

## 5. Agent Client Protocol

### As a control channel: viable

A supervisor that is not an editor can be an ACP client. It gets `session/new`, `session/load`,
`session/prompt`, `session/cancel`, streamed `session/update`, and, most usefully,
`session/request_permission` with typed options (`allow_once`, `allow_always`, `reject_once`,
`reject_always`). That is a cross-harness approval gate. A Python SDK exists
([1.1.0](https://pypi.org/project/agent-client-protocol/), 2026-11-26). VERIFIED.

| Harness | ACP entry point | Kind |
|---|---|---|
| Gemini CLI | `gemini --acp` | Native |
| Antigravity CLI | `agy acp` | Native |
| opencode | `opencode acp` | Native, protocol v1 |
| Goose | `goose acp` | Native |
| Grok Build | `grok agent stdio` | Native |
| Claude Code | [claude-agent-acp](https://github.com/agentclientprotocol/claude-agent-acp) | Adapter over the Claude Agent SDK |
| Codex | [codex-acp](https://github.com/agentclientprotocol/codex-acp) | Adapter over the Codex app-server |
| Pi | `pi-acp`, community | Adapter |
| Aider | Not found | None |

### As an observation channel: not viable

- The only settled transport is stdio: the client starts the agent as its child, and the session
  ends with the pipe. Remote HTTP and WebSocket is a
  [draft RFD](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/rfds/streamable-http-websocket-transport.mdx).
- There is no attach method. Whether two connections may share a live session is
  [left to the agent](https://github.com/agentclientprotocol/agent-client-protocol/blob/main/docs/protocol/v2/session-setup.mdx).
- `opencode acp` starts a private server and does not join the shared background one.
- `session/load` works on stored sessions. codex-acp refuses a thread that another process is writing.

A session driven over ACP also has no terminal UI of its own, which conflicts with how vigil resumes sessions today.

### Why its vocabulary matters

ACP v2 reports session state as `running`, `idle`, `requires_action`, or `unknown`. That is the
best published wording for "this agent needs me", and OTel has no equivalent. v2 is a Preview, so
copy the words and do not depend on the schema.

## 6. OpenTelemetry GenAI conventions

### Status

The conventions left the core repository. The first standalone release is
[v0.1.0](https://github.com/open-telemetry/semantic-conventions-genai/releases), 2026-11-21. VERIFIED:

- **Nothing is stable.** Every attribute, span, metric, and event is marked `development`.
- v0.1.0 renamed things in common use, for example the `cache_creation` token attribute to
  `cache_write`. Fourteen more breaking fragments are already queued after it.
- Prompt, response, and tool content is opt-in and can be stored by reference.
- Separate MCP and A2A conventions exist, also in Development.

### Coverage of what vigil needs

| Need | Covered? | Name, or gap |
|---|---|---|
| Session identity | Yes | `gen_ai.conversation.id` |
| Agent name | Yes | `gen_ai.agent.name` |
| Agent run identity | **No** | `gen_ai.agent.id` means a hosted agent resource, not one run |
| Session to subagent to tool | Only as span nesting | Needs explicit parent ids in an event log |
| Model and provider | Yes | `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.provider.name` |
| Tokens | Yes | `gen_ai.usage.*`; `input_tokens` includes cached tokens |
| Tool calls | Yes | `gen_ai.tool.name`, `gen_ai.tool.call.id` |
| Hand-off | Partly | `gen_ai.transfer.mode` and `gen_ai.transfer.target.name`, for in-process transfers |
| Compaction | Yes | `gen_ai.conversation.compacted` |
| Harness name | **No** | Proposed in [#301](https://github.com/open-telemetry/semantic-conventions-genai/issues/301) |
| Waiting on a human | **No** | Proposed in [#159](https://github.com/open-telemetry/semantic-conventions-genai/issues/159) |
| Permission request and decision | **No** | Proposed in [#95](https://github.com/open-telemetry/semantic-conventions-genai/issues/95) |
| Session start and end | **No** | No proposal found |
| File lease | **No** | No proposal found |

### Spans are the wrong shape for a live view

A span is exported when it **ends**. A tool blocked on a person produces its span after the person
answers. Claude Code shows this: `claude_code.tool.blocked_on_user` is a span, and the
`tool_decision` event fires after the decision. OTel alone cannot answer "who needs me now".
Hooks, transcripts, and harness status output must supply that.

### Harness by OTel emission

| Harness | Metrics | Logs or events | Traces | How to enable | GenAI names? | Status |
|---|---|---|---|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/monitoring-usage) | Y | Y | Beta | `CLAUDE_CODE_ENABLE_TELEMETRY=1`; traces also need `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1` | Mostly `claude_code.*`; a few `gen_ai.*`, not usage | SHIPPING; traces EXPERIMENTAL. VERIFIED |
| [Codex](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/otel/README.md) | Y | Y | Y | `[otel]` in the config file | `codex.*`; only four `gen_ai.usage.*` | SHIPPING, VERIFIED |
| [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/v0.74.1/docs/cli/telemetry.md) | Y | Y | Y | Telemetry settings | `gemini_cli.*` plus older GenAI names | SHIPPING, VERIFIED |
| Antigravity CLI | nf | nf | nf | SDK docs mention trace export; nothing found for the CLI | Unknown | UNVERIFIED |
| [opencode](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/util/src/observability/otlp.ts) | nf | Y | Y | `OTEL_EXPORTER_OTLP_ENDPOINT` | Partial, older cache names | SHIPPING, VERIFIED |
| [Goose](https://github.com/aaif-goose/goose/blob/v1.64.0/crates/goose/src/otel/otlp.rs) | Y | Y | Y | OTLP over HTTP | **Closest**: `invoke_agent`, `chat`, `execute_tool` | SHIPPING, VERIFIED |
| Pi | N | N | N | Contracts package only, no exporter | Not applicable | Not shipping, VERIFIED |
| [Grok Build](https://docs.grok.com/build/agents-window/enterprise/opentelemetry-export.md) | Y | Y | N | Server-side, Enterprise plan, public HTTPS endpoint | `cursor.*` | SHIPPING, but unusable here. VERIFIED |
| Aider | nf | nf | nf | None | None | None found |

Privacy: Claude Code attaches `user.email` and account ids to its telemetry when signed in. Any
receiver must drop those fields before storing or forwarding.

### Cost of an OTLP receiver

Measured on Python 3.14.10 with `opentelemetry-proto` in a scratch environment:

- Importing the OTLP message classes added **4.0 MB** of memory on top of FastAPI and Uvicorn (39.1 MB).
- Decoding 1,000 synthetic log records (879 KiB) took **0.9 ms**.

Memory is therefore not the objection to OTLP. The objections are that it misses the waiting state,
that three harnesses emit nothing usable, and that sleeping laptops need a durable queue with
backfill. A full Collector adds another service (the release archives are 13 MB for the OTLP-only
build and 45 MB for the core one), and its running memory was not measured.

## 7. Adjacent efforts

| Effort | State on 2026-12-23 | For vigil |
|---|---|---|
| [AAIF](https://aaif.io/projects/) | Ten projects, including MCP, A2A, AGENTS.md, Agent Skills, Goose, and agentgateway | Watch its observability and identity groups |
| AG-UI | Active, agent to web frontend. Has a Claude Agent SDK integration; no terminal harness found | None |
| AGNTCY SLIM, OASF | Active messaging transport and agent schema; no harness found | None |
| ANP | v1.2, 2026-09-24. No harness found | None |
| Eclipse LMOS | Runtime repositories active; protocol repository not found (UNVERIFIED) | None |
| NLWeb | Last push 2026-08-11. Natural language to websites | None |
| OpenInference, OpenLLMetry | Active instrumentation for LLM libraries, not harnesses | None |
| Langfuse, Phoenix | Trace backends. Too heavy for the shared container, and not live state | None |
| Agent Trace | Code attribution RFC. Site is up; its GitHub repository returned 404 | Watch |
| [AGENTS.md](https://github.com/agentsmd/agents.md) | Widely read, unversioned | Place to tell agents to check the inbox |
| [Agent Skills](https://github.com/agentskills/agentskills) | Widely read, unversioned | Good carrier for the coordination protocol |
| [Agent Plugins](https://github.com/agentplugins/agent-plugins-spec) | Spec 1.1.0: packages skills, MCP servers, and hooks | Possible installer later; adoption not checked |
| Hooks | **No cross-harness standard.** OTel [#320](https://github.com/open-telemetry/semantic-conventions-genai/issues/320) compares them | One adapter per harness |
| Transcript interchange | **No settled standard.** An IETF draft, a GitHub draft spec, and converter tools exist (UNVERIFIED, search results only) | One parser per harness |

## 8. Notifications

- **Web Push** works from a self-hosted hub. The hub makes outbound requests to the browser vendor's
  push service ([RFC 8030](https://www.rfc-editor.org/rfc/rfc8030), VAPID in
  [RFC 8292](https://www.rfc-editor.org/rfc/rfc8292)), so Cloudflare Access is not in the delivery
  path. The user subscribes from the Access-protected page, which must be HTTPS with a service worker.
  On iOS the site must be [added to the Home Screen](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/).
  An expired Access login should only affect opening the notification (inferred, UNVERIFIED).
  `pywebpush` 2.5.0 is current.
- **[ntfy](https://docs.ntfy.sh/config/)** (v2.39.0) is the simplest option: one HTTP POST, plus phone apps. Self-hosting adds a
  service, and using the public server shares the message text with a third party.
- **Home Assistant** accepts a webhook trigger, which suits a household that already runs it.

Recommendation: one generic outbound webhook first, which covers ntfy and Home Assistant, then Web
Push. Send the state, the machine label, and a link. Never send prompt or transcript text.

## 9. Recommendation A: the event model

**Align names with OTel GenAI v0.1.0, take state words from ACP v2, and own the rest under `vigil.*`.**

1. **An append-only event log in SQLite, with current state derived from it.** Events can say "waiting
   since 14:02" while it is still true. Spans cannot.
2. **Record the mapping version** (`vigil.semconv = "genai-0.1.0"`). When a name changes upstream,
   change one mapping table. Do not let upstream renames force a database migration.
3. **Use explicit ids, not span nesting.** `vigil.agent.run.id` and `vigil.agent.run.parent_id` carry
   the hierarchy.
4. **Record how each fact is known.** `vigil.source` is `hook`, `transcript`, `status`, `otlp`, `acp`, or `mcp`.
   An inferred "waiting" must not look like a reported one.
5. **Separate observed time from received time**, because laptops sleep and backfill.
6. **Send vigil's own JSON batches to the hub**, extending the existing `/ingest` path. An OTLP/HTTP
   receiver on the dev machine can come later as one more input. OTLP export can also come later.

### Envelope, on every event

| Field | Meaning |
|---|---|
| `vigil.event.id` | Unique id, for idempotent backfill |
| `vigil.event.name` | One of the types below |
| `vigil.time.observed`, `vigil.time.received` | On the machine, and at the hub |
| `vigil.machine` | Configured label, not a host name |
| `vigil.harness.name`, `vigil.harness.version` | For example `claude-code`, `codex`, `opencode` |
| `gen_ai.conversation.id` | The harness's session id |
| `vigil.agent.run.id`, `vigil.agent.run.parent_id` | Main agent or subagent run |
| `vigil.source`, `vigil.semconv` | Evidence source, and mapping version |

### Event types

| # | Event | Key fields | Origin of the names |
|---|---|---|---|
| 1 | `session.started` | `vigil.project`, `vigil.session.origin` (new, resumed, forked) | vigil |
| 2 | `session.state_changed` | `vigil.session.state` (`running`, `idle`, `requires_action`, `unknown`), `vigil.waiting_on` (`permission`, `question`, `reply`) | ACP v2, plus vigil's existing labels |
| 3 | `session.ended` | `vigil.end.reason` | vigil |
| 4 | `agent.started` | `gen_ai.agent.name`, `gen_ai.request.model` | GenAI |
| 5 | `agent.finished` | `gen_ai.agent.name`, `error.type`, `vigil.duration_ms` | GenAI, OTel core |
| 6 | `turn.started` | `vigil.turn.id` | vigil |
| 7 | `turn.finished` | `vigil.turn.id`, `gen_ai.response.model`, `gen_ai.response.finish_reasons` | GenAI |
| 8 | `usage.recorded` | `gen_ai.provider.name`, `gen_ai.usage.input_tokens`, `.output_tokens`, `.cache_read.input_tokens`, `.cache_write.input_tokens` | GenAI |
| 9 | `tool.started` | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `vigil.tool.kind` (read, edit, execute, and so on) | GenAI, ACP tool kinds |
| 10 | `tool.finished` | `gen_ai.tool.call.id`, `vigil.tool.status` (`completed`, `failed`, `cancelled`), `error.type` | GenAI, ACP |
| 11 | `permission.requested` | `vigil.permission.id`, `gen_ai.tool.call.id`, `gen_ai.tool.name` | vigil |
| 12 | `permission.resolved` | `vigil.permission.id`, `vigil.permission.outcome` (`allow_once`, `allow_always`, `reject_once`, `reject_always`), `vigil.permission.decided_by` | ACP option kinds |
| 13 | `context.compacted` | `gen_ai.conversation.compacted` | GenAI |
| 14 | `handoff.changed` | `vigil.handoff.id`, `vigil.handoff.state` (offered, accepted, declined, done), `gen_ai.transfer.target.name` | GenAI in part |
| 15 | `lease.changed` | `vigil.lease.id`, `vigil.lease.resource`, `vigil.lease.state` (granted, released, expired), `vigil.lease.expires_at` | vigil |

Tool arguments, results, prompts, and messages are absent on purpose. If a view needs a short
label, the collector should produce a redacted, length-limited one.

**Strongest argument against:** the conventions are entirely in Development, renamed common fields
last month, and have more breaks queued. Harnesses do not follow them consistently, so every adapter
needs a mapping anyway. Private names would be shorter and would never break. **Why it still wins:**
the cost is one mapping table, the names already have careful definitions (such as whether input
tokens include cached ones), and exporting later stays cheap. If the mapping becomes a burden, drop
the names and keep the shape.

## 10. Recommendation B: the coordination surface

**Build an MCP server on the hub that needs only tools, with all state in SQLite. Treat waking an
agent as a separate, optional adapter.**

1. **Tools only.** For example `check_inbox`, `send_message`, `claim_task`, `offer_handoff`,
   `accept_handoff`, `acquire_lease`, `renew_lease`, and `release_lease`.
2. **Explicit handles in every call.** The current protocol has no sessions. Bind the caller to a
   machine and agent through its credential, not through a name the model supplies.
3. **Serve both protocol generations.** Codex still defaults to 2025-06-18, and Gemini CLI does not
   have 2026-07-28. Test both.
4. **Leases expire on their own**, because an agent or laptop can disappear. They are advisory: no
   protocol here stops a harness from writing a file.
5. **Treat messages as untrusted.** Return them as labeled data with the sender's identity. A message
   never grants a permission. opencode's fencing of event payloads is a useful model.
6. **Get agents to look.** A short skill or `AGENTS.md` instruction, plus a hook where one exists,
   prompts an inbox check at the start and end of a turn.
7. **Wake adapters, in order of evidence:** Claude Code's messaging socket (shipping, local, reached
   through the collector), then MCP Events for opencode, then Codex app-server. Claude Code channels
   and Claude Code MCP Events are for experiments only.
8. **ACP later, as the control tier**, for sessions vigil itself launches, with
   `session/request_permission` as the approval gate. It must stay off by default, behind the
   explicit authentication and allowlist that control needs.

**Do not adopt yet:** A2A; MCP Tasks, sampling, roots, logging, resource subscriptions, or Apps as
requirements; an MCP gateway; ACP v2 or its remote transport; Codex's message board.

**Strongest argument against:** MCP tools are pull-only. An idle agent never calls `check_inbox`, so
a mailbox can be correct and still coordinate nothing. ACP-owned sessions would be more reliable,
because the supervisor starts every turn and sees every permission request. **Why MCP still comes
first:** it works with the terminal sessions already in use, in every surveyed harness except Aider,
and adds no ability to launch or control an agent. The spike should measure how often agents check
the inbox unprompted. If that is poor and the wake adapters do not fix it, bring ACP forward.

## 11. Aspirational: do not build on

- **A2A between coding harnesses.** The spec is real; harness support is one pre-1.0 client.
- **"ACP can watch my running sessions."** It cannot.
- **ACP over HTTP or WebSocket.** Draft.
- **ACP v2 as a dependency.** Preview. Borrow the words only.
- **MCP Events as the only wake path.** Two harnesses, one behind a flag, and no Python SDK support.
- **Claude Code channels as a product feature.** Research preview, with an allowlist or a warning flag.
- **MCP sampling, roots, and logging.** Deprecated.
- **MCP resource subscriptions as notifications.** Replaced in the current revision, and support varies.
- **OTel GenAI as a stable schema.** Nothing in it is stable.
- **OTel names for waiting, permissions, or harness.** Proposals only.
- **OTel traces as a live status feed.** Spans arrive after the wait is over.
- **A standard hook format, or a standard transcript format.** Neither exists.
- **Codex's message board.** Under development and off by default.
- **IBM ACP and AGNTCY ACP.** Archived.

## 12. Open items for the spikes

1. Post to a real Claude Code session's messaging socket from a collector, idle and busy.
2. Connect one Python MCP server to Claude Code and a second harness, on both protocol generations.
3. Measure how often agents check the inbox with a skill alone, and with a hook.
4. Compare latency and completeness of Claude Code hooks, transcripts, and OTLP for one session.
5. Confirm Antigravity CLI telemetry and MCP details if it becomes a target.
6. Confirm Web Push through an Access-protected origin on a phone.
