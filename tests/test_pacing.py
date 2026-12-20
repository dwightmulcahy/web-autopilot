import dataclasses
import random
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from web_autopilot.core import (BrowserConfig, BrowserSession, JobRunner, PageBudgetExceeded, Schedule, daily_budget,
                           habit_windows, step_pause, visit_order)

CR = ZoneInfo("America/Costa_Rica")


def test_step_pause_stays_in_bounds_and_sometimes_breaks():
    rng = random.Random(1)
    pauses = [step_pause(10, 20, rng) for _ in range(2000)]
    assert min(pauses) >= 6 and max(pauses) <= 60 + 180
    assert 50 < sum(p > 60 for p in pauses) < 300        # breaks about 7% of the time


def test_visit_order_keeps_every_item():
    orders = {tuple(visit_order(range(5), random.Random(s))) for s in range(60)}
    assert all(sorted(o) == list(range(5)) for o in orders)
    assert (0, 1, 2, 3, 4) in orders and (4, 3, 2, 1, 0) in orders and len(orders) > 3


def test_daily_budget_is_stable_for_a_day():
    day = date(2026, 3, 1)
    assert daily_budget("a", 100, 200, day) == daily_budget("a", 100, 200, day)
    assert {daily_budget("a", 100, 200, day + timedelta(n)) for n in range(20)} != {daily_budget("a", 100, 200, day)}
    assert all(100 <= daily_budget(k, 100, 200, day) <= 200 for k in "abcdefgh")


def test_habit_windows_are_stable_per_key():
    assert habit_windows("alice") == habit_windows("alice")
    assert len({tuple(habit_windows(k)) for k in "abcdefghij"}) > 2
    for k in "abcdefghij":
        w = habit_windows(k)
        assert 2 <= len(w) <= 3 and all(s < e for s, e in w) and w == sorted(w)


def schedule(**kw):
    return Schedule(windows=[(time(7), time(9)), (time(19), time(21))], timezone="America/Costa_Rica", **kw)


def at(hour, minute=0, day=1):
    return datetime(2026, 3, day, hour, minute, tzinfo=CR)


@pytest.mark.parametrize("now, lo, hi", [
    (at(6), at(7), at(9)),                  # before the first window
    (at(7, 30), at(19), at(21)),            # inside one: the next
    (at(8, 50), at(19), at(21)),            # too close to the end
    (at(22), at(7, day=2), at(9, day=2)),   # tomorrow
])
def test_next_slot(now, lo, hi):
    for seed in range(20):
        slot = schedule().next_slot(now, random.Random(seed))
        assert lo <= slot <= hi and slot - now >= timedelta(minutes=20)


def test_skipped_days():
    slots = [schedule(skip_chance=0.5).next_slot(at(22), random.Random(s)).date() for s in range(200)]
    assert date(2026, 3, 2) in slots and date(2026, 3, 3) in slots
    assert schedule(skip_chance=1).next_slot(at(22)) is None


def test_runner_uses_windows(tmp_path):
    class Session:
        def __init__(self, config):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass
    now = at(10).astimezone(timezone.utc)
    o = JobRunner("j", lambda s: 1, BrowserConfig(data_dir=tmp_path), schedule(), session_factory=Session,
                  now=lambda: now).run_once()
    assert at(19) <= o.next_at <= at(21)


def test_restore_chrome_defaults_never_drops_the_automation_flag():
    options = BrowserSession(BrowserConfig(restore_chrome_defaults=True))._options({})
    assert "--disable-popup-blocking" in options["ignore_default_args"]
    assert "--enable-automation" not in options["ignore_default_args"]
    assert "ignore_default_args" not in BrowserSession(BrowserConfig())._options({})


def test_ranged_budget_and_interval(site, config):
    slept = []
    config = dataclasses.replace(config, profile="ranged", max_pages_per_day=(2, 2), min_page_interval=(5, 10))
    with BrowserSession(config, sleep=slept.append) as s:
        s.open(site.url + "/home")
        s.open(site.url + "/home")
        with pytest.raises(PageBudgetExceeded):
            s.open(site.url + "/home")
    assert len(slept) == 1 and 2 < slept[0] <= 210
