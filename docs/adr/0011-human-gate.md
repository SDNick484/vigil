# ADR 0011: The human gate: policy at hand-off, the owner at the edges

Status: Accepted (2026-12-23). The owner chose this in the brainstorm, from three options.

## Context

The brief requires human approval gates for anything that launches an agent. The owner also works
in automatic permission mode and saw three permission prompts in a month. A prompt on every
hand-off would become the most frequent prompt of the day and defeat the purpose.

## Decision

1. Delegation is off until the owner enables it in vigil's config.
2. The owner enables each repository and harness pair once, in an allowlist, with the commands a
   worker may run there.
3. A hand-off inside that policy starts without asking.
4. A worker's request is answered by policy when it is a read or an edit inside the workspace, or,
   **for a contained worker only**, a command on the allowlist (ADR 0015).
5. **Any other request waits for the owner.** It appears in "needs you" and is denied when its
   timer runs out.
6. The owner answers at a terminal. A web button exists only where a login is already configured,
   and needs that login session even on loopback.
7. Nothing a worker produces reaches the owner's branch until the lead takes it and the owner's
   normal review passes.
8. Limits apply to every run: two at a time, 30 minutes each, by default.

## Consequences

- Hand-offs flow without interrupting the owner.
- A worker that asks for something unusual stalls until the owner is at the machine.
- The policy file is the gate, and any process running as the owner can edit it. The policy's hash
  is recorded with every run, so a change is visible afterwards. It is not prevented.
- "Inside the workspace" is only as strong as the containment vigil puts around the worker, which
  is untested with `agy`.

## Alternatives

- **Approve every hand-off.** Safest, and unusable in practice.
- **Policy only.** Fully unattended: anything outside policy is denied and noted. Rejected by the
  owner because some tasks would come back half done.
