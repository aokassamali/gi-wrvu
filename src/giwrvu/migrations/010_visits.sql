BEGIN IMMEDIATE;
CREATE TABLE visits (
    visit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_date TEXT NOT NULL,
    site_id INTEGER NOT NULL REFERENCES sites,
    setting TEXT NOT NULL CHECK(setting IN ('office','hospital')),
    kind TEXT NOT NULL CHECK(kind IN ('new','established','consult','initial','subsequent')),
    basis TEXT NOT NULL CHECK(basis IN ('time','complexity')),
    minutes INTEGER,
    mdm TEXT,
    level TEXT NOT NULL,
    code TEXT NOT NULL,
    modifiers TEXT NOT NULL,
    payer TEXT NOT NULL CHECK(payer IN ('medicare','other')),
    ongoing INTEGER NOT NULL CHECK(ongoing IN (0,1)),
    same_day INTEGER NOT NULL CHECK(same_day IN (0,1)),
    consult_setting TEXT,
    release TEXT NOT NULL,
    wrvu_plain TEXT,
    wrvu_uplift TEXT,
    wrvu_full TEXT,
    wrvu_credited TEXT,
    price_source TEXT NOT NULL,
    review_key TEXT,
    note TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    edited_at TEXT NOT NULL,
    CHECK((basis='time' AND minutes IS NOT NULL AND minutes>=0 AND mdm IS NULL)
       OR (basis='complexity' AND minutes IS NULL AND mdm IS NOT NULL)),
    CHECK(kind!='consult' OR payer!='medicare')
);
CREATE INDEX visits_by_date ON visits(service_date);

-- Retain old case edits. A deleted visit leaves its note-free snapshots intact.
ALTER TABLE corrections RENAME TO case_corrections;
CREATE TABLE corrections (
    correction_id INTEGER PRIMARY KEY,
    case_id INTEGER REFERENCES cases,
    visit_id INTEGER REFERENCES visits ON DELETE SET NULL,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(case_id IS NULL OR visit_id IS NULL)
);
INSERT INTO corrections(correction_id,case_id,before,after,created_at)
    SELECT correction_id,case_id,before,after,created_at FROM case_corrections;
DROP TABLE case_corrections;
COMMIT;
