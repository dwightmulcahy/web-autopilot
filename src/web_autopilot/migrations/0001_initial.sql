-- Accounts, sign-in sessions, sign-in throttling and the audit log.
CREATE TABLE users (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash   TEXT NOT NULL,
    is_admin        INTEGER NOT NULL DEFAULT 0 CHECK (is_admin IN (0, 1)),
    created_at      TEXT NOT NULL,
    last_login_at   TEXT,
    password_changed_at TEXT NOT NULL
);

CREATE TABLE sessions (
    token_hash      TEXT PRIMARY KEY,              -- sha256 of the cookie value; the value itself isn't stored
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf            TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL
);
CREATE INDEX sessions_user ON sessions(user_id);
CREATE INDEX sessions_expiry ON sessions(expires_at);

CREATE TABLE login_failures (
    key             TEXT PRIMARY KEY,              -- "user:<name>" or "ip:<address>"
    failures        INTEGER NOT NULL,
    window_start    TEXT NOT NULL,
    locked_until    TEXT
);

CREATE TABLE audit_log (
    id              INTEGER PRIMARY KEY,
    at              TEXT NOT NULL,
    actor           TEXT,
    action          TEXT NOT NULL,
    detail          TEXT
);
CREATE INDEX audit_at ON audit_log(at);
