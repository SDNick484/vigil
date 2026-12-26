-- The map data that machines send to this hub (vigil.maps.store). Everything here is deleted within
-- a day.
CREATE TABLE machines (
    machine     TEXT PRIMARY KEY,
    base        TEXT NOT NULL,   -- names this state of the data; a message without it begins again
    received_at TEXT NOT NULL,
    harnesses   TEXT NOT NULL    -- JSON: what each harness tells of a file
);

CREATE TABLE repositories (
    id      INTEGER PRIMARY KEY,
    machine TEXT NOT NULL REFERENCES machines (machine) ON DELETE CASCADE,
    name    TEXT NOT NULL,
    listing TEXT NOT NULL,       -- names the list in `files`, as the machine does
    files   TEXT NOT NULL,       -- JSON: [[path, size], ...]
    changed TEXT NOT NULL,       -- JSON: [path, ...], those that are not committed
    UNIQUE (machine, name)
);

-- One row for each file, and each stretch of its lines, that a tool call used.
CREATE TABLE uses (
    seq         INTEGER PRIMARY KEY,
    repository  INTEGER NOT NULL REFERENCES repositories (id) ON DELETE CASCADE,
    ts          TEXT NOT NULL,   -- never later than received_at
    received_at TEXT NOT NULL,
    harness     TEXT NOT NULL,
    run         TEXT NOT NULL,
    call_id     TEXT NOT NULL,
    path        TEXT NOT NULL,   -- from the repository's top folder
    op          TEXT NOT NULL,
    first_line  INTEGER,         -- from 1; NULL, as is last_line, when the lines are not known
    last_line   INTEGER,
    ok          INTEGER,         -- 1 or 0; NULL while the call runs
    total       INTEGER          -- how many lines the file had; NULL when that is not known
);

CREATE UNIQUE INDEX uses_once ON uses (
    repository, harness, call_id, path, op, ifnull(first_line, 0), ifnull(last_line, 0)
);

CREATE INDEX uses_by_time ON uses (repository, ts);

-- Counts the messages that changed something, for the pages that wait for one.
CREATE TABLE revision (number INTEGER NOT NULL);
INSERT INTO revision (number) VALUES (0);
