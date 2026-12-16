-- Dates are local calendar days. Money and hours are exact decimal strings.
CREATE TABLE IF NOT EXISTS credentials (
    credential_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    issuer TEXT NOT NULL,
    kind TEXT NOT NULL,
    expires_on TEXT NOT NULL,
    cycle_months INTEGER NOT NULL CHECK (cycle_months > 0),
    window_days INTEGER NOT NULL CHECK (window_days >= 0),
    url TEXT NOT NULL DEFAULT '',
    reimbursable INTEGER NOT NULL CHECK (reimbursable IN (0,1)),
    notes TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0,1))
);
CREATE INDEX IF NOT EXISTS credentials_by_expiry ON credentials(archived,expires_on);

CREATE TABLE IF NOT EXISTS payments (
    payment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    credential_id INTEGER NOT NULL REFERENCES credentials(credential_id),
    paid_on TEXT NOT NULL,
    amount TEXT NOT NULL,
    covers_from TEXT NOT NULL,
    covers_to TEXT NOT NULL CHECK (covers_to >= covers_from),
    receipt_path TEXT UNIQUE,
    receipt_label TEXT,
    submitted_on TEXT,
    reimbursed_on TEXT,
    reimbursed_amount TEXT,
    note TEXT NOT NULL DEFAULT '',
    CHECK ((reimbursed_on IS NULL) = (reimbursed_amount IS NULL))
);
CREATE INDEX IF NOT EXISTS payments_by_credential ON payments(credential_id,paid_on);

CREATE TABLE IF NOT EXISTS education (
    education_id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    hours TEXT NOT NULL,
    category TEXT NOT NULL,
    certificate_path TEXT UNIQUE,
    certificate_label TEXT,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS education_by_date ON education(date);

CREATE TABLE IF NOT EXISTS education_requirements (
    requirement_id INTEGER PRIMARY KEY,
    credential_id INTEGER NOT NULL REFERENCES credentials(credential_id),
    hours TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL CHECK (period_end >= period_start),
    UNIQUE (credential_id,category,period_start,period_end,hours)
);
