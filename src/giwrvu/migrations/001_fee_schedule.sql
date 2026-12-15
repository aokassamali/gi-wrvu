-- Keep decimals as text so SQLite never rounds them through binary floating point.
CREATE TABLE IF NOT EXISTS fee_schedule (
    release TEXT NOT NULL,
    code TEXT NOT NULL,
    modifier TEXT NOT NULL,
    status TEXT NOT NULL,
    work_rvu TEXT,
    pe_fac TEXT,
    pe_nonfac TEXT,
    mp TEXT,
    global TEXT NOT NULL,
    mult_proc TEXT NOT NULL,
    endo_base TEXT NOT NULL,
    PRIMARY KEY (release, code, modifier)
) WITHOUT ROWID;
