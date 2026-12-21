"""Retention: old screenshots, runs, jobs and messages go; the latest run and the latest data stay."""
from datetime import datetime, timedelta, timezone

import pytest

from web_autopilot import automations, db, retention, scheduler
from web_autopilot.__main__ import main
from web_autopilot.engine import schema as s
from web_autopilot.settings import Settings

NOW = datetime(2027, 6, 1, tzinfo=timezone.utc)


def old(days):
    return (NOW - timedelta(days=days)).isoformat(timespec="milliseconds")


def test_cleanup(tmp_path, monkeypatch, capsys):
    settings = Settings(data_dir=tmp_path, run_retention_days=100, screenshot_retention_days=10)
    con = db.connect(settings.db_path)
    db.migrate(con)
    a = s.parse({"name": "r", "start_url": "https://a.example/", "allowed_domains": ["a.example"],
                 "steps": [{"type": "extract", "name": "d", "mode": "list", "row": "li", "fields": [{"name": "x"}]}]})
    v = automations.save(con, a, None)
    (tmp_path / "shots").mkdir()
    runs = []
    for age, with_data in ((400, True), (300, False), (200, False), (50, False), (5, False)):
        run_id = automations.create_run(con, v.automation_id, "manual", {}, None, v.id)
        shot = tmp_path / "shots" / f"{run_id}.png"
        shot.write_bytes(b"png")
        with db.transaction(con):
            con.execute("UPDATE runs SET status = 'failed', finished_at = ? WHERE id = ?", (old(age), run_id))
            con.execute("INSERT INTO run_steps(run_id, idx, step_id, type, status, started_at, finished_at, screenshot) "
                        "VALUES (?, 0, 's', 'click', 'failed', 'x', 'x', ?)", (run_id, f"shots/{run_id}.png"))
            con.execute("INSERT INTO outbox(event_key, run_id, recipient, subject, body, status, created_at, "
                        "updated_at) VALUES (?, ?, 'a@b.co', 's', 'b', 'sent', ?, ?)",
                        (f"k{run_id}", run_id, old(age), old(age)))
        if with_data:
            automations.store_outputs(con, v.automation_id, run_id, a, {"d": [{"x": "1"}]})
        runs.append(run_id)
    with db.transaction(con):
        con.execute("INSERT INTO run_steps(run_id, idx, step_id, type, status, started_at, finished_at, screenshot) "
                    "VALUES (?, 1, 's', 'click', 'failed', 'x', 'x', '../secret.key')", (runs[3],))
        con.execute("INSERT INTO run_steps(run_id, idx, step_id, type, status, started_at, finished_at, screenshot) "
                    "VALUES (?, 2, 's', 'click', 'failed', 'x', 'x', 'shots/gone.png')", (runs[3],))
        con.execute("INSERT INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, created_at, "
                    "updated_at) VALUES (?, 'old', 'x', 'x', 'done', ?, ?)", (v.automation_id, old(300), old(300)))
        con.execute("INSERT INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, created_at, "
                    "updated_at) VALUES (?, 'new', 'x', 'x', 'pending', ?, ?)", (v.automation_id, old(300), old(300)))
    (tmp_path / "secret.key").write_text("keep")
    counts = retention.cleanup(settings, con, NOW)
    left = [r[0] for r in con.execute("SELECT id FROM runs ORDER BY id")]
    assert left == [runs[0], runs[3], runs[4]]          # latest data (400 days) and runs within 100 days stay
    assert counts == {"screenshots": 4, "runs": 2, "jobs": 1, "messages": 1}   # 2 more went with their runs
    assert sorted(p.name for p in (tmp_path / "shots").iterdir()) == [f"{runs[4]}.png"]
    assert (tmp_path / "secret.key").read_text() == "keep"
    assert [r[0] for r in con.execute("SELECT occurrence_key FROM jobs")] == ["new"]
    assert retention.cleanup(settings, con, NOW) == {"screenshots": 0, "runs": 0, "jobs": 0, "messages": 0}
    assert not retention._remove(tmp_path, None)
    con.close()
    monkeypatch.setenv("WA_DATA_DIR", str(tmp_path))
    assert main(["cleanup"]) == 0 and "removed 0 screenshots" in capsys.readouterr().out
    monkeypatch.setenv("WA_RUN_RETENTION_DAYS", "0")
    with pytest.raises(SystemExit):
        main(["cleanup"])


def test_the_scheduler_runs_retention_hourly(tmp_path):
    settings = Settings(data_dir=tmp_path)
    con = db.connect(settings.db_path)
    db.migrate(con)
    con.close()
    calls, clock = [], [NOW]
    w = scheduler.Scheduler(settings, lambda r: (lambda: True), lambda r: True, clock=lambda: clock[0],
                            maintenance=lambda c: calls.append(clock[0]))
    w.tick()
    clock[0] += timedelta(minutes=30)
    w.tick()
    clock[0] += timedelta(minutes=31)
    w.tick()
    assert calls == [NOW, NOW + timedelta(minutes=61)]
