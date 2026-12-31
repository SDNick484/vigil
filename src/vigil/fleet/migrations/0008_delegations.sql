-- What vigil delegate knows of its hand-offs (vigil.delegate.ledger). It holds ids, names of vigil's
-- own, and times: the task, its title, what a worker asks for, and the result are in the
-- delegation's folder, and nothing of these tables is sent anywhere.
CREATE TABLE delegations (
    id           TEXT PRIMARY KEY, -- as in vigil.delegate.workspace, and the id of the worker's run
    harness      TEXT NOT NULL,
    project      TEXT NOT NULL,
    kind         TEXT NOT NULL,
    parent_run   TEXT,             -- the lead's session, when one was found
    policy       TEXT NOT NULL,    -- a hash of [delegate] as it was then
    state        TEXT NOT NULL,    -- of the run: what became of the work is in the folder's record
    reason       TEXT,             -- why it is not finished, as one of vigil's own words
    started_at   TEXT NOT NULL,
    ended_at     TEXT,
    worker_pid   INTEGER,          -- also the worker's process group
    worker_start INTEGER,          -- when that process started, in clock ticks since the boot
    boot         TEXT              -- which boot that was
);

-- The requests that wait for the owner, and the answers. The command that runs the worker writes the
-- first, `vigil delegate answer` the decision, and the first decision counts.
CREATE TABLE delegation_requests (
    delegation TEXT NOT NULL REFERENCES delegations (id),
    number     INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    rule       TEXT NOT NULL,      -- which rule of the policy it failed, as one of vigil's own words
    asked_at   TEXT NOT NULL,
    allow      INTEGER,
    decided_by TEXT,               -- owner, timeout, or end
    decided_at TEXT,
    PRIMARY KEY (delegation, number)
);
