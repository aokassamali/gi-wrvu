BEGIN IMMEDIATE;
ALTER TABLE cases ADD COLUMN duration_minutes INTEGER CHECK (duration_minutes > 0);
ALTER TABLE cases ADD COLUMN complex INTEGER NOT NULL DEFAULT 0 CHECK (complex IN (0,1));
ALTER TABLE cases ADD COLUMN complex_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE case_lines ADD COLUMN wrvu_adjusted TEXT;
CREATE TABLE call_weeks (week_start TEXT PRIMARY KEY NOT NULL);
CREATE INDEX cases_by_date ON cases(service_date);
COMMIT;
