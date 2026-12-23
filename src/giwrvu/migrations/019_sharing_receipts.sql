BEGIN IMMEDIATE;
-- Keep the success time with the version that the sender acknowledged.
ALTER TABLE feedback_receipts ADD COLUMN sent_at TEXT;

-- Older builds could leave discarded copies of notes on free pages.
INSERT OR IGNORE INTO app_settings(name,value)
    SELECT 'case_cleanup_pending','yes' WHERE EXISTS (SELECT 1 FROM cases);
COMMIT;
