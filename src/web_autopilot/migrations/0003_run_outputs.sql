-- Data extracted by successful runs, one row per run and dataset, with the comparison to the previous run.
CREATE TABLE run_outputs (
    run_id          INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    automation_id   INTEGER NOT NULL REFERENCES automations(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    rows            TEXT NOT NULL,              -- canonical JSON list; never changed after insert
    row_count       INTEGER NOT NULL,
    changes         TEXT NOT NULL,              -- JSON from engine.changes.compare
    created_at      TEXT NOT NULL,
    PRIMARY KEY (run_id, name)
);
CREATE INDEX run_outputs_series ON run_outputs(automation_id, name, run_id);
CREATE TRIGGER run_outputs_immutable BEFORE UPDATE OF rows, run_id, name ON run_outputs
BEGIN SELECT RAISE(ABORT, 'run outputs are immutable'); END;
