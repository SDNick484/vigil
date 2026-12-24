-- The fleet store (fleet.db), the same on a collector and a hub. Times are ISO 8601 strings in UTC
-- with microseconds, so they sort and compare as text.

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE events (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    machine         TEXT NOT NULL,
    id              TEXT NOT NULL,
    name            TEXT NOT NULL,
    observed_at     TEXT NOT NULL,
    received_at     TEXT,          -- NULL for a collector's own events
    harness         TEXT NOT NULL,
    harness_version TEXT,
    session         TEXT NOT NULL,
    run             TEXT NOT NULL,
    parent_run      TEXT,
    source          TEXT NOT NULL,
    semconv         TEXT NOT NULL,
    attrs           TEXT NOT NULL, -- a JSON object
    UNIQUE (machine, id)
);

CREATE INDEX events_observed ON events (observed_at);
CREATE INDEX events_state ON events (machine, run, observed_at)
    WHERE name = 'session.state_changed';

-- One row per agent run, derived from its events.
CREATE TABLE runs (
    machine       TEXT NOT NULL,
    run           TEXT NOT NULL,
    session       TEXT NOT NULL,
    parent_run    TEXT,
    harness       TEXT NOT NULL,
    label         TEXT,
    kind          TEXT NOT NULL,
    depth         INTEGER NOT NULL,
    model         TEXT,
    started_at    TEXT NOT NULL,
    ended_at      TEXT,
    last_event_at TEXT NOT NULL,
    state         TEXT NOT NULL,
    waiting_on    TEXT,
    state_source  TEXT NOT NULL,
    state_at      TEXT NOT NULL,   -- '' until a state event arrives, so that any time is newer
    PRIMARY KEY (machine, run)
);

-- For the runs of a window: of those with no end, the ones heard from in it, and the ones in a
-- state that lasts. Either serves those that ended in it.
CREATE INDEX runs_ended ON runs (ended_at, last_event_at);
CREATE INDEX runs_state ON runs (ended_at, state);

-- How far a hub has taken each machine's events, per store of that machine (its epoch).
CREATE TABLE cursors (
    machine    TEXT NOT NULL,
    epoch      TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (machine, epoch)
);

-- How far a collector has read each of its sources.
CREATE TABLE sources (
    key      TEXT PRIMARY KEY,
    size     INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    "offset" INTEGER NOT NULL
);
