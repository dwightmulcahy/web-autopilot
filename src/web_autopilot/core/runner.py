"""Run a job on a schedule: one at a time, with backoff after failures and a long pause after a block."""
import logging
import random
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .browser import BrowserConfig, BrowserSession
from .errors import AlreadyRunning, Blocked, PageBudgetExceeded
from .protection import describe
from .lock import RunLock
from .state import StateStore

log = logging.getLogger(__name__)


@dataclass
class Schedule:
    every: timedelta = timedelta(days=1)
    jitter: float = 0.1                 # each wait varies by up to this fraction, either way
    retries: tuple[timedelta, ...] = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=6),
                                      timedelta(days=1))
    block_pause: timedelta = timedelta(hours=36)
    # After a successful run, start at a random time in the next of these daily windows (local time) instead
    # of after `every`. habit_windows(key) gives a stable set per user.
    windows: list[tuple[time, time]] = field(default_factory=list)
    skip_chance: float = 0.0            # chance of leaving out a whole day (windows only)
    min_gap: timedelta = timedelta(minutes=20)
    timezone: str | None = None         # for windows; default: the machine's

    def next_slot(self, now, rng=random, days=30):
        """A random time in the next window that starts at least min_gap from now, not in the window now is in.
        None if no window is found within `days`."""
        zone = ZoneInfo(self.timezone) if self.timezone else now.astimezone().tzinfo
        local = now.astimezone(zone)
        for offset in range(days):
            day = local.date() + timedelta(days=offset)
            if offset and rng.random() < self.skip_chance:
                continue
            for start, end in sorted(self.windows):
                lo, hi = datetime.combine(day, start, zone), datetime.combine(day, end, zone)
                if lo <= local < hi or hi <= local + self.min_gap:
                    continue
                lo = max(lo, local + self.min_gap)
                return lo + (hi - lo) * rng.random()
        return None

    def delay(self, status, failures, rng=random):
        if status == "blocked":
            return self.block_pause * (1 + rng.uniform(0, self.jitter))     # never shorter
        base = self.every if status == "ok" else self.retries[min(failures, len(self.retries)) - 1]
        return base * (1 + rng.uniform(-self.jitter, self.jitter))


@dataclass(frozen=True)
class Outcome:
    status: str                         # ok, failed, blocked, over_budget, not_due, already_running
    value: Any = None
    error: Exception | None = None
    failures: int = 0                   # in a row
    next_at: datetime | None = None


@dataclass
class JobRunner:
    """JobRunner("noip", job, BrowserConfig(profile="noip")).run_forever(). `job(session)` gets an open
    BrowserSession. When the next run is due survives restarts (data_dir/<name>.json)."""
    name: str
    job: Callable[[BrowserSession], Any]
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    schedule: Schedule = field(default_factory=Schedule)
    on_outcome: Callable[[Outcome], None] | None = None     # e.g. send a notification
    session_factory: Callable[[BrowserConfig], Any] = BrowserSession
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def __post_init__(self):
        self.state = StateStore(self.browser.data_dir / f"{self.name}.json")

    def next_at(self):
        saved = self.state.get("next_at")
        return datetime.fromisoformat(saved) if saved else None

    def run_once(self, force=False):
        """Run now if it's due. force=True ignores the schedule, but not a pause after a block."""
        try:
            with RunLock(self.browser.data_dir / f"{self.name}.lock"):
                due = self.next_at()
                if due and due > self.now() and not (force and self.state.get("status") != "blocked"):
                    return Outcome("not_due", next_at=due)
                outcome = self._run()
        except AlreadyRunning as e:
            return Outcome("already_running", error=e)
        if self.on_outcome:
            try:
                self.on_outcome(outcome)
            except Exception:
                log.exception("%s: on_outcome failed", self.name)
        return outcome

    def _run(self):
        value: Any = None
        error: Exception | None = None
        shot = None
        try:
            with self.session_factory(self.browser) as session:
                try:
                    value = self.job(session)
                except (Blocked, PageBudgetExceeded):
                    raise
                except Exception:
                    shot = session.screenshot(f"{self.name}-failed")
                    raise
            status = "ok"
        except Blocked as e:
            status, error = "blocked", e
            log.error("%s: %s (bot protection: %s)", self.name, e, describe(e.protection),
                      extra={"attachment": e.screenshot})
        except PageBudgetExceeded as e:
            status, error = "over_budget", e
            log.warning("%s: %s", self.name, e)
        except Exception as e:
            status, error = "failed", e
            log.exception("%s failed", self.name, extra={"attachment": shot})
        failures = {"ok": 0, "over_budget": self.state.get("failures", 0)}.get(status, self.state.get("failures", 0) + 1)
        if status == "over_budget":     # tomorrow, local time
            local = self.now().astimezone()
            next_at = (local + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
        else:
            slot = self.schedule.next_slot(self.now()) if status == "ok" and self.schedule.windows else None
            next_at = slot or self.now() + self.schedule.delay(status, failures)
        self.state.update({"status": status, "failures": failures, "next_at": next_at.isoformat(),
                           "last_run": self.now().isoformat(), "error": str(error) if error else None})
        return Outcome(status, value, error, failures, next_at)

    def run_forever(self, stop=None):
        """Blocks until the threading.Event `stop` is set."""
        stop = stop or threading.Event()
        while not stop.is_set():
            outcome = self.run_once()
            wait = (outcome.next_at - self.now()).total_seconds() if outcome.next_at else 60
            stop.wait(min(max(wait, 1), 3600))
