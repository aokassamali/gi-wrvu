-- A message owns its optional snapshot, independent of case sharing and later edits.
CREATE TABLE IF NOT EXISTS feedback_messages (
    id TEXT PRIMARY KEY NOT NULL,
    created_at TEXT NOT NULL,
    page TEXT NOT NULL,
    version TEXT NOT NULL,
    text TEXT NOT NULL,
    attachment TEXT,
    sent_at TEXT
);
