"""SQLite database: connections and schema migrations."""
import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path


class MigrationError(RuntimeError):
    pass


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def migrations() -> list[tuple[int, str, str]]:
    """(version, name, sql) for every migrations/NNNN_name.sql in order."""
    found = []
    for item in resources.files("web_autopilot.migrations").iterdir():
        name = item.name
        if name.endswith(".sql"):
            number, _, rest = name.partition("_")
            found.append((int(number), rest.removesuffix(".sql"), item.read_text(encoding="utf-8")))
    found.sort()
    if [v for v, _, _ in found] != list(range(1, len(found) + 1)):
        raise MigrationError(f"migrations must be numbered 1..n without gaps: {[v for v, _, _ in found]}")
    return found


def checksum(sql: str) -> str:
    return hashlib.sha256(sql.encode()).hexdigest()


def connect(path: Path) -> sqlite3.Connection:
    """A connection with foreign keys on, WAL journaling and rows as sqlite3.Row. The file is owner-only."""
    new = not path.exists()
    # explicit transactions only; a connection may move between threads (FastAPI hands a request's work to a
    # worker thread) but is never used by two at once
    con = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=False)
    if new:
        os.chmod(path, 0o600)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA busy_timeout = 15000")
    return con


@contextmanager
def transaction(con: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


def backup(con: sqlite3.Connection, folder: Path, label: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f"app-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{label}.db"
    target = sqlite3.connect(path)
    try:
        con.backup(target)
    finally:
        target.close()
    os.chmod(path, 0o600)
    return path


def migrate(con: sqlite3.Connection, backup_dir: Path | None = None) -> list[int]:
    """Apply pending migrations, each in its own transaction. Refuses a database from a newer version or one
    whose applied migrations were edited. Backs up a database that already has data before changing it.
    Returns the versions applied."""
    con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "checksum TEXT NOT NULL, applied_at TEXT NOT NULL)")
    applied = {row["version"]: row for row in con.execute("SELECT * FROM schema_migrations")}
    known = migrations()
    newest = max(applied, default=0)
    if newest > len(known):
        raise MigrationError(f"the database is at schema version {newest}, newer than this app ({len(known)}): "
                             "run the newer version or restore a backup")
    for version, name, sql in known:
        if version in applied and applied[version]["checksum"] != checksum(sql):
            raise MigrationError(f"migration {version} ({name}) changed after it was applied; add a new migration "
                                 "instead of editing one")
    pending = [m for m in known if m[0] not in applied]
    if pending and applied and backup_dir is not None:
        backup(con, backup_dir, f"before-v{pending[0][0]}")
    for version, name, sql in pending:
        with transaction(con):
            for statement in _statements(sql):
                con.execute(statement)
            con.execute("INSERT INTO schema_migrations VALUES (?, ?, ?, ?)", (version, name, checksum(sql), utcnow()))
    return [v for v, _, _ in pending]


def _statements(sql: str) -> list[str]:
    """Split a migration into statements (executescript would commit outside our transaction)."""
    out, buf = [], ""
    for line in sql.splitlines(keepends=True):
        if line.lstrip().startswith("--"):
            continue
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise MigrationError(f"incomplete statement at the end of a migration: {buf.strip()[:60]}")
    return out


def schema_version(con: sqlite3.Connection) -> int:
    try:
        return con.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def audit(con: sqlite3.Connection, action: str, actor: str | None = None, detail: str | None = None) -> None:
    con.execute("INSERT INTO audit_log(at, actor, action, detail) VALUES (?, ?, ?, ?)",
                (utcnow(), actor, action, (detail or "")[:2000] or None))
