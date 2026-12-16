BEGIN IMMEDIATE;
CREATE TABLE agreed_values (
    action_id TEXT NOT NULL,
    variant_attr TEXT NOT NULL,
    variant_value TEXT NOT NULL,
    code TEXT NOT NULL,
    work_rvu TEXT NOT NULL,
    source TEXT NOT NULL,
    agreed_on TEXT NOT NULL,
    PRIMARY KEY (action_id, variant_attr, variant_value, code)
);
-- Snapshot the unit value actually used, independent of later Settings changes.
ALTER TABLE case_lines ADD COLUMN agreed_wrvu TEXT;
ALTER TABLE case_lines ADD COLUMN agreed_on TEXT;
COMMIT;
