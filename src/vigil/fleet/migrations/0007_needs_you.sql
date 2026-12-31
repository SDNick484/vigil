-- For the list of runs that need the owner (vigil.fleet.needs), which every open live page asks for
-- after each change.

-- What still runs in the background of a session whose turn is over, by its last state event: a
-- number that is at least 1 when something does.
ALTER TABLE runs ADD COLUMN background INTEGER NOT NULL DEFAULT 0;

-- The runs that a run started.
CREATE INDEX runs_parent ON runs (machine, parent_run) WHERE parent_run IS NOT NULL;

-- The last ended turn of a run, the few events that are looked up by name, and the ends that say
-- that a run failed.
CREATE INDEX events_turns ON events (machine, run, observed_at) WHERE name = 'turn.finished';
CREATE INDEX events_needs ON events (name, machine, observed_at) WHERE name IN (
    'permission.requested', 'permission.resolved', 'handoff.changed', 'machine.resumed'
);
CREATE INDEX events_failed ON events (machine, run, observed_at)
    WHERE name IN ('session.ended', 'agent.finished')
    AND json_extract(attrs, '$."error.type"') IS NOT NULL;
