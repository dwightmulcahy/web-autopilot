"""Keep log records in SQLite, with links to screenshots, and delete old diagnostics.

Don't log secrets: no passwords, codes or cookies.
"""
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

DIAGNOSTIC_DIRS = ("shots", "steps", "pages")


class EventLog(logging.Handler):
    """logging.getLogger().addHandler(EventLog("data")) stores INFO and up in data/events.db.
    log.warning("...", extra={"attachment": path}) links a file under data/."""

    def __init__(self, data_dir, level=logging.INFO, retention_days=14, max_rows=50_000):
        super().__init__(level)
        self.data_dir = Path(data_dir)
        self.retention_days, self.max_rows = retention_days, max_rows
        self._count, self._db_lock = 0, threading.Lock()
        self.setFormatter(logging.Formatter("%(message)s"))
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._db() as con:
            con.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL NOT NULL, "
                        "level INTEGER NOT NULL, source TEXT NOT NULL, message TEXT NOT NULL, attachment TEXT)")
            con.execute("CREATE INDEX IF NOT EXISTS events_ts ON events(ts)")
        os.chmod(self.data_dir / "events.db", 0o600)       # log records can be sensitive

    def _db(self):
        return _Transaction(self.data_dir / "events.db", self._db_lock)

    def emit(self, record):
        try:
            with self._db() as con:
                con.execute("INSERT INTO events(ts, level, source, message, attachment) VALUES (?,?,?,?,?)",
                            (record.created, record.levelno, record.name, self.format(record)[:8000],
                             self._relative(getattr(record, "attachment", None))))
            self._count += 1
            if self._count % 500 == 1:
                self.prune()
        except Exception:
            self.handleError(record)

    def _relative(self, path):
        """Stored relative to data_dir, so the folder can move. Files elsewhere aren't linked."""
        try:
            return str(Path(path).resolve().relative_to(self.data_dir.resolve())) if path else None
        except ValueError:
            return None

    def recent(self, limit=100, level=logging.INFO):
        """Newest first: dicts with ts, level, source, message, attachment (a Path or None)."""
        with self._db() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute("SELECT ts, level, source, message, attachment FROM events WHERE level >= ? "
                               "ORDER BY id DESC LIMIT ?", (level, limit)).fetchall()
        return [{**row, "level": logging.getLevelName(row["level"]),
                 "attachment": self.data_dir / row["attachment"] if row["attachment"] else None}
                for row in map(dict, rows)]

    def prune(self):
        """Delete old events, and screenshots, step logs and saved pages of the same age."""
        cutoff = time.time() - self.retention_days * 86400
        with self._db() as con:
            con.execute("DELETE FROM events WHERE ts < ? OR id <= (SELECT MAX(id) FROM events) - ?",
                        (cutoff, self.max_rows))
        for name in DIAGNOSTIC_DIRS:
            for path in sorted((self.data_dir / name).rglob("*"), reverse=True):    # files before their folder
                try:
                    if path.is_dir() and not path.is_symlink():
                        path.rmdir()        # only succeeds when empty
                    elif path.lstat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    pass


class _Transaction:
    def __init__(self, path, lock):
        self.path, self.lock = path, lock

    def __enter__(self):
        self.lock.acquire()
        try:
            self.con = sqlite3.connect(self.path, timeout=10)
        except BaseException:
            self.lock.release()
            raise
        return self.con

    def __exit__(self, exc_type, *exc):
        try:
            with closing(self.con):
                self.con.rollback() if exc_type else self.con.commit()
        finally:
            self.lock.release()
