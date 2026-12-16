-- An empty site means the action has no site. An empty comparator is an
-- explicit decision to leave the work value blank.
CREATE TABLE IF NOT EXISTS comparison_answers (
    answer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id TEXT NOT NULL,
    site TEXT NOT NULL,
    label TEXT NOT NULL,
    comparator TEXT NOT NULL,
    reviewed_on TEXT NOT NULL,
    UNIQUE(action_id, site)
);
