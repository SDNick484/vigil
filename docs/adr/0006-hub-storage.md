# ADR 0006: Hub history in SQLite, with detail that expires

Status: Accepted (2026-12-23), with the design.

## Context

The hub keeps one JSON snapshot per machine and no history. The always-on host is small and shared.
The deploy tool copies the whole data directory before every deploy and keeps five copies, so the
size of the hub's data is multiplied by five on disk.

One machine's real history gives the scale: 14 to 28 MB of stripped events per 30 days, 52 MB at
the busiest observed rate, and a peak of about 7 events a second.

## Decision

1. One SQLite file in the existing data directory, in WAL mode, with a small page cache.
2. Tables for events, current run state, per-run rollups, machine cursors, and the audit copy.
3. **Detail expires after 30 days.** A run's rollup is written first and kept until the owner
   deletes it.
4. Migrations are numbered files, applied when the database is opened, as the index does today,
   and only ever add. The collector and the hub share one schema.
5. `vigil doctor` warns when the database passes 250 MB.
6. The JSON snapshots stay for the existing session pages.

## Consequences

- Two machines fit in roughly 120 MB of detail, and the deploy snapshots stay small.
- A year from now the hub still knows every run happened, how long it took, and what it cost, after
  the machine's own transcripts are gone.
- Scrubbing the live view works for the last 30 days only.
- A rollback meets a schema that is the same or newer, never one with something missing.

## Alternatives

- **Keep everything.** About 1.25 GB a year for two machines at the busiest rate, times five
  snapshots. Too much for the host.
- **Exclude the database from deploy snapshots.** Keeps history large but gives up rollback for
  schema changes.
- **A separate database server.** Not justified at this scale, and against the owner's preference
  for SQLite.
