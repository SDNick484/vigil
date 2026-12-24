-- What stays of a finished run once its events have expired, and how much each machine has stored.

CREATE TABLE rollups (
    machine            TEXT NOT NULL,
    run                TEXT NOT NULL,
    harness            TEXT NOT NULL,
    model              TEXT,
    started_at         TEXT NOT NULL,
    ended_at           TEXT NOT NULL,
    tools              TEXT NOT NULL,    -- a JSON object: calls started, per tool kind
    input_tokens       INTEGER NOT NULL,
    output_tokens      INTEGER NOT NULL,
    cache_read_tokens  INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL,
    handoff            TEXT,             -- the last state of the run's hand-off
    states             TEXT NOT NULL,    -- a JSON object: seconds per state
    folded_to          TEXT,             -- the detail from before this time is, or may be, deleted
    folded             TEXT,             -- a JSON object: what that detail adds to the totals above
    PRIMARY KEY (machine, run)
);

-- About how many bytes of the file each machine's events take, kept by the triggers. 220 is what an
-- event takes besides the text in its row: its index entries, and the pages' free space (measured).
CREATE TABLE event_sizes (
    machine TEXT PRIMARY KEY,
    events  INTEGER NOT NULL,
    bytes   INTEGER NOT NULL
);

INSERT INTO event_sizes (machine, events, bytes)
SELECT machine, count(*), sum(
    220 + length(machine) + length(id) + length(name) + length(observed_at)
    + coalesce(length(received_at), 0) + length(harness) + coalesce(length(harness_version), 0)
    + length(session) + length(run) + coalesce(length(parent_run), 0) + length(source)
    + length(semconv) + length(attrs)
) FROM events GROUP BY machine;

CREATE TRIGGER events_size_added AFTER INSERT ON events BEGIN
    INSERT INTO event_sizes (machine, events, bytes) VALUES (NEW.machine, 1,
        220 + length(NEW.machine) + length(NEW.id) + length(NEW.name) + length(NEW.observed_at)
        + coalesce(length(NEW.received_at), 0) + length(NEW.harness)
        + coalesce(length(NEW.harness_version), 0) + length(NEW.session) + length(NEW.run)
        + coalesce(length(NEW.parent_run), 0) + length(NEW.source) + length(NEW.semconv)
        + length(NEW.attrs))
    ON CONFLICT (machine) DO UPDATE SET events = events + 1, bytes = bytes + excluded.bytes;
END;

CREATE TRIGGER events_size_removed AFTER DELETE ON events BEGIN
    UPDATE event_sizes SET events = events - 1, bytes = bytes - (
        220 + length(OLD.machine) + length(OLD.id) + length(OLD.name) + length(OLD.observed_at)
        + coalesce(length(OLD.received_at), 0) + length(OLD.harness)
        + coalesce(length(OLD.harness_version), 0) + length(OLD.session) + length(OLD.run)
        + coalesce(length(OLD.parent_run), 0) + length(OLD.source) + length(OLD.semconv)
        + length(OLD.attrs))
    WHERE machine = OLD.machine;
END;
