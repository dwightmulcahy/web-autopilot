import sqlite3
import stat
from pathlib import Path

import pytest

from web_autopilot import db
from web_autopilot.settings import Settings, SettingsError, prepare_data_dir, secret_key


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_defaults_and_parsing():
    assert Settings.from_env({}) == Settings()
    s = Settings.from_env({"WA_DATA_DIR": "/srv/wa", "WA_PORT": "9000", "WA_COOKIE_SECURE": "no",
                           "WA_TIMEZONE": "America/Costa_Rica", "WA_LOG_LEVEL": "debug", "WA_SESSION_HOURS": "8",
                           "WA_HOST": " 0.0.0.0 ", "WA_LOG_RETENTION_DAYS": "30", "WA_PORT_TYPO": "1", "OTHER": "x"})
    assert (s.data_dir, s.port, s.cookie_secure, s.timezone, s.log_level, s.session_hours, s.host) == (
        Path("/srv/wa"), 9000, False, "America/Costa_Rica", "DEBUG", 8, "0.0.0.0")
    assert s.unknown == ("WA_PORT_TYPO",) and s.db_path == Path("/srv/wa/app.db")
    assert s.secret_key_path == Path("/srv/wa/secret.key") and s.log_retention_days == 30


def test_every_problem_is_reported_at_once():
    with pytest.raises(SettingsError) as e:
        Settings.from_env({"WA_PORT": "http", "WA_COOKIE_SECURE": "maybe", "WA_TIMEZONE": "Mars/Base",
                           "WA_LOG_LEVEL": "loud", "WA_SESSION_HOURS": "0"})
    assert len(e.value.problems) == 5 and "WA_PORT must be a whole number" in str(e.value)


def test_data_dir_is_private(tmp_path):
    assert prepare_data_dir(tmp_path / "d") == [] and mode(tmp_path / "d") == 0o700
    (tmp_path / "open").mkdir(mode=0o755)
    (tmp_path / "open").chmod(0o755)
    assert "changed to 700" in prepare_data_dir(tmp_path / "open")[0] and mode(tmp_path / "open") == 0o700


def test_data_dir_that_cannot_be_fixed(tmp_path, monkeypatch):
    (tmp_path / "open").mkdir()
    (tmp_path / "open").chmod(0o755)

    def refuse(self, m):
        raise PermissionError
    monkeypatch.setattr(Path, "chmod", refuse)
    assert "can't be changed" in prepare_data_dir(tmp_path / "open")[0]


def test_secret_key_is_made_once_and_kept_private(tmp_path):
    path = tmp_path / "secret.key"
    key = secret_key(path)
    assert len(key) == 32 and mode(path) == 0o600 and secret_key(path) == key
    path.chmod(0o644)
    assert secret_key(path) == key and mode(path) == 0o600
    path.write_text("abcd\n")
    with pytest.raises(ValueError, match="32-byte"):
        secret_key(path)


# ---------- database ----------
def tables(con):
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_migrates_a_new_database(tmp_path):
    con = db.connect(tmp_path / "app.db")
    latest = len(db.migrations())
    assert db.migrate(con, tmp_path / "backups") == list(range(1, latest + 1))
    assert {"users", "sessions", "login_failures", "audit_log", "schema_migrations"} <= tables(con)
    assert db.schema_version(con) == latest and db.migrate(con) == []
    assert mode(tmp_path / "app.db") == 0o600 and not (tmp_path / "backups").exists()
    assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_schema_version_of_an_empty_database(tmp_path):
    assert db.schema_version(db.connect(tmp_path / "x.db")) == 0


def fake_migrations(monkeypatch, *sql):
    monkeypatch.setattr(db, "migrations", lambda: [(i + 1, f"m{i + 1}", s) for i, s in enumerate(sql)])


def test_existing_data_is_backed_up_before_a_migration(tmp_path, monkeypatch):
    fake_migrations(monkeypatch, "CREATE TABLE a (x);")
    con = db.connect(tmp_path / "app.db")
    db.migrate(con, tmp_path / "backups")
    con.execute("INSERT INTO a VALUES (1)")
    fake_migrations(monkeypatch, "CREATE TABLE a (x);", "-- add b\nCREATE TABLE b (y);\nINSERT INTO b VALUES (2);")
    assert db.migrate(con, tmp_path / "backups") == [2]
    (copy,) = (tmp_path / "backups").iterdir()
    assert copy.name.endswith("-before-v2.db") and mode(copy) == 0o600
    assert tables(sqlite3.connect(copy)) == {"a", "schema_migrations"}


def test_a_failed_migration_changes_nothing(tmp_path, monkeypatch):
    fake_migrations(monkeypatch, "CREATE TABLE a (x);\nINSERT INTO nowhere VALUES (1);")
    con = db.connect(tmp_path / "app.db")
    with pytest.raises(sqlite3.OperationalError):
        db.migrate(con)
    assert "a" not in tables(con) and db.schema_version(con) == 0


def test_refuses_newer_and_edited_schemas(tmp_path, monkeypatch):
    fake_migrations(monkeypatch, "CREATE TABLE a (x);", "CREATE TABLE b (y);")
    con = db.connect(tmp_path / "app.db")
    db.migrate(con)
    fake_migrations(monkeypatch, "CREATE TABLE a (x);")
    with pytest.raises(db.MigrationError, match="newer than this app"):
        db.migrate(con)
    fake_migrations(monkeypatch, "CREATE TABLE a (x, z);", "CREATE TABLE b (y);")
    with pytest.raises(db.MigrationError, match="changed after it was applied"):
        db.migrate(con)


def test_migration_files_are_numbered_without_gaps(monkeypatch):
    assert [v for v, _, _ in db.migrations()] == list(range(1, len(db.migrations()) + 1))

    class Item:
        def __init__(self, name):
            self.name = name

        def read_text(self, encoding):
            return ""

    class Folder:
        def iterdir(self):
            return [Item("0001_a.sql"), Item("0003_c.sql"), Item("__init__.py")]
    monkeypatch.setattr(db.resources, "files", lambda pkg: Folder())
    with pytest.raises(db.MigrationError, match="without gaps"):
        db.migrations()


def test_incomplete_statement_is_refused():
    with pytest.raises(db.MigrationError, match="incomplete"):
        db._statements("CREATE TABLE a (x")


def test_transactions_roll_back_and_audit_is_bounded(tmp_path):
    con = db.connect(tmp_path / "app.db")
    db.migrate(con)
    with pytest.raises(RuntimeError):
        with db.transaction(con):
            db.audit(con, "x")
            raise RuntimeError
    with db.transaction(con):
        db.audit(con, "signed_in", "dwight", "y" * 5000)
    rows = con.execute("SELECT actor, action, length(detail) FROM audit_log").fetchall()
    assert [tuple(r) for r in rows] == [("dwight", "signed_in", 2000)]
