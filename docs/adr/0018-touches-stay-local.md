# ADR 0018: File touches are local data, not events

Status: Accepted (2026-12-25), by the owner. ADR 0019 changes points 3 and 5 for the repositories
that a machine lists for its hub.

## Context

The live page says that an agent is running a tool, and not where in the code it is. A map of a
repository that lights the files, and the lines in them, that agents read and edit needs paths and
line numbers. Events have neither, on purpose (ADR 0012): they go to the hub, and the hub sits
behind a proxy that can read its traffic.

The call id is already in `tool.started` and `tool.finished`, so a path kept elsewhere can be
joined to its events without changing them.

## Decision

1. A **touch** is one use of a file by one tool call: when, the harness, the session, the run, the
   call id, the path, the operation, the lines if they are known, and whether the call succeeded.
   It never holds a line's text, a search pattern, or a command.
2. **A touch is not an event.** Rule 1 of the event model stands as it is: events carry no paths.
3. Touches are kept on the dev machine, in a database of their own, `touches.db`. They are not in
   `fleet.db`, whose schema the hub shares and whose events go to the outbox. The outbox and the
   push client do not import the code that reads them.
4. They are kept for 24 hours. `fleet.touches = false` turns them off and deletes the file, and
   so does turning the fleet view off. With the fleet view on, they are on.
5. The map, `/map`, exists on the dev machine only. A hub answers 404 for it, links to it nowhere,
   and creates no `touches.db`.
6. The map may mark a file that two agents touched. That is a fact on a picture: there are no
   locks, leases, or warnings, which stay non-goals.

## Consequences

- The owner cannot see the map from a phone through the hub. The hub never had what it would need.
- A credential that may open a dev machine's pages can see the names of the files its agents use.
  The session pages of the same machine already show more than that.
- `touches.db` says which files were worked on in the last day to anything that runs as the owner's
  user. So do the harness's own transcripts, which hold the contents as well.
- What a harness does not report cannot be drawn. Most of what an agent reads through a shell has
  to be worked out from the command, and a command that is not understood for certain is left out.

## Alternatives

- **Paths as event attributes, dropped before sending.** One mistake in a filter would send them.
  Events that never hold a path need no filter.
- **A table in `fleet.db`.** The hub would have the table too, and one query without a condition
  would mix the two.
- **No store: read the transcripts when the page asks.** Nothing is kept, but every page load would
  read a day of transcripts again.
- **Hashed paths, sent to the hub.** The hub could count files and not name them, and a map without
  names is of no use. The hash of a common path is easily guessed.
