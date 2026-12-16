-- Stable review keys survive the replacement of a case's line rows.
-- NULL distinguishes older snapshots from a new snapshot with no comparisons.
BEGIN IMMEDIATE;
ALTER TABLE case_lines ADD COLUMN links TEXT;
ALTER TABLE case_lines ADD COLUMN family_base TEXT;
COMMIT;
