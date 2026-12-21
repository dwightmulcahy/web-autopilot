import threading
from datetime import datetime, timedelta, timezone

import pytest

from web_autopilot.core import AlreadyRunning, Blocked, BrowserConfig, JobRunner, RunLock, Schedule, StateStore


class Clock:
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


class Session:
    shots = []

    def __init__(self, config):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def screenshot(self, tag):
        self.shots.append(tag)


def runner(tmp_path, job, clock, **kw):
    return JobRunner("job", job, BrowserConfig(data_dir=tmp_path), Schedule(jitter=0), session_factory=Session,
                     now=clock, **kw)


def test_schedule_survives_a_restart(tmp_path):
    clock = Clock()
    assert runner(tmp_path, lambda s: 42, clock).run_once().value == 42
    again = runner(tmp_path, lambda s: 43, clock)
    assert again.run_once().status == "not_due"
    assert again.run_once(force=True).value == 43
    clock.t += timedelta(days=1)
    assert again.run_once().status == "ok"


def test_failures_back_off_and_a_success_resets(tmp_path):
    clock, fail = Clock(), [True]

    def job(session):
        if fail[0]:
            raise ValueError("x")
    r = runner(tmp_path, job, clock)
    waits = []
    for _ in range(5):
        o = r.run_once()
        waits.append(o.next_at - clock.t)
        clock.t = o.next_at
    assert waits == [*Schedule().retries, timedelta(days=1)] and o.failures == 5
    assert Session.shots[-1] == "job-failed"
    fail[0] = False
    assert r.run_once().failures == 0


def test_a_block_pauses_even_forced_runs(tmp_path):
    clock, calls = Clock(), []

    def job(session):
        calls.append(1)
        raise Blocked("home", "HTTP 403")
    r = runner(tmp_path, job, clock)
    o = r.run_once()
    assert o.status == "blocked" and o.next_at - clock.t == timedelta(hours=36)
    assert r.run_once(force=True).status == "not_due" and len(calls) == 1
    assert all(Schedule(jitter=0.5).delay("blocked", 1) >= timedelta(hours=36) for _ in range(50))


def test_only_one_run_at_a_time(tmp_path):
    r = runner(tmp_path, lambda s: None, Clock())
    with RunLock(tmp_path / "job.lock"):
        assert r.run_once().status == "already_running"
        with pytest.raises(AlreadyRunning, match="pid"):
            RunLock(tmp_path / "job.lock").acquire()
    assert r.run_once().status == "ok"


def test_broken_notification_does_not_break_the_job(tmp_path):
    def boom(outcome):
        raise RuntimeError
    assert runner(tmp_path, lambda s: 1, Clock(), on_outcome=boom).run_once().status == "ok"


def test_run_forever_stops(tmp_path):
    stop = threading.Event()
    runner(tmp_path, lambda s: stop.set(), Clock()).run_forever(stop)
    assert StateStore(tmp_path / "job.json").get("status") == "ok"
