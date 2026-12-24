# ADR 0005: A collector outbox that the hub's cursor drives

Status: Accepted (2026-12-23), with the design.

## Context

Dev machines sleep, sometimes for days. The hub is deployed automatically and can roll back to a
data snapshot, losing what arrived after it. Claude Code appears to delete local transcripts after
about 30 days. Today's push holds only the newest snapshot in memory, so intermediate states are
lost whenever a machine is offline.

The existing ingest channel is sound: a per-machine credential, body limits, strict parsing,
heartbeat, and back-off.

## Decision

1. The collector writes events to a table with an increasing sequence number, in a database of its
   own (`fleet.db`) that is never rebuilt with the index. That table is the outbox.
2. The collector posts batches to a new endpoint beside the existing ones, with the same `push`
   credential.
3. The hub inserts and ignores ids it already holds. It keeps the highest sequence number it has
   received for that machine and epoch in a row of its own, and answers with it.
4. **The collector sets its cursor to the hub's answer, forwards or backwards.** A hub that rolled
   back answers with a lower number and is resent what it lost.
5. An epoch id marks one lifetime of `fleet.db`. A new file starts a new epoch. Stable event ids
   prevent duplicates across epochs.
6. The collector keeps events for 45 days and warns when unsent events pass 14 days.
7. The snapshot push and heartbeat are unchanged.

## Consequences

- A sleeping laptop loses nothing if it reaches the hub within the retention window.
- A hub rollback is repaired by the machines with no manual step.
- The hub must be upgraded before the machines. An old hub answers 404, and the collector waits.
- The hub is repaired from the machines for the last 45 days only. Rollups older than that exist
  only at the hub, so its deploy snapshots are their only backup.
- `fleet.db` holds records that cannot be read again from a transcript: delegations, decisions,
  and the audit log. A dev machine should back it up.

## Alternatives

- **OTLP with a collector process.** Another service on a small host, and no answer to rollback.
- **Send-and-forget with at-least-once retries.** Simpler, but it cannot repair a hub rollback.
- **The hub pulls from machines.** Rejected: the hub must never contact a machine.
