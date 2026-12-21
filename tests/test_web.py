"""The web app through FastAPI's test client: setup, sign-in, throttling, CSRF, sessions and headers."""
import html
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from web_autopilot import db, security
from web_autopilot.settings import Settings
from web_autopilot.web.app import COOKIE, create_app

PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def fast_hashing(monkeypatch):
    monkeypatch.setattr(security, "_N", 2**10)


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", cookie_secure=False)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings), base_url="http://testserver") as c:
        yield c


def token(settings):
    return (settings.data_dir / "setup-token").read_text().strip()


def csrf(html):
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def setup_admin(client, settings, username="dwight", password=PASSWORD):
    return client.post("/setup", data={"token": token(settings), "username": username, "password": password,
                                       "confirm": password}, follow_redirects=False)


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "version": client.get("/health").json()["version"],
                                            "schema": len(db.migrations())}


def test_first_start_needs_setup_with_the_token(capsys, client, settings):
    assert token(settings) in capsys.readouterr().err
    assert (settings.data_dir / "setup-token").stat().st_mode & 0o077 == 0
    assert client.get("/login", follow_redirects=False).headers["location"] == "/setup"
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    bad = client.post("/setup", data={"token": "nope", "username": "dwight", "password": PASSWORD, "confirm": PASSWORD})
    assert bad.status_code == 400 and "setup token" in bad.text
    assert client.post("/setup", data={"token": token(settings), "username": "dwight", "password": PASSWORD,
                                       "confirm": "different"}).status_code == 400
    assert "at least 12" in client.post("/setup", data={"token": token(settings), "username": "dwight",
                                                         "password": "short", "confirm": "short"}).text
    response = setup_admin(client, settings)
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert not (settings.data_dir / "setup-token").exists()
    assert "dwight" in client.get("/").text
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/login"


def test_setup_is_closed_once_an_admin_exists(client, settings):
    setup_admin(client, settings)
    client.cookies.clear()
    (settings.data_dir / "setup-token").write_text("again\n")
    response = client.post("/setup", data={"token": "again", "username": "eve", "password": PASSWORD,
                                           "confirm": PASSWORD}, follow_redirects=False)
    assert response.headers["location"] == "/login"
    con = sqlite3.connect(settings.db_path)
    assert [r[0] for r in con.execute("SELECT username FROM users")] == ["dwight"]


def test_guessing_the_setup_token_is_throttled(client, settings):
    for _ in range(security.MAX_FAILURES):
        client.post("/setup", data={"token": "guess", "username": "x", "password": PASSWORD, "confirm": PASSWORD})
    assert client.post("/setup", data={"token": token(settings), "username": "dwight", "password": PASSWORD,
                                       "confirm": PASSWORD}).status_code == 400


def sign_in(client, username="dwight", password=PASSWORD):
    return client.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def test_sign_in_cookie_and_sign_out(client, settings):
    setup_admin(client, settings)
    client.cookies.clear()
    response = sign_in(client)
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
    home = client.get("/")
    assert home.status_code == 200 and "Sign out" in home.text
    stored = sqlite3.connect(settings.db_path).execute("SELECT token_hash FROM sessions").fetchall()
    assert client.cookies[COOKIE] not in str(stored)            # only the hash is kept
    assert client.post("/logout", data={"csrf": csrf(home.text)}, follow_redirects=False).status_code == 303
    assert client.get("/", follow_redirects=False).status_code == 303


def test_secure_cookies_by_default(tmp_path):
    with TestClient(create_app(Settings(data_dir=tmp_path)), base_url="https://testserver") as c:
        setup_admin(c, Settings(data_dir=tmp_path))
        c.cookies.clear()
        assert "Secure" in sign_in(c).headers["set-cookie"]


def test_wrong_passwords_lock_the_account_for_everyone(client, settings):
    setup_admin(client, settings)
    client.cookies.clear()
    unknown = sign_in(client, "nobody", "whatever-password")
    for _ in range(security.MAX_FAILURES):
        wrong = sign_in(client, password="wrong password!")
    assert wrong.status_code == unknown.status_code == 401 and wrong.text.count("Wrong username") == 1
    assert sign_in(client).status_code == 401                   # right password, but locked
    con = db.connect(settings.db_path)
    with db.transaction(con):
        con.execute("UPDATE login_failures SET locked_until = ?",
                    ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))
    assert sign_in(client).status_code == 303
    left = [r[0] for r in con.execute("SELECT key FROM login_failures")]
    assert left == ["user:nobody"]          # the signed-in user's and this address's counters are cleared


def test_failures_outside_the_window_start_over(settings):
    from web_autopilot.settings import prepare_data_dir
    prepare_data_dir(settings.data_dir)
    con = db.connect(settings.db_path)
    db.migrate(con)
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    con.execute("INSERT INTO login_failures VALUES ('user:x', 4, ?, NULL)", (old,))
    security.record_failure(con, "user:x")
    assert con.execute("SELECT failures FROM login_failures").fetchone()[0] == 1


def test_posts_need_the_form_token_and_the_same_origin(client, settings):
    setup_admin(client, settings)
    assert client.post("/logout", data={"csrf": "forged"}).status_code == 403
    assert client.post("/logout", data={"csrf": csrf(client.get("/").text)},
                       headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/login", data={"username": "dwight", "password": PASSWORD},
                       headers={"referer": "https://evil.example/x"}).status_code == 403


def test_expired_and_garbage_sessions_are_refused(client, settings):
    setup_admin(client, settings)
    con = db.connect(settings.db_path)
    with db.transaction(con):
        con.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
    assert client.get("/", follow_redirects=False).status_code == 303
    client.cookies.set(COOKIE, "x" * 500)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_change_password_signs_out_other_sessions(client, settings):
    setup_admin(client, settings)
    other = TestClient(client.app)
    sign_in(other)
    form = csrf(client.get("/password").text)

    def change(current, new, confirm=None):
        return html.unescape(client.post("/password", data={"csrf": form, "current_password": current, "new": new,
                                                            "confirm": confirm or new}).text)
    assert "isn't right" in change("wrong", "another long password")
    assert "don't match" in change(PASSWORD, "another long password", "other")
    assert "at least 12" in change(PASSWORD, "short")
    assert "Password changed" in change(PASSWORD, "another long password")
    assert other.get("/", follow_redirects=False).status_code == 303
    assert client.get("/").status_code == 200
    client.cookies.clear()
    assert sign_in(client, password="another long password").status_code == 303


def test_security_headers(client):
    response = client.get("/login")
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert "cache-control" not in client.get("/static/app.css").headers or \
        client.get("/static/app.css").headers.get("cache-control") != "no-store"
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_unknown_settings_are_logged(tmp_path, caplog):
    create_app(Settings(data_dir=tmp_path, unknown=("WA_TYPO",)))
    assert "Unknown setting WA_TYPO" in caplog.text


def test_page_text_is_escaped(client, settings):
    response = client.post("/setup", data={"token": "x", "username": "<script>alert(1)</script>", "password": "p",
                                           "confirm": "p"})
    assert "<script>alert(1)" not in response.text and "&lt;script&gt;" in response.text


# ---------- security helpers ----------
def test_password_hashes():
    stored = security.hash_password("pw-123456789012")
    assert security.verify_password("pw-123456789012", stored) and not security.verify_password("pw", stored)
    assert not security.verify_password("x", "md5$abc") and not security.verify_password("x", "garbage")
    assert not security.verify_password("x" * 300, stored)
    assert security.password_problem("x" * 300) and security.password_problem("dwightdwight1", "DWIGHTDWIGHT1")


def test_usernames_are_checked(settings):
    from web_autopilot.settings import prepare_data_dir
    prepare_data_dir(settings.data_dir)
    con = db.connect(settings.db_path)
    db.migrate(con)
    for bad in ("", "has space", "x" * 65):
        with pytest.raises(ValueError, match="Usernames"):
            security.create_user(con, bad, PASSWORD)


def test_setup_token_helpers(tmp_path):
    assert not security.check_setup_token(tmp_path, "x")
    t = security.setup_token(tmp_path)
    assert security.setup_token(tmp_path) == t and security.check_setup_token(tmp_path, f" {t} ")
    (tmp_path / "setup-token").write_text("")
    assert security.setup_token(tmp_path) is None and not security.check_setup_token(tmp_path, "")
