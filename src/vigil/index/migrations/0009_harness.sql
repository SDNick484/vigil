-- Sessions of more than one harness (#110). A session id is unique only within its harness, so
-- every table keyed by session id gets `harness`, and the key is the pair. What is indexed so far
-- is Claude Code's.
--
-- SQLite cannot change a primary key, so each table is made again beside the old one and filled
-- from it. The old tables that refer to `sessions` are dropped before it: where foreign keys are on
-- (they are by default in some builds), dropping `sessions` deletes what refers to it. The
-- renames at the end also rename what the new tables refer to.

-- What the owner typed, as it was before this migration. Nothing reads or removes it.
CREATE TABLE session_meta_before_0009 AS SELECT * FROM session_meta;

CREATE TABLE new_sessions (
    harness             TEXT NOT NULL DEFAULT 'claude-code',
    session_id          TEXT NOT NULL,
    cwd                 TEXT,
    git_branch          TEXT,
    version             TEXT,
    title               TEXT,
    first_prompt        TEXT,
    last_user           TEXT,
    last_assistant      TEXT,
    started_at          TEXT,
    last_activity_at    TEXT,
    message_count       INTEGER NOT NULL DEFAULT 0,
    previous_session_id TEXT,
    machine             TEXT NOT NULL,
    project_key         TEXT NOT NULL,
    project_label       TEXT NOT NULL,
    chain_id            TEXT NOT NULL,
    transcript_path     TEXT NOT NULL,
    remote_url          TEXT,
    remote_url_at       TEXT,
    remote_urls         TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (harness, session_id)
);

INSERT INTO new_sessions (
    session_id, cwd, git_branch, version, title, first_prompt, last_user, last_assistant,
    started_at, last_activity_at, message_count, previous_session_id, machine, project_key,
    project_label, chain_id, transcript_path, remote_url, remote_url_at, remote_urls
)
SELECT session_id, cwd, git_branch, version, title, first_prompt, last_user, last_assistant,
    started_at, last_activity_at, message_count, previous_session_id, machine, project_key,
    project_label, chain_id, transcript_path, remote_url, remote_url_at, remote_urls
FROM sessions;

CREATE TABLE new_session_models (
    harness    TEXT NOT NULL DEFAULT 'claude-code',
    session_id TEXT NOT NULL,
    model      TEXT NOT NULL,
    PRIMARY KEY (harness, session_id, model),
    FOREIGN KEY (harness, session_id) REFERENCES new_sessions (harness, session_id)
        ON DELETE CASCADE
);

INSERT INTO new_session_models (session_id, model) SELECT session_id, model FROM session_models;

CREATE TABLE new_session_features (
    harness    TEXT NOT NULL DEFAULT 'claude-code',
    session_id TEXT NOT NULL,
    kind       TEXT NOT NULL,
    name       TEXT NOT NULL,
    count      INTEGER NOT NULL,
    PRIMARY KEY (harness, session_id, kind, name),
    FOREIGN KEY (harness, session_id) REFERENCES new_sessions (harness, session_id)
        ON DELETE CASCADE
);

INSERT INTO new_session_features (session_id, kind, name, count)
SELECT session_id, kind, name, count FROM session_features;

-- Not a foreign key: metadata outlives a session row that is removed and indexed again.
CREATE TABLE new_session_meta (
    harness    TEXT NOT NULL DEFAULT 'claude-code',
    session_id TEXT NOT NULL,
    label      TEXT,
    pinned     INTEGER NOT NULL DEFAULT 0,
    archived   INTEGER NOT NULL DEFAULT 0,
    note       TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (harness, session_id)
);

INSERT INTO new_session_meta (session_id, label, pinned, archived, note, updated_at)
SELECT session_id, label, pinned, archived, note, updated_at FROM session_meta;

CREATE TABLE new_session_analysis (
    harness     TEXT NOT NULL DEFAULT 'claude-code',
    session_id  TEXT NOT NULL,
    format      INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    report      TEXT NOT NULL,
    PRIMARY KEY (harness, session_id),
    FOREIGN KEY (harness, session_id) REFERENCES new_sessions (harness, session_id)
        ON DELETE CASCADE
);

INSERT INTO new_session_analysis (session_id, format, fingerprint, computed_at, report)
SELECT session_id, format, fingerprint, computed_at, report FROM session_analysis;

CREATE TABLE new_reviews (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    harness           TEXT NOT NULL DEFAULT 'claude-code',
    session_id        TEXT NOT NULL,
    machine           TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    finished_at       TEXT,
    claude_version    TEXT,
    model             TEXT,
    cost_usd          REAL,
    status            TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed')),
    numbers           TEXT NOT NULL,
    suggestions       TEXT,
    advice            TEXT,
    error             TEXT,
    verdict_efficient INTEGER CHECK (verdict_efficient IN (0, 1)),
    verdict_summary   TEXT,
    FOREIGN KEY (harness, session_id) REFERENCES new_sessions (harness, session_id)
        ON DELETE CASCADE
);

INSERT INTO new_reviews (
    id, session_id, machine, created_at, finished_at, claude_version, model, cost_usd, status,
    numbers, suggestions, advice, error, verdict_efficient, verdict_summary
)
SELECT id, session_id, machine, created_at, finished_at, claude_version, model, cost_usd, status,
    numbers, suggestions, advice, error, verdict_efficient, verdict_summary
FROM reviews;

-- A review's number is in the audit log: never give the number of a deleted one to another.
DELETE FROM sqlite_sequence WHERE name = 'new_reviews';
INSERT INTO sqlite_sequence (name, seq)
SELECT 'new_reviews', seq FROM sqlite_sequence WHERE name = 'reviews';

DROP TABLE session_models;
DROP TABLE session_features;
DROP TABLE session_analysis;
DROP TABLE reviews;
DROP TABLE session_meta;
DROP TABLE sessions;

ALTER TABLE new_sessions RENAME TO sessions;
ALTER TABLE new_session_models RENAME TO session_models;
ALTER TABLE new_session_features RENAME TO session_features;
ALTER TABLE new_session_meta RENAME TO session_meta;
ALTER TABLE new_session_analysis RENAME TO session_analysis;
ALTER TABLE new_reviews RENAME TO reviews;

CREATE INDEX sessions_last_activity ON sessions (last_activity_at);
CREATE INDEX sessions_project ON sessions (project_key);
CREATE INDEX sessions_chain ON sessions (chain_id);
CREATE INDEX sessions_transcript ON sessions (transcript_path);
CREATE INDEX reviews_session ON reviews (harness, session_id);

-- Its session is not part of a key, so this table stays as it is.
ALTER TABLE launches ADD COLUMN harness TEXT NOT NULL DEFAULT 'claude-code';
