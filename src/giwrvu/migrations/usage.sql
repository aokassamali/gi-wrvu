-- Separate from case data, backups and the technical events in a problem report.
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time TEXT NOT NULL,
    reference TEXT,
    payload TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS events_by_time ON events(time);
CREATE INDEX IF NOT EXISTS waiting ON events(reference) WHERE sent=0;
CREATE TABLE IF NOT EXISTS timers (
    reference TEXT PRIMARY KEY,
    time TEXT NOT NULL
);
-- One local delivery boundary. Neither the row number nor the boundary is exported.
CREATE TABLE IF NOT EXISTS delivery_start (
    time TEXT PRIMARY KEY,
    after_id INTEGER NOT NULL
);

-- Keep one cumulative count per UTC day and location within an agreement.
CREATE TABLE IF NOT EXISTS error_groups (
    day TEXT NOT NULL,
    place TEXT NOT NULL,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    PRIMARY KEY (day, place)
);
CREATE TABLE IF NOT EXISTS error_start (
    time TEXT PRIMARY KEY,
    after_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS error_attempt (
    id INTEGER PRIMARY KEY CHECK (id=1),
    time TEXT NOT NULL
);
