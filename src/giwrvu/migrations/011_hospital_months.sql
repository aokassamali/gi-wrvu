CREATE TABLE IF NOT EXISTS hospital_months (
    month TEXT PRIMARY KEY NOT NULL,
    case_count INTEGER NOT NULL CHECK (case_count >= 0),
    wrvu TEXT NOT NULL,
    visit_count INTEGER CHECK (visit_count >= 0),
    source TEXT NOT NULL DEFAULT '',
    entered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
