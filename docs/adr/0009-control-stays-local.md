# ADR 0009: Control stays on the dev machine; the hub only observes

Status: Accepted (2026-12-23), with the design.

## Context

Anything that can start or message an agent is remote code execution by another name. The hub is
reachable from the internet through an access proxy, which ends TLS and can read the traffic. The
audit found that vigil has one `full` scope for both looking and acting, that loopback needs no
credential, and that there is no audit log.

## Decision

1. Four tiers: **observe**, **local control** (what vigil does today), **delegate**, and
   **approve**.
2. **The hub has observe only.** In hub mode the delegate command refuses to run, launcher code is
   not imported, and no route starts, answers, or messages anything. A test lists the hub's routes
   to prove it.
3. Delegation and approval exist only on a dev machine. They are not forwarded through peers. The
   existing forwarding of resume and review between peers is unchanged.
4. A new `observe` credential scope can open pages and the stream and can send nothing.
5. An audit log records every delegation step and every local control action, with a hash chain,
   and is copied to the hub as events. The copy is tamper-evident for rows the hub has received,
   and no more than that.
6. Data flows one way. The hub never contacts a machine.

## Consequences

- A compromise of the hub or the proxy exposes metadata and gives no way to run anything.
- The owner cannot approve a worker's request from a phone through the hub in v1. A worker that
  needs the owner waits until the owner is at the machine, or times out.
- Someone who should only look can be given `observe` instead of `full`.
- The existing loopback rule for resume and start is unchanged, and the design asks the owner
  whether to tighten it.

## Alternatives

- **Commands relayed through the hub.** Convenient from a phone, but it makes the internet-facing
  host a path to code execution on every dev machine. If it is ever added, it needs its own design.
