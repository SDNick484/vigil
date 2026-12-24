# ADR 0012: Content stays on the machine; redaction at the collector

Status: Accepted (2026-12-23), with the design.

## Context

The audit found that vigil sends text to the hub with no redaction: working directories, transcript
paths that contain the home directory, prompt and reply snippets, notes, and links. A credential
pasted at the start of a prompt reaches the hub's disk. The hub sits behind a third-party proxy
that can read its traffic.

Some harness outputs also carry account identity: the account email in Antigravity's status line
data, and in Claude Code's telemetry.

## Decision

1. **Events carry no content at all**: no prompts, replies, tool arguments, results, paths, or
   commands.
2. Redaction happens on the collector before anything is queued. The hub is never trusted to
   redact.
3. A setting, `hub.share`, governs the existing snapshot: `snippets` (today's behavior, and the
   default), `titles`, or `none`.
4. Every string that leaves passes a scrubber: home directory paths become `~`, and text shaped
   like a credential is replaced.
5. A project is sent as the repository's folder name, never its path.
6. A delegation's title, task text, the worker's summary, and the run log never leave the machine.
   The hub gets the task's hash and its kind.
7. Adapters drop account identity fields and never store them.

## Consequences

- From events, a compromised hub or proxy learns what ran, when, and at what cost, and none of what
  was said. At the default `snippets` level the snapshot still gives it short prompt and reply text.
- The default keeps the session pages on the hub looking as they do today. The owner can tighten it
  with one setting.
- The scrubber is a safety net and not a guarantee, which is why rule 1 does not rely on it.
- Views on the hub can show only names and numbers.

## Alternatives

- **Default to `none`.** Safer, but it would blank the hub's session pages the owner uses today.
- **Redact at the hub.** The text would already have crossed the proxy.
- **Encrypt content for the browser only.** A key management problem out of proportion to a
  one-person tool.
