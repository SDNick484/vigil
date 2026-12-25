"""Touches: which files, and which lines of them, the agents on this machine read and edit.

A touch is local data and not an event: it holds a path, which `vigil.fleet` never may, and nothing
here is ever sent. So nothing that sends (`vigil.fleet.outbox`, `vigil.push`) or that a hub runs may
import this package. Decision: `docs/adr/0018-touches-stay-local.md`."""
