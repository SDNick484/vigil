-- What vigil did and was asked to do on this machine (vigil.fleet.audit). A row is never changed or
-- deleted by vigil, and each holds the hash of the one before it. Empty on a hub, which does
-- nothing of the kind: it holds the machines' copies in `events`.
CREATE TABLE audit (
    seq       INTEGER PRIMARY KEY, -- 1, 2, 3, with no gap
    at        TEXT NOT NULL,
    actor     TEXT NOT NULL,       -- how the request was let in, never a credential
    action    TEXT NOT NULL,
    targets   TEXT NOT NULL,       -- a JSON object of ids, and a project's name
    policy    TEXT NOT NULL,       -- a hash of the settings the action ran under
    outcome   TEXT NOT NULL,
    prev_hash TEXT NOT NULL,       -- '' in the first row
    hash      TEXT NOT NULL        -- over every other column
);
