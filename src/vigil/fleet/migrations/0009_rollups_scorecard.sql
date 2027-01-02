-- What the scorecard (vigil.fleet.scorecard) needs of a run, beside what its rollup already has.

-- The kind of task that was handed off, and the last state of the hand-off before anything was said
-- of what became of the work: `handoff` holds only the last one.
ALTER TABLE rollups ADD COLUMN handoff_kind TEXT;
ALTER TABLE rollups ADD COLUMN handoff_result TEXT;
-- Requests that were answered with a denial. NULL: not known.
ALTER TABLE rollups ADD COLUMN denied INTEGER;

-- Hand-off events never expire, so the rollups there are can be filled in from them.
UPDATE rollups SET handoff_kind = (
    SELECT json_extract(attrs, '$."vigil.handoff.kind"') FROM events
    WHERE events.machine = rollups.machine AND events.run = rollups.run
    AND name = 'handoff.changed' AND json_extract(attrs, '$."vigil.handoff.kind"') IS NOT NULL
    ORDER BY observed_at DESC, seq DESC LIMIT 1
), handoff_result = (
    SELECT json_extract(attrs, '$."vigil.handoff.state"') FROM events
    WHERE events.machine = rollups.machine AND events.run = rollups.run
    AND name = 'handoff.changed'
    AND json_extract(attrs, '$."vigil.handoff.state"') NOT IN ('taken', 'discarded', 'expired')
    ORDER BY observed_at DESC, seq DESC LIMIT 1
) WHERE handoff IS NOT NULL;

-- Only where no detail of the run was deleted yet. Of the others it stays unknown.
UPDATE rollups SET denied = (
    SELECT count(*) FROM events
    WHERE events.machine = rollups.machine AND events.run = rollups.run
    AND name = 'permission.resolved'
    AND json_extract(attrs, '$."vigil.permission.outcome"') = 'denied'
) WHERE folded_to IS NULL;
