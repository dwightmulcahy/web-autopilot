"""Schedules: occurrence rules (including clock changes), the durable queue, leases, watchdog and recovery."""
import threading
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from web_autopilot import automations, db, scheduler
from web_autopilot.engine import schema as s
from web_autopilot.scheduler import Schedule, occurrences, wall_clock
from web_autopilot.settings import Settings

UTC = timezone.utc
NY = ZoneInfo("America/New_York")


def at(*args):
    return datetime(*args, tzinfo=UTC)


# ---------- rules ----------
@pytest.mark.parametrize("data, error", [
    ({"kind": "daily"}, "at least one time"), ({"kind": "interval", "days": []}, "at least one day"),
    ({"kind": "window", "start": "09:00", "end": "09:00"}, "must differ"),
    ({"kind": "interval", "every_minutes": 30, "jitter_minutes": 20}, "half the interval"),
    ({"kind": "interval", "every_minutes": 5}, "every_minutes"), ({"kind": "daily", "times": ["25:00"]}, "times"),
    ({"kind": "interval", "timezone": "Mars/Base"}, "unknown time zone"), ({"kind": "hourly"}, "kind"),
])
def test_schedule_rules(data, error):
    with pytest.raises(ValueError, match=error):
        Schedule.model_validate(data)


def test_interval_counts_real_minutes_across_clock_changes():
    sched = Schedule(kind="interval", every_minutes=60)
    anchor = at(2027, 3, 14, 5)            # midnight in New York
    found = occurrences(sched, NY, anchor, anchor, anchor + timedelta(hours=4))
    assert [t.hour for t in found] == [6, 7, 8, 9]                       # evenly spaced in UTC
    assert [t.astimezone(NY).hour for t in found] == [1, 3, 4, 5]        # the clock skipped 2:00
    weekdays = Schedule(kind="interval", every_minutes=1440, days=["mon"])
    assert [t.date() for t in occurrences(weekdays, UTC, at(2027, 1, 1), at(2027, 1, 1), at(2027, 1, 20))] == \
        [date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)]
    assert occurrences(sched, NY, anchor, anchor + timedelta(hours=10), anchor) == []


def test_daily_times_on_clock_change_days():
    assert wall_clock(date(2027, 3, 14), time(2, 30), NY).astimezone(NY).strftime("%H:%M %z") == "03:30 -0400"
    assert wall_clock(date(2027, 11, 7), time(1, 30), NY) == at(2027, 11, 7, 5, 30)        # the first 1:30
    sched = Schedule(kind="daily", times=["02:30", "01:30", "01:30"])
    spring = occurrences(sched, NY, at(2027, 1, 1), at(2027, 3, 14, 0), at(2027, 3, 15, 0))
    assert [t.astimezone(NY).strftime("%H:%M") for t in spring] == ["01:30", "03:30"]
    fall = occurrences(sched, NY, at(2027, 1, 1), at(2027, 11, 7, 0), at(2027, 11, 8, 0))
    assert len(fall) == 2 and fall[0] == at(2027, 11, 7, 5, 30)
    weekend = Schedule(kind="daily", times=["09:00"], days=["sat", "sun"], timezone="America/Costa_Rica")
    found = occurrences(weekend, weekend.zone(Settings()), at(2027, 1, 1), at(2027, 1, 1), at(2027, 1, 11))
    assert [t.astimezone(ZoneInfo("America/Costa_Rica")).date().weekday() for t in found] == [5, 6, 5, 6]


def test_window_can_cross_midnight():
    sched = Schedule(kind="window", start="22:00", end="01:00", every_minutes=60, days=["fri"])
    found = occurrences(sched, UTC, at(2027, 1, 1), at(2027, 1, 1), at(2027, 1, 3))
    assert found == [at(2027, 1, 1, 22), at(2027, 1, 1, 23), at(2027, 1, 2, 0)]


def test_jitter_is_stable_and_bounded():
    assert scheduler.jitter("k", 0) == timedelta(0)
    assert scheduler.jitter("k", 5) == scheduler.jitter("k", 5) <= timedelta(minutes=5)
    assert len({scheduler.jitter(str(i), 10) for i in range(20)}) > 1


def test_descriptions():
    assert scheduler.describe(Schedule(kind="interval", every_minutes=90)) == "every 90 min, every day"
    assert scheduler.describe(Schedule(kind="daily", times=["18:00", "07:30"], days=["mon", "fri"],
                                       jitter_minutes=5, timezone="UTC")) == "at 07:30, 18:00, Mon, Fri, ±5 min (UTC)"
    assert scheduler.describe(Schedule(kind="window", every_minutes=30)).startswith("every 30 min from 08:00 to 20:00")
    assert '"kind": "window"' in scheduler.as_json(Schedule(kind="window"))


# ---------- queue and worker ----------
@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "app.db")
    db.migrate(c)
    yield c
    c.close()


def make(con, tested=True, **kw):
    data = {"name": "sched", "start_url": "https://a.example/", "allowed_domains": ["a.example"],
            "steps": [{"type": "pause", "seconds": 0.1}], **kw}
    v = automations.save(con, s.parse(data), None)
    if tested:
        with db.transaction(con):
            con.execute("UPDATE automation_versions SET tested_at = 'x' WHERE id = ?", (v.id,))
    return v


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class Fake:
    """Stands in for the runner: records runs, and lets the test say when they finish."""
    def __init__(self):
        self.started, self.cancelled, self.done = [], [], set()

    def start(self, run_id):
        self.started.append(run_id)
        return lambda: run_id in self.done

    def cancel(self, run_id):
        self.cancelled.append(run_id)
        return True


def worker(tmp_path, clock, fake, **kw):
    return scheduler.Scheduler(Settings(data_dir=tmp_path), fake.start, fake.cancel, clock=clock, **kw)


def job_statuses(con):
    return [r["status"] for r in con.execute("SELECT status FROM jobs ORDER BY id")]


def test_only_tested_versions_without_secrets_can_be_scheduled(con):
    every = Schedule(kind="interval", every_minutes=60)
    for v, why in ((make(con, tested=False), "hasn't passed a test run"),
                   (make(con, name="b", variables=[{"name": "pw", "kind": "secret"}]), "secret values"),
                   (make(con, name="c", variables=[{"name": "term"}]), "without a default")):
        with pytest.raises(scheduler.ScheduleError, match=why):
            scheduler.save(con, v.automation_id, every, True, "dwight")
        scheduler.save(con, v.automation_id, every, False, "dwight")          # saving it off is fine
    ok = make(con, name="d", variables=[{"name": "term", "default": "x"}, {"name": "pw", "kind": "secret",
                                                                          "required": False}])
    scheduler.save(con, ok.automation_id, every, True, "dwight")
    assert scheduler.get(con, ok.automation_id)["enabled"] == 1


def test_planning_running_and_finishing(con, tmp_path):
    v = make(con)
    clock, fake = Clock(at(2027, 1, 1, 0, 0)), Fake()
    scheduler.save(con, v.automation_id, Schedule(kind="interval", every_minutes=60, grace_minutes=180), True,
                   "dwight", now=clock())
    w = worker(tmp_path, clock, fake)
    assert w.plan(con) == 0 and w.work(con) is None
    clock.now = at(2027, 1, 1, 2, 5)
    assert w.plan(con) == 2 and w.plan(con) == 0                       # each occurrence once
    job = w.work(con)
    run_id = fake.started[0]
    run = con.execute("SELECT kind, status FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert (run["kind"], run["status"]) == ("scheduled", "queued") and job_statuses(con) == ["leased", "pending"]
    assert w.work(con) is None                                         # one at a time
    with db.transaction(con):
        con.execute("UPDATE runs SET status = 'succeeded' WHERE id = ?", (run_id,))
    fake.done.add(run_id)
    assert w.work(con) is not None and job_statuses(con) == ["done", "leased"]
    assert con.execute("SELECT detail FROM jobs WHERE id = ?", (job,)).fetchone()[0] == "run succeeded"
    upcoming = scheduler.upcoming(con, Settings(), v.automation_id, now=clock())
    assert upcoming[0] == at(2027, 1, 1, 3) and len(upcoming) == 5
    assert [r["status"] for r in scheduler.jobs(con, v.automation_id)] == ["leased", "done"]


def test_busy_runner_and_late_jobs(con, tmp_path):
    v = make(con)
    clock, fake = Clock(at(2027, 1, 1)), Fake()
    scheduler.save(con, v.automation_id, Schedule(kind="interval", every_minutes=60, grace_minutes=10), True, "d",
                   now=clock())
    busy = [True]
    w = worker(tmp_path, clock, fake, busy=lambda: busy[0])
    clock.now = at(2027, 1, 1, 1, 1)
    w.plan(con)
    assert w.work(con) is None and job_statuses(con) == ["pending"]
    clock.now = at(2027, 1, 1, 1, 30)
    busy[0] = False
    w.work(con)
    assert job_statuses(con) == ["missed"] and fake.started == []


def test_downtime_missed_runs_and_catch_up(con, tmp_path):
    v = make(con)
    clock, fake = Clock(at(2027, 1, 1)), Fake()
    plan = Schedule(kind="interval", every_minutes=60, grace_minutes=30)
    scheduler.save(con, v.automation_id, plan, True, "d", now=clock())
    clock.now = at(2027, 1, 1, 3, 50)                  # down since midnight
    worker(tmp_path, clock, fake).plan(con)
    assert job_statuses(con) == ["missed", "missed", "missed"]
    scheduler.save(con, v.automation_id, plan.model_copy(update={"catch_up": True}), True, "d", now=clock())
    clock.now = at(2027, 1, 1, 6, 50)
    worker(tmp_path, clock, fake).plan(con)
    assert job_statuses(con)[3:] == ["missed", "missed", "pending"]
    clock.now = at(2027, 1, 9)                          # a week away: at most two days are planned
    worker(tmp_path, clock, fake).plan(con)
    assert len(job_statuses(con)) == 6 + 48


def test_blocked_runs_pause_the_schedule(con, tmp_path):
    v = make(con)
    clock, fake = Clock(at(2027, 1, 1)), Fake()
    scheduler.save(con, v.automation_id, Schedule(kind="interval", every_minutes=60), True, "d", now=clock())
    w = worker(tmp_path, clock, fake)
    clock.now = at(2027, 1, 1, 1, 1)
    w.plan(con)
    w.work(con)
    run_id = fake.started[0]
    with db.transaction(con):
        con.execute("UPDATE runs SET status = 'blocked' WHERE id = ?", (run_id,))
    fake.done.add(run_id)
    w.work(con)
    paused = scheduler.get(con, v.automation_id)["paused_reason"]
    assert "was blocked" in paused and scheduler.upcoming(con, Settings(), v.automation_id) == []
    clock.now = at(2027, 1, 1, 3, 1)
    assert w.plan(con) == 0                             # nothing planned while paused
    assert scheduler.resume(con, v.automation_id, "dwight", now=clock()) and not scheduler.resume(con, 999, "x")
    clock.now = at(2027, 1, 1, 4, 1)
    assert w.plan(con) == 1                             # only times after the resume


def test_watchdog_skips_and_recovery(con, tmp_path):
    v = make(con, limits={"run_timeout": 10})
    clock, fake = Clock(at(2027, 1, 1)), Fake()
    scheduler.save(con, v.automation_id, Schedule(kind="interval", every_minutes=60), True, "d", now=clock())
    w = worker(tmp_path, clock, fake)
    clock.now = at(2027, 1, 1, 1, 1)
    w.plan(con)
    w.work(con)
    clock.now += timedelta(minutes=5)                   # lease: 10 s + 2 min
    w.work(con)
    assert fake.cancelled == fake.started and job_statuses(con) == ["interrupted"]
    assert "watchdog" in scheduler.jobs(con, v.automation_id)[0]["detail"]
    # untested version: the next job is skipped
    automations.save(con, v.automation.model_copy(update={"description": "changed"}), None)
    clock.now = at(2027, 1, 1, 2, 1)
    w.plan(con)
    w.work(con)
    assert job_statuses(con)[-1] == "skipped" and "test run" in scheduler.jobs(con, v.automation_id)[0]["detail"]
    # a pending job of a schedule turned off is cancelled; one left over is skipped
    with db.transaction(con):
        con.execute("INSERT INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, created_at, "
                    "updated_at) VALUES (?, 'x', ?, ?, 'pending', 'n', 'n')",
                    (v.automation_id, "2027-01-01T02:30:00+00:00", "2027-01-01T02:30:00+00:00"))
        con.execute("UPDATE schedules SET enabled = 0")
    clock.now = at(2027, 1, 1, 2, 31)
    w.work(con)
    assert job_statuses(con)[-1] == "skipped"
    with db.transaction(con):
        con.execute("UPDATE jobs SET status = 'leased' WHERE id = 1")
    assert scheduler.recover(con) == 1 and job_statuses(con)[0] == "interrupted"


def test_changing_or_stopping_cancels_pending_jobs_and_cancel_job(con, tmp_path):
    v = make(con)
    clock, fake = Clock(at(2027, 1, 1)), Fake()
    plan = Schedule(kind="interval", every_minutes=60, grace_minutes=180)
    scheduler.save(con, v.automation_id, plan, True, "d", now=clock())
    w = worker(tmp_path, clock, fake, busy=lambda: True)
    clock.now = at(2027, 1, 1, 2, 1)
    w.plan(con)
    first, second = [r["id"] for r in con.execute("SELECT id FROM jobs ORDER BY id")]
    assert scheduler.cancel_job(con, first, "dwight")["status"] == "pending" and job_statuses(con)[0] == "cancelled"
    assert scheduler.cancel_job(con, 99, "dwight") is None
    scheduler.save(con, v.automation_id, plan.model_copy(update={"every_minutes": 120}), True, "d", now=clock())
    assert job_statuses(con) == ["cancelled", "cancelled"]
    with db.transaction(con):
        con.execute("UPDATE jobs SET status = 'leased' WHERE id = ?", (second,))
    assert scheduler.cancel_job(con, second, "dwight")["status"] == "leased"      # caller cancels its run
    scheduler.save(con, v.automation_id, plan, False, "d", now=clock())
    assert scheduler.upcoming(con, Settings(), v.automation_id) == []


def test_ticks_in_a_thread(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path)
    c = db.connect(settings.db_path)
    db.migrate(c)
    with db.transaction(c):
        c.execute("INSERT INTO automations(uuid, name, created_at, updated_at) VALUES ('u', 'n', 'x', 'x')")
        c.execute("INSERT INTO automation_versions(automation_id, version, digest, definition, created_at) "
                  "VALUES (1, 1, 'd', '{}', 'x')")
        c.execute("INSERT INTO runs(automation_id, version_id, kind, status, created_at) "
                  "VALUES (1, 1, 'scheduled', 'running', 'x')")
        c.execute("INSERT INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, run_id, created_at, "
                  "updated_at) VALUES (1, 'k', 'x', 'x', 'leased', 1, 'x', 'x')")
    c.close()
    ticked = threading.Event()
    w = scheduler.Scheduler(settings, lambda r: (lambda: True), lambda r: True)
    monkeypatch.setattr(w, "plan", lambda con: ticked.set() or 1 / 0)
    w.start(every=0.01)
    assert ticked.wait(5)
    w.stop()
    c = db.connect(settings.db_path)
    assert c.execute("SELECT status FROM jobs").fetchone()[0] == "interrupted"
    c.close()
