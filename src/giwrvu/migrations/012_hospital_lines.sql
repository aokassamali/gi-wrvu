BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS hospital_imports (
    import_id INTEGER PRIMARY KEY,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS hospital_lines (
    line_id INTEGER PRIMARY KEY,
    import_id INTEGER NOT NULL REFERENCES hospital_imports,
    service_date TEXT NOT NULL,
    site TEXT NOT NULL,
    billed_code TEXT NOT NULL,
    modifiers TEXT NOT NULL,
    units INTEGER NOT NULL CHECK (units > 0),
    wrvu TEXT NOT NULL,
    claim_submitted TEXT,
    claim_posted TEXT,
    payment_posted TEXT
);
CREATE INDEX IF NOT EXISTS hospital_by_month
    ON hospital_lines(substr(service_date, 1, 7), import_id);
CREATE INDEX IF NOT EXISTS hospital_by_import
    ON hospital_lines(import_id, service_date, billed_code);

-- One statement per service month. Re-importing a corrected file does not
-- duplicate the comparisons or change which dates earlier months can use.
CREATE VIEW IF NOT EXISTS current_hospital_lines AS
    SELECT h.* FROM hospital_lines h
    JOIN (
        SELECT substr(service_date, 1, 7) AS period, max(import_id) AS latest
        FROM hospital_lines GROUP BY substr(service_date, 1, 7)
    ) AS active ON h.import_id = active.latest AND substr(h.service_date, 1, 7) = active.period;
COMMIT;
