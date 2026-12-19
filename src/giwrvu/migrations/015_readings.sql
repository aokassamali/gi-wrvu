CREATE TABLE IF NOT EXISTS case_readings (
    case_id INTEGER PRIMARY KEY REFERENCES cases ON DELETE CASCADE,
    first_reading TEXT NOT NULL,
    matcher_version TEXT NOT NULL,
    personal_matches TEXT NOT NULL DEFAULT '[]',
    second_reading TEXT,
    model_version TEXT,
    reader_state TEXT NOT NULL DEFAULT 'unavailable'
        CHECK (reader_state IN ('unavailable','pending','agreed','disagreed')),
    audit INTEGER NOT NULL DEFAULT 0,
    audit_skipped INTEGER NOT NULL DEFAULT 0,
    holdout INTEGER NOT NULL,
    alias_from_holdout INTEGER NOT NULL DEFAULT 0,
    final_actions TEXT NOT NULL DEFAULT '[]',
    removed TEXT NOT NULL DEFAULT '[]',
    outcome TEXT NOT NULL DEFAULT 'accepted'
        CHECK (outcome IN ('accepted','edited','answered_disagreement','audit_confirmed','audit_corrected')),
    tier TEXT GENERATED ALWAYS AS (
        CASE WHEN outcome='accepted' THEN 'silver' ELSE 'gold' END
    ) STORED
);

CREATE TABLE IF NOT EXISTS personal_aliases (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    context TEXT NOT NULL,
    phrase TEXT NOT NULL COLLATE NOCASE,
    action_id TEXT NOT NULL,
    from_holdout INTEGER NOT NULL,
    UNIQUE(context,phrase)
);
