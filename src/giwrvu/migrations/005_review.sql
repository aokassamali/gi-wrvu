-- Keep prior drafts and their original source text intact.
BEGIN IMMEDIATE;
ALTER TABLE cases ADD COLUMN review_state TEXT NOT NULL DEFAULT '{}';
ALTER TABLE cases ADD COLUMN later_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE cases ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE case_lines ADD COLUMN review_key TEXT NOT NULL DEFAULT '';
COMMIT;
