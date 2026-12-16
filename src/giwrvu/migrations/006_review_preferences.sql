CREATE TABLE IF NOT EXISTS app_settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviewed_rows (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id TEXT NOT NULL,
    attr TEXT NOT NULL,
    value TEXT NOT NULL,
    code TEXT NOT NULL,
    modifier TEXT NOT NULL,
    label TEXT NOT NULL,
    reviewed_on TEXT NOT NULL,
    UNIQUE(action_id, attr, value, code, modifier)
);
