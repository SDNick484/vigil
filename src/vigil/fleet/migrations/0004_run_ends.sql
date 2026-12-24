-- For the stretches of a run that ended and went on: its ends, and the first event after each.
CREATE INDEX events_ended ON events (machine, run, observed_at)
    WHERE name IN ('session.ended', 'agent.finished');
CREATE INDEX events_run ON events (machine, run, observed_at);
