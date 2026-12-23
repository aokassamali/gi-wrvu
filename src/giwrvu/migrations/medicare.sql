-- Keep only outstanding decisions. An edit invalidates a previous offer.
CREATE TABLE IF NOT EXISTS medicare_changes (
    case_id INTEGER PRIMARY KEY REFERENCES cases ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    checks_changed INTEGER NOT NULL
);
