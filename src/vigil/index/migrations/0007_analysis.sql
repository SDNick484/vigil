-- Session analysis cache (`vigil.analysis.cache`): one report per session, recomputed when its
-- fingerprint or format no longer matches. A report goes when its session leaves the index.
--   fingerprint  SHA-256 hex over the format and the transcript's and subagent files' names,
--                sizes and modification times (`vigil.analysis.cache.fingerprint`)
--   report       JSON object: the summary and detail keys (`vigil.analysis.analyze_session`)

CREATE TABLE session_analysis (
    session_id  TEXT PRIMARY KEY REFERENCES sessions (session_id) ON DELETE CASCADE,
    format      INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    report      TEXT NOT NULL
);
