# ADR 0010: Delegation runs from the CLI, in an isolated clone

Status: Accepted (2026-12-23), with the design. Spike D ran it end to end: the lead was woken by
the command's exit, headless and interactive, and `CLAUDE_CODE_SESSION_ID` identifies the lead
session (the same value inside a subagent).

## Context

The lead needs a way to hand a task to a worker and get the result back. Three launch paths were
considered: a skill that shells out to the worker's CLI, the local service launching workers on an
HTTP request, or the CLI launching the worker itself.

Claude Code wakes a session when one of its background commands exits. MCP tools are pull-only and
have no standard way to wake an idle agent.

A git worktree shares the repository's `.git` directory. A worker must write there to commit, and
could plant a hook that later runs in the owner's own checkout.

## Decision

1. `vigil delegate run` is a CLI command. The lead starts it as a background command, and its exit
   wakes the lead.
2. **No HTTP route starts a delegation directly.**
3. The command itself is the worker's parent process. It checks policy, makes the workspace, drives
   the worker, records events, and prints the result.
4. The workspace is a fresh clone in vigil's data directory, with copied objects, no remote, and a
   new branch. It is not a worktree.
5. The task text arrives on standard input or from a file, never as an argument.
6. At the end vigil fetches the worker's branch into a hidden ref in the owner's repository and
   measures the change there. It never runs a build or a test in the workspace.
7. `take` makes a branch from the hidden ref. vigil never merges, pushes, or opens a pull request
   for a delegation.
8. A worker cannot delegate. Depth is one.
9. The command finds its lead from `CLAUDE_CODE_SESSION_ID`, then from its parent processes matched
   against Claude Code's registry. With no lead found, the run has no parent and is marked so.
10. The runner's record is the only source for a worker. The observe adapter skips that
    conversation.

## Consequences

- Starting a worker requires running a command as the owner's user, which any agent with a shell
  could already do with the worker's own CLI. One indirect path exists: the existing `/start` route
  can launch a Claude Code session whose prompt asks it to delegate. Claude Code's permissions and
  the policy still apply.
- A run ends if the lead's session ends.
- A clone lacks untracked files such as a virtual environment. The worker must set up what it
  needs, within its command allowlist.
- vigil gains a new kind of write: refs under `refs/vigil/`, and one branch on `take`. The project
  constraints must say so.
- Git commands that touch a workspace need hardening, proven by a test with a hostile workspace.

## Alternatives

- **A skill that runs `agy -p`.** No code, but no isolation or record, and plain headless mode
  denies tools quietly and still exits 0.
- **The service launches workers.** Runs survive the lead, but it creates a loopback route that
  starts agents.
- **A worktree.** Cheaper and familiar, but it gives the worker the shared `.git` directory.
