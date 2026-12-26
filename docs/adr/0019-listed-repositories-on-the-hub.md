# ADR 0019: The map of a listed repository goes to the hub

Status: Accepted (2026-12-25), by the owner. It changes points 3 and 5 of ADR 0018 for the
repositories it is about, and nothing else there.

## Context

The map exists on the dev machine only (ADR 0018), so the owner cannot open it from a phone, or
while the machine is off. The hub never connects to a machine (ADR 0009), so the machine has to send
what the map needs. That is the first time that file paths leave a machine on purpose.

## Decision

1. A machine sends map data to its hub for the repositories listed one by one in its config,
   `[hub] maps`. The default is none. There is no wildcard, and `hub.share` has no part in it.
2. What is sent: the folder's name, the files that git lists, with their sizes, which of them are
   not committed, and each use of one of them: when, by which run and call, the operation, the lines,
   how many lines the file has, and whether the call succeeded. File contents, search patterns, and
   commands are never sent.
3. **A use is sent only when git lists its file.** Nothing is said of an ignored file, such as
   `.env`, or of one outside the repository. A path that the scrubber would change is left out.
4. Touches still are not events. Rule 1 of the event model stands, and map data does not go through
   the event outbox. One module reads touches to send them, and a test names it.
5. The hub keeps the data in a file of its own, for 24 hours by its own clock, and only for machines
   in its config. A repository that leaves a machine's list leaves the hub with the next message.
6. The hub draws from this plain data (`vigil.maps`). It never runs git, and still creates no
   `touches.db`.
7. A `read` token gets no map on a hub either.

## Consequences

- Whoever runs the hub, and the proxy that ends TLS in front of it, can read the file names of a
  listed repository. The owner accepts this for each repository by listing it.
- The name of a file that is not tracked and not ignored is sent too, because git lists it.
- git runs while agents work in a listed repository, and not only while a page asks. The sender
  limits how often.
- The hub shows the last map of a machine that is off, with its age, for up to 24 hours.
- The map on the machine and the one on the hub can differ: the first also names the files that git
  does not list.

## Alternatives

- **The hub's page links to each machine's own map.** Nothing leaves the machine, but the map is out
  of reach away from the LAN, and while the machine is off.
- **All repositories, with a list of exceptions.** A repository that somebody forgets to except
  would be sent. One that somebody forgets to list is not.
- **Through the event log.** Events would have to hold paths, and are kept for months.
- **Encrypted, so that the hub and the proxy cannot read it.** The browser would need a key that the
  hub never sees, on every device, and would have to compute the layout, which the server does now.
  It would also hide the data from the checks on what a hub accepts. It can be added later: the
  owner would trade a setup step on each device for it.
