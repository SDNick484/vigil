-- One row for each file, and each stretch of its lines, that a tool call used (vigil.touches.store).
CREATE TABLE touches (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    harness    TEXT NOT NULL,
    session    TEXT NOT NULL,
    run        TEXT NOT NULL,
    call_id    TEXT NOT NULL,
    path       TEXT NOT NULL,
    op         TEXT NOT NULL,
    first_line INTEGER,          -- from 1; NULL, as is last_line, when the lines are not known
    last_line  INTEGER,
    ok         INTEGER           -- 1 or 0; NULL while the call runs
);

-- By the call and not the session: a forked session's file begins with copies of its source's calls.
CREATE UNIQUE INDEX touches_once
    ON touches (harness, call_id, path, op, ifnull(first_line, 0), ifnull(last_line, 0));

CREATE INDEX touches_by_time ON touches (ts);
