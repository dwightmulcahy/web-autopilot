import pytest

from web_autopilot import __main__ as cli
from web_autopilot import db, security


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "_N", 2**10)
    for key in [k for k in __import__("os").environ if k.startswith("WA_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("WA_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


def test_migrate_twice(capsys, env):
    assert cli.main(["migrate"]) == 0 and "applied [1, " in capsys.readouterr().out
    assert cli.main(["migrate"]) == 0 and "up to date" in capsys.readouterr().out


def test_create_admin_asks_for_the_password_twice(monkeypatch, capsys, env):
    answers = iter(["correct horse battery", "correct horse battery"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    (env.mkdir(parents=True, mode=0o700))
    (env / "setup-token").write_text("t\n")
    assert cli.main(["create-admin", "dwight"]) == 0 and "Admin dwight created" in capsys.readouterr().out
    assert not (env / "setup-token").exists()
    con = db.connect(env / "app.db")
    assert con.execute("SELECT username, is_admin FROM users").fetchone()[:] == ("dwight", 1)


def test_create_admin_refusals(monkeypatch, capsys, env):
    answers = iter(["correct horse battery", "typo"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    assert cli.main(["create-admin", "dwight"]) == 1 and "don't match" in capsys.readouterr().err
    settings = cli._settings()
    assert cli.create_admin(settings, "dwight", "short") == 1 and "at least 12" in capsys.readouterr().err
    assert cli.create_admin(settings, "dwight", "correct horse battery") == 0
    assert cli.create_admin(settings, "DWIGHT", "correct horse battery") == 1
    assert "already exists" in capsys.readouterr().err


def test_check_reports_each_item(monkeypatch, capsys, env):
    monkeypatch.setenv("WA_SURPRISE", "1")
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/Xvfb")
    monkeypatch.setattr(cli.os, "geteuid", lambda: 1000)
    assert cli.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "ok  data folder" in out and f"ok  database: schema 0 of {len(db.migrations())}" in out and "unknown WA_SURPRISE" in out
    monkeypatch.setattr(cli.os, "geteuid", lambda: 0)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "BAD browser sandbox" in out and "BAD virtual display" in out


def test_check_with_an_unusable_data_folder(monkeypatch, capsys, env):
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text("a file, not a folder")
    assert cli.main(["check"]) == 1
    assert "BAD data folder" in capsys.readouterr().out


def test_bad_settings_exit_with_the_list(monkeypatch, capsys):
    monkeypatch.setenv("WA_PORT", "x")
    with pytest.raises(SystemExit) as e:
        cli.main(["check"])
    assert e.value.code == 2 and "WA_PORT" in capsys.readouterr().err


def test_serve_starts_uvicorn_with_the_app(monkeypatch, env):
    started = {}
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: started.update(app=app, **kw))
    assert cli.main(["serve"]) == 0
    assert started["port"] == 8080 and started["host"] == "127.0.0.1" and started["server_header"] is False
    assert env.stat().st_mode & 0o777 == 0o700 and (env / "events.db").stat().st_mode & 0o777 == 0o600
    import logging
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, "_web_autopilot", False)]:
        root.removeHandler(handler)
