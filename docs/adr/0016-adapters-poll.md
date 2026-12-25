# ADR 0016: Adapters poll; file watching is an optimization, never a dependency

Status: Accepted (2026-12-23). Made while building, from spikes A and B, under the owner's
instruction to make reasonable calls and record them.

## Context

The design assumed the collector would learn about changes from the existing file watcher. Two
spikes measured it on a development machine whose home directory is on a Windows drive under WSL2.
inotify accepted every watch and delivered no events, for writes from Linux and from Windows. The
failure is silent. The `watchfiles` library hides it by switching to polling the whole tree on
WSL, which cost about 8.5% of a core for 481 files.

Polling only what is live was cheap and fast. At 250 ms, a throwaway collector saw 63 of 63
expected events a median of 186 ms after they happened, for 0.4% to 1.5% of a core.

## Decision

1. The collector polls. It reads each harness's live-state source and the files of live sessions
   about twice a second, and sweeps the whole tree at start, every few minutes, and whenever the
   existing watcher reports a scan.
2. A file watcher may shorten the delay where it works. Nothing depends on it.
3. Registry files whose process is gone are skipped before anything else, because most of them
   are stale.
4. Intervals are constants in one place, so they can be tuned from measurements.

## Consequences

- The same code path runs on every machine, including the laptop, where inotify is expected to work
  and has not been measured with a real harness home.
- A state that begins and ends between two polls is missed. The 2 second debounce on waiting states
  already ignores such flickers.
- A live page is at most about half a second behind, plus the outbox and the stream.
- vigil's existing watcher probably pays the whole-tree polling cost on WSL today. That is a
  separate issue.

## Alternatives

- **Rely on the watcher.** Silent failure on one of the owner's two machines.
- **Hooks.** About 0.1 seconds faster, the owner must install them, and they have gaps of their own
  (no signal when a prompt closes, none for a denied tool).
- **Claude Code's telemetry.** It never reports a start, lags by seconds, and carries the account's
  email address.

## Amendment (2026-12-25)

Point 1 said the collector sweeps whenever the watcher reports a scan. Measured on both of the
owner's machines, that was a sweep once in 30 seconds while any session wrote, since the watcher
scans for every change. Now only a scan of every transcript asks for a sweep. Between those, the
watcher hands the collector the files it saw change, and the collector reads the ones its live
pass does not read, without listing anything. The collector still depends on no watcher: a file
it is not told of is read by the next sweep, every few minutes.
