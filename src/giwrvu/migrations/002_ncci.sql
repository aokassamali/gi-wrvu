-- Each input order is a point lookup on the first three primary key fields.
CREATE TABLE IF NOT EXISTS ptp_edits (
    quarter TEXT NOT NULL,
    col1 TEXT NOT NULL,
    col2 TEXT NOT NULL,
    modifier_indicator INTEGER NOT NULL CHECK (modifier_indicator IN (0, 1, 9)),
    effective TEXT NOT NULL,
    deleted TEXT,
    PRIMARY KEY (quarter, col1, col2, effective)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS unit_limits (
    quarter TEXT NOT NULL,
    code TEXT NOT NULL,
    max_units INTEGER NOT NULL CHECK (max_units >= 0),
    PRIMARY KEY (quarter, code)
) WITHOUT ROWID;
