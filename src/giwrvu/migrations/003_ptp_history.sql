-- A pair and effective date can have both an applicable and a retired record.
BEGIN IMMEDIATE;
ALTER TABLE ptp_edits RENAME TO ptp_edits_previous;

CREATE TABLE ptp_edits (
    quarter TEXT NOT NULL,
    col1 TEXT NOT NULL,
    col2 TEXT NOT NULL,
    modifier_indicator INTEGER NOT NULL CHECK (modifier_indicator IN (0, 1, 9)),
    effective TEXT NOT NULL,
    deleted TEXT
);

-- Keep the lookup prefix. Treat two missing deletion dates as equal for deduplication.
CREATE UNIQUE INDEX ptp_edit_history ON ptp_edits (
    quarter, col1, col2, effective, modifier_indicator, coalesce(deleted, '')
);

INSERT INTO ptp_edits
SELECT quarter, col1, col2, modifier_indicator, effective, deleted
FROM ptp_edits_previous;
DROP TABLE ptp_edits_previous;
COMMIT;
