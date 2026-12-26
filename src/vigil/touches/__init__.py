"""Touches: which files, and which lines of them, the agents on this machine read and edit.

A touch is local data and not an event: it holds a path, which `vigil.fleet` never may. So
nothing that sends events or sessions (`vigil.fleet.outbox`, `vigil.push`) or that a hub runs may
import this package. Decision: `docs/adr/0018-touches-stay-local.md`.

`vigil.touches.share` alone sends any: the map of the repositories in `[hub] maps`, to the hub.
Decision: `docs/adr/0019-listed-repositories-on-the-hub.md`."""
