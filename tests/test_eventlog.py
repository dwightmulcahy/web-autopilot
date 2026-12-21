import logging
import os
import time

import pytest

from web_autopilot.core import EventLog


@pytest.fixture
def events(tmp_path):
    log = logging.getLogger("autopilot-test")
    log.setLevel(logging.DEBUG)
    handler = EventLog(tmp_path)
    log.addHandler(handler)
    yield log, handler
    log.removeHandler(handler)


def test_records_level_traceback_and_attachment(events, tmp_path):
    log, handler = events
    log.debug("hidden")
    log.info("hello %s", "you")
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed", extra={"attachment": tmp_path / "shots" / "a.png"})
    log.warning("outside", extra={"attachment": "/etc/passwd"})
    outside, failed, hello = handler.recent()
    assert (hello["level"], hello["message"], hello["attachment"]) == ("INFO", "hello you", None)
    assert "ValueError: boom" in failed["message"] and failed["attachment"] == tmp_path / "shots" / "a.png"
    assert outside["attachment"] is None
    assert len(handler.recent(level=logging.ERROR)) == 1


def test_prune_removes_only_old_diagnostics(events, tmp_path):
    log, handler = events
    log.info("new")
    old = time.time() - 20 * 86400
    for name in ("shots/2026-01-01/old.png", "steps/run/steps.log", "shots/new.png", "profiles/p/Cookies"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        if "new" not in name:
            os.utime(path, (old, old))
    with handler._db() as con:
        con.execute("INSERT INTO events(ts, level, source, message) VALUES (?, 20, 'x', 'ancient')", (old,))
    handler.prune()
    assert [e["message"] for e in handler.recent()] == ["new"]
    assert not (tmp_path / "shots/2026-01-01").exists() and not (tmp_path / "steps/run").exists()
    assert (tmp_path / "shots/new.png").exists() and (tmp_path / "profiles/p/Cookies").exists()


def test_row_limit(tmp_path):
    handler = EventLog(tmp_path, max_rows=3)
    for i in range(6):
        handler.handle(logging.makeLogRecord({"msg": str(i), "levelno": 20, "name": "t"}))
    handler.prune()
    assert [e["message"] for e in handler.recent()] == ["5", "4", "3"]


def test_event_log_file_is_private(tmp_path):
    EventLog(tmp_path / "new")
    assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "new" / "events.db").stat().st_mode & 0o777 == 0o600
