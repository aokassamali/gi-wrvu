-- Local receipts contain no note text. Each reading gets a random export identity.
CREATE TABLE IF NOT EXISTS feedback_receipts (
    case_id INTEGER PRIMARY KEY REFERENCES case_readings ON DELETE CASCADE,
    reference TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    sent_version TEXT
);
INSERT OR IGNORE INTO feedback_receipts(case_id) SELECT case_id FROM case_readings;
CREATE TRIGGER IF NOT EXISTS feedback_new_reading AFTER INSERT ON case_readings
BEGIN
    INSERT INTO feedback_receipts(case_id) VALUES (new.case_id);
END;
