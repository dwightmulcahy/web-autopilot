-- Schedules (one per automation, kept out of the exported definition) and the durable queue of their runs.
CREATE TABLE schedules (
    automation_id   INTEGER PRIMARY KEY REFERENCES automations(id) ON DELETE CASCADE,
    definition      TEXT NOT NULL,              -- JSON, see scheduler.Schedule
    enabled         INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    paused_reason   TEXT,                       -- set by a blocked run; only a person clears it
    planned_until   TEXT,                       -- occurrences up to here are in jobs
    anchor          TEXT NOT NULL,              -- start of interval schedules
    updated_at      TEXT NOT NULL,
    updated_by      TEXT
);

CREATE TABLE jobs (
    id              INTEGER PRIMARY KEY,
    automation_id   INTEGER NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
    occurrence_key  TEXT NOT NULL UNIQUE,       -- automation and planned time: each occurrence runs once
    planned_for     TEXT NOT NULL,              -- the occurrence (UTC)
    due_at          TEXT NOT NULL,              -- with jitter
    status          TEXT NOT NULL CHECK (status IN ('pending', 'leased', 'done', 'skipped', 'missed', 'cancelled',
                                                    'interrupted')),
    run_id          INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    lease_owner     TEXT,
    lease_until     TEXT,
    detail          TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX jobs_due ON jobs(status, due_at);
CREATE INDEX jobs_automation ON jobs(automation_id, id);
