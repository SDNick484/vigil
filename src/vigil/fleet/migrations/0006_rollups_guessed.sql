-- Whether `ended_at` is a guess: the time of the newest event of a run that never got an end, and was
-- quiet for longer than events are kept (vigil.fleet.retention). The run's own row still has no end.
ALTER TABLE rollups ADD COLUMN guessed INTEGER NOT NULL DEFAULT 0;
