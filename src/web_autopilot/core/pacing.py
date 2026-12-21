"""Vary when and how fast a job works: pauses, order, daily budgets and time-of-day windows."""
import hashlib
import math
import random
from datetime import date, time

DEFAULT_SLOTS = {"morning": (time(6, 30), time(9, 0)), "midday": (time(11, 30), time(13, 30)),
                 "evening": (time(18, 0), time(22, 0))}


def _seeded(*parts):
    return random.Random(int(hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest(), 16))


def step_pause(lo, hi, rng=random, break_chance=0.07, break_range=(45, 180)):
    """Seconds between steps: log-normal around the middle of (lo, hi), so most gaps are alike, some short,
    a few long; now and then a longer break."""
    pause = min(max(rng.lognormvariate(math.log((lo + hi) / 2), 0.45), lo * 0.6), hi * 3)
    return pause + (rng.uniform(*break_range) if rng.random() < break_chance else 0)


def visit_order(items, rng=random):
    """Usually as given, sometimes reversed, sometimes shuffled."""
    items, r = list(items), rng.random()
    if r < 0.6:
        return items
    if r < 0.8:
        return items[::-1]
    rng.shuffle(items)
    return items


def daily_budget(key, lo, hi, day=None):
    """A number in [lo, hi] that stays the same for `key` all day."""
    return _seeded("budget", key, day or date.today()).randint(lo, hi)


def habit_windows(key, slots=DEFAULT_SLOTS, jitter_minutes=20):
    """Two or three of `slots` for `key`, edges moved by up to `jitter_minutes`; the same every day.
    Use as Schedule(windows=...)."""
    r = _seeded("habits", key)
    names = sorted(slots)
    chosen = r.sample(names, min(len(names), 3 if r.random() < 0.4 else 2))

    def move(t):
        minutes = min(max(t.hour * 60 + t.minute + r.randint(-jitter_minutes, jitter_minutes), 0), 24 * 60 - 1)
        return time(minutes // 60, minutes % 60)
    windows = []
    for name in sorted(chosen, key=lambda n: slots[n]):
        start, end = slots[name]
        start, end = move(start), move(end)
        if end > start:
            windows.append((start, end))
    return windows
