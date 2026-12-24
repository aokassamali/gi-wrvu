-- Owner's local feedback inbox only. Never run on the case log.
CREATE TABLE IF NOT EXISTS received (sha TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage_events (payload TEXT PRIMARY KEY);
CREATE INDEX IF NOT EXISTS usage_by_time ON usage_events(json_extract(payload,'$.time'));
CREATE TABLE IF NOT EXISTS cases (
    reference TEXT, version TEXT, payload TEXT NOT NULL,
    PRIMARY KEY(reference,version)
);
CREATE TABLE IF NOT EXISTS phrases (
    context TEXT, phrase TEXT COLLATE NOCASE, action_id TEXT, from_holdout INTEGER,
    UNIQUE(context,phrase,action_id)
);

-- Pulls and checks share receipt bookkeeping, including manual pulls.
CREATE TABLE IF NOT EXISTS check_state (
    id INTEGER PRIMARY KEY CHECK (id=1),
    last_delivery TEXT,
    messages INTEGER NOT NULL DEFAULT 0,
    reports INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    quiet_sent INTEGER NOT NULL DEFAULT 0,
    failed_on TEXT,
    failed_days INTEGER NOT NULL DEFAULT 0,
    failure_sent INTEGER NOT NULL DEFAULT 0,
    gold_sent TEXT
);
INSERT OR IGNORE INTO check_state(id) VALUES (1);
CREATE TABLE IF NOT EXISTS notified_patterns (digest TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS gold_receipts (
    reference TEXT PRIMARY KEY,
    first_day TEXT NOT NULL
);
