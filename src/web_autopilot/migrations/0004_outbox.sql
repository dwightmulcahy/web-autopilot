-- Notification emails: one row per recipient and event, with approval and delivery status.
CREATE TABLE outbox (
    id              INTEGER PRIMARY KEY,
    event_key       TEXT NOT NULL UNIQUE,       -- the same event never makes a second message
    automation_id   INTEGER REFERENCES automations(id) ON DELETE CASCADE,
    run_id          INTEGER REFERENCES runs(id) ON DELETE CASCADE,
    notification_id TEXT,                       -- NULL for operational alerts
    recipient       TEXT NOT NULL,
    subject         TEXT NOT NULL,
    body            TEXT NOT NULL,              -- plain text; never changed after insert
    link            TEXT,
    status          TEXT NOT NULL CHECK (status IN ('awaiting_approval', 'queued', 'sending', 'sent', 'failed',
                                                    'uncertain', 'discarded', 'suppressed', 'refused')),
    detail          TEXT NOT NULL DEFAULT '',
    attempts        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    decided_by      TEXT
);
CREATE INDEX outbox_status ON outbox(status, id);
CREATE INDEX outbox_notification ON outbox(automation_id, notification_id, created_at);
CREATE TRIGGER outbox_immutable BEFORE UPDATE OF event_key, recipient, subject, body ON outbox
BEGIN SELECT RAISE(ABORT, 'outbox messages are immutable'); END;
