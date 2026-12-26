-- Whether a run was ever listed as running: a state event of it came from the session registry.
-- The live pass asks twice a second which runs have ended (vigil.fleet.store.idle_sessions), and
-- runs that were never listed have no end and collect, so it must not look at each one's events.
ALTER TABLE runs ADD COLUMN listed INTEGER NOT NULL DEFAULT 0;

-- A run whose events expired is known only by its own row.
UPDATE runs SET listed = 1 WHERE state_source = 'registry' OR EXISTS (
    SELECT 1 FROM events WHERE name = 'session.state_changed'
    AND events.machine = runs.machine AND events.run = runs.run AND source = 'registry'
);

-- Only the runs the two queries return, so neither grows with those they leave out.
-- `state_source` covers a row written by a vigil that did not know `listed`.
CREATE INDEX runs_listed ON runs (machine, harness, run)
    WHERE ended_at IS NULL AND state = 'idle' AND run = session
    AND (listed OR state_source = 'registry');
CREATE INDEX runs_stateless ON runs (machine, harness, run)
    WHERE ended_at IS NULL AND state = 'unknown' AND run = session AND state_at = '';
