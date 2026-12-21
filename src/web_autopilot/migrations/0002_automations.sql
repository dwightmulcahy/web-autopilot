-- Automations, their immutable versions, runs, run steps and standing approvals.
CREATE TABLE automations (
    id              INTEGER PRIMARY KEY,
    uuid            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    archived        INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);

CREATE TABLE automation_versions (
    id              INTEGER PRIMARY KEY,
    automation_id   INTEGER NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    digest          TEXT NOT NULL,
    definition      TEXT NOT NULL,              -- canonical JSON; never changed after insert
    created_at      TEXT NOT NULL,
    created_by      TEXT,
    tested_at       TEXT,                       -- set by a passing test run of exactly this version
    UNIQUE (automation_id, version),
    UNIQUE (automation_id, digest)
);
CREATE TRIGGER automation_versions_immutable BEFORE UPDATE OF definition, digest, version, automation_id
ON automation_versions BEGIN SELECT RAISE(ABORT, 'automation versions are immutable'); END;

CREATE TABLE runs (
    id              INTEGER PRIMARY KEY,
    automation_id   INTEGER NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
    version_id      INTEGER NOT NULL REFERENCES automation_versions(id),
    kind            TEXT NOT NULL CHECK (kind IN ('test', 'manual', 'scheduled')),
    status          TEXT NOT NULL CHECK (status IN ('queued', 'running', 'awaiting_approval', 'blocked',
                                                    'succeeded', 'failed', 'interrupted', 'cancelled')),
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    error_kind      TEXT,
    message         TEXT,
    values_json     TEXT NOT NULL DEFAULT '{}', -- non-secret variable values only
    pages           INTEGER NOT NULL DEFAULT 0,
    requested_by    TEXT
);
CREATE INDEX runs_automation ON runs(automation_id, id);
CREATE INDEX runs_status ON runs(status);

CREATE TABLE run_steps (
    run_id          INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    idx             INTEGER NOT NULL,
    step_id         TEXT NOT NULL,
    type            TEXT NOT NULL,
    status          TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT NOT NULL,
    detail          TEXT,
    error_kind      TEXT,
    candidate       INTEGER,
    approval_key    TEXT,
    screenshot      TEXT,                       -- relative to the data folder
    PRIMARY KEY (run_id, idx)
);

CREATE TABLE approvals (
    id              INTEGER PRIMARY KEY,
    version_id      INTEGER NOT NULL REFERENCES automation_versions(id) ON DELETE CASCADE,
    step_id         TEXT NOT NULL,
    target_key      TEXT NOT NULL,
    granted_by      TEXT NOT NULL,
    granted_at      TEXT NOT NULL,
    from_run_id     INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    revoked_at      TEXT,
    UNIQUE (version_id, step_id, target_key)
);
