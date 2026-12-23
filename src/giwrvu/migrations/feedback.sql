-- Owner's local feedback inbox only. Never run on the case log.
CREATE TABLE IF NOT EXISTS received (sha TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage_events (payload TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS cases (
    reference TEXT, version TEXT, payload TEXT NOT NULL,
    PRIMARY KEY(reference,version)
);
CREATE TABLE IF NOT EXISTS phrases (
    context TEXT, phrase TEXT COLLATE NOCASE, action_id TEXT, from_holdout INTEGER,
    UNIQUE(context,phrase,action_id)
);
