# ADR 0007: Server-sent events and a layout computed on the server

Status: Accepted (2026-12-23), with the design. The look of the page is decided by spike C, not here.

## Context

vigil's pages are static lists that change on reload. The frontend is Jinja2, vendored htmx, and a
little inline script, with no build step and no browser tests. The live view must run on a phone
through the access proxy and on loopback with no hub.

The scale is small: 1 or 2 live runs for 87% of active time, a peak of 11, and one session that
accumulated 48 finished subagents.

The request guard does not check `Origin` on a WebSocket from loopback, so a page from another site
could open one to the local service.

## Decision

1. A server-sent event stream announces changes: a cursor and the ids that changed. It supports
   `Last-Event-ID`. Polling the same cursor is built in as the fallback.
2. The page fetches a ready layout from a second endpoint. **The layout is a pure function on the
   server**, and the browser only draws and animates.
3. One vendored ES module per view, SVG for drawing, and no framework, bundler, or CDN.
4. New pages send a strict content security policy and contain no inline script.
5. The same endpoints exist on the collector and the hub.
6. Scrubbing is a time window on the layout endpoint.

## Consequences

- The layout is tested in pytest, with no browser in CI.
- The JavaScript stays small enough to read in one sitting.
- Each change costs one extra request. At this scale that is cheap.
- A much larger fleet would need the layout to move to the browser. That is not the owner's case.

## Alternatives

- **WebSockets.** Two-way traffic is not needed, and the guard has the gap described above.
- **A frontend framework with a build step.** Adds a toolchain to a project that has none.
- **Canvas.** Faster for thousands of marks, harder to make accessible, and not needed here.
- **htmx fragment swaps for everything.** Good for the lists, poor for an animated drawing.
