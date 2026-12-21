"""Passwords, session tokens, sign-in throttling and the first-admin setup token."""
import hashlib
import hmac
import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db

_N, _R, _P = 2**15, 8, 1
MIN_PASSWORD = 12
MAX_PASSWORD = 256
MAX_FAILURES = 5
FAILURE_WINDOW = timedelta(minutes=15)
LOCKOUT = timedelta(minutes=15)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, want = stored.split("$")
        if kind != "scrypt" or len(password) > MAX_PASSWORD:
            return False
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                            maxmem=64 * 1024 * 1024, dklen=32)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), want)


_DUMMY = hash_password(secrets.token_hex(8))


def burn_time() -> None:
    """Spend as long as a password check, so unknown accounts can't be told apart by timing."""
    verify_password("x" * MIN_PASSWORD, _DUMMY)


def password_problem(password: str, username: str = "") -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"Use at most {MAX_PASSWORD} characters."
    if username and password.lower() == username.lower():
        return "The password can't be the username."
    return None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


# ---------- users and sessions ----------
def create_user(con: sqlite3.Connection, username: str, password: str, is_admin: bool = False) -> int:
    username = username.strip()
    if not username or len(username) > 64 or any(c.isspace() for c in username):
        raise ValueError("Usernames are 1-64 characters without spaces.")
    problem = password_problem(password, username)
    if problem:
        raise ValueError(problem)
    now = db.utcnow()
    cur = con.execute("INSERT INTO users(username, password_hash, is_admin, created_at, password_changed_at) "
                      "VALUES (?, ?, ?, ?, ?)", (username, hash_password(password), int(is_admin), now, now))
    db.audit(con, "user_created", username, "admin" if is_admin else None)
    return int(cur.lastrowid or 0)


def user_count(con: sqlite3.Connection) -> int:
    return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


@dataclass(frozen=True)
class Session:
    user_id: int
    username: str
    is_admin: bool
    csrf: str
    token_hash: str


def create_session(con: sqlite3.Connection, user_id: int, hours: int) -> tuple[str, str]:
    """A new session for the user. Returns (cookie token, CSRF token)."""
    token, csrf, now = new_token(), new_token(), _now()
    con.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)",
                (token_hash(token), user_id, csrf, _iso(now), _iso(now + timedelta(hours=hours)), _iso(now)))
    con.execute("DELETE FROM sessions WHERE expires_at < ?", (_iso(now),))
    return token, csrf


def find_session(con: sqlite3.Connection, token: str | None) -> Session | None:
    if not token or len(token) > 128:
        return None
    row = con.execute("SELECT s.*, u.username, u.is_admin FROM sessions s JOIN users u ON u.id = s.user_id "
                      "WHERE s.token_hash = ?", (token_hash(token),)).fetchone()
    if row is None or row["expires_at"] < _iso(_now()):
        return None
    con.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (_iso(_now()), row["token_hash"]))
    return Session(row["user_id"], row["username"], bool(row["is_admin"]), row["csrf"], row["token_hash"])


def end_session(con: sqlite3.Connection, token_hash_: str) -> None:
    con.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash_,))


def change_password(con: sqlite3.Connection, user_id: int, new: str, keep_session: str | None) -> None:
    """Set a new password and sign out every other session of the user."""
    username = con.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()[0]
    problem = password_problem(new, username)
    if problem:
        raise ValueError(problem)
    con.execute("UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ?",
                (hash_password(new), db.utcnow(), user_id))
    con.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (user_id, keep_session or ""))
    db.audit(con, "password_changed", username)


# ---------- throttling ----------
def locked(con: sqlite3.Connection, *keys: str) -> bool:
    now = _iso(_now())
    marks = ",".join("?" * len(keys))
    return con.execute(f"SELECT 1 FROM login_failures WHERE key IN ({marks}) AND locked_until > ?",
                       (*keys, now)).fetchone() is not None


def record_failure(con: sqlite3.Connection, *keys: str) -> None:
    now = _now()
    for key in keys:
        row = con.execute("SELECT * FROM login_failures WHERE key = ?", (key,)).fetchone()
        if row is None or datetime.fromisoformat(row["window_start"]) < now - FAILURE_WINDOW:
            failures, start = 1, now
        else:
            failures, start = row["failures"] + 1, datetime.fromisoformat(row["window_start"])
        until = _iso(now + LOCKOUT) if failures >= MAX_FAILURES else None
        con.execute("INSERT OR REPLACE INTO login_failures VALUES (?, ?, ?, ?)", (key, failures, _iso(start), until))


def clear_failures(con: sqlite3.Connection, *keys: str) -> None:
    con.executemany("DELETE FROM login_failures WHERE key = ?", [(k,) for k in keys])


def authenticate(con: sqlite3.Connection, username: str, password: str, ip: str) -> int | None:
    """The user id, or None. Unknown users, wrong passwords and locked accounts look the same to the caller
    and take about as long."""
    keys = (f"user:{username.strip().lower()}", f"ip:{ip}")
    if locked(con, *keys):
        burn_time()
        return None
    row = con.execute("SELECT id, password_hash FROM users WHERE username = ?", (username.strip(),)).fetchone()
    if row is None:
        burn_time()
    elif verify_password(password, row["password_hash"]):
        clear_failures(con, *keys)
        con.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (db.utcnow(), row["id"]))
        db.audit(con, "signed_in", username.strip(), f"from {ip}")
        return int(row["id"])
    record_failure(con, *keys)
    db.audit(con, "sign_in_failed", username.strip()[:64], f"from {ip}")
    return None


# ---------- first admin ----------
def setup_token(data_dir: Path) -> str | None:
    """The one-time token for creating the first admin: made if missing, kept in an owner-only file."""
    path = data_dir / "setup-token"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text().strip() or None
    token = secrets.token_urlsafe(18)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    return token


def check_setup_token(data_dir: Path, offered: str) -> bool:
    path = data_dir / "setup-token"
    try:
        want = path.read_text().strip()
    except FileNotFoundError:
        return False
    return bool(want) and hmac.compare_digest(want.encode(), offered.strip().encode())


def remove_setup_token(data_dir: Path) -> None:
    (data_dir / "setup-token").unlink(missing_ok=True)
