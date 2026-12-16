BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sites (
    site_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    setting TEXT CHECK (setting IN ('facility', 'non-facility')),
    pos_code TEXT
);

CREATE TABLE IF NOT EXISTS cases (
    case_id INTEGER PRIMARY KEY,
    service_date TEXT NOT NULL,
    site_id INTEGER NOT NULL REFERENCES sites,
    family TEXT,
    raw_text TEXT NOT NULL,
    indication TEXT,
    screening TEXT,
    dx_code TEXT,
    details TEXT NOT NULL DEFAULT '{}',
    sedation_minutes INTEGER,
    extent_reached TEXT,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'review_later', 'confirmed')),
    flag_level TEXT NOT NULL CHECK (flag_level IN ('needs', 'check', 'clear')),
    reasons TEXT NOT NULL DEFAULT '[]',
    spans TEXT NOT NULL DEFAULT '[]',
    release TEXT NOT NULL,
    credit_mode TEXT NOT NULL CHECK (credit_mode IN ('full','modifier_adjusted')),
    credited_unrounded TEXT
);
CREATE INDEX IF NOT EXISTS cases_by_session ON cases(site_id, service_date);

-- Decimal values stay in text form. A missing value is distinct from zero.
CREATE TABLE IF NOT EXISTS case_lines (
    line_id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases,
    code TEXT NOT NULL,
    modifiers TEXT NOT NULL,
    units INTEGER NOT NULL CHECK (units > 0),
    wrvu_full TEXT,
    wrvu_credited TEXT,
    release TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('suggested','edited')),
    action_id TEXT NOT NULL,
    label TEXT NOT NULL,
    comparator_code TEXT,
    flag_level TEXT NOT NULL CHECK (flag_level IN ('needs', 'check', 'clear')),
    reasons TEXT NOT NULL DEFAULT '[]',
    spans TEXT NOT NULL DEFAULT '[]',
    dropped INTEGER NOT NULL DEFAULT 0 CHECK (dropped IN (0,1)),
    drop_reason TEXT,
    included_by TEXT,
    CHECK (dropped = (drop_reason IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS lines_by_case ON case_lines(case_id);

CREATE TABLE IF NOT EXISTS corrections (
    correction_id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
COMMIT;
