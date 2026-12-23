CREATE TABLE IF NOT EXISTS hospital_values (
    rule_id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    modifier TEXT NOT NULL,
    work_rvu TEXT NOT NULL,
    UNIQUE (code, modifier)
);
