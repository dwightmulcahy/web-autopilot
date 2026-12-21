"""Schedules and the worker that runs them.

Each occurrence becomes one job with a unique key, so it can run at most once. One job is leased at a time and
runs through the same one-at-a-time runner as manual runs. A lease that outlives the run's own time limit is
cancelled by the watchdog. After a restart, leased jobs are marked interrupted (never repeated) and occurrences
missed while the app was down are recorded as missed, or one is run if catch_up is on.

Times: interval schedules count real minutes from an anchor, so clock changes don't move them. Daily and window
schedules follow the wall clock in their time zone: a time that doesn't exist on a spring-forward day moves
forward by the gap (02:30 runs at 03:30), and a time that happens twice on a fall-back day runs once (the first)."""
import hashlib
import json
import logging
import os
import socket
import sqlite3
import threading
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import automations, db
from .settings import Settings

log = logging.getLogger(__name__)
Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS: tuple[Day, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HHMM = r"^(?:[01]\d|2[0-3]):[0-5]\d$"
UTC = timezone.utc
MAX_PLAN = timedelta(days=2)        # never plan further back than this after downtime


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["interval", "daily", "window"]
    every_minutes: Annotated[int, Field(ge=15, le=10080)] = 60          # interval and window
    times: Annotated[list[Annotated[str, Field(pattern=HHMM)]], Field(max_length=24)] = []     # daily
    start: Annotated[str, Field(pattern=HHMM)] = "08:00"                 # window
    end: Annotated[str, Field(pattern=HHMM)] = "20:00"
    days: Annotated[list[Day], Field(max_length=7)] = list(DAYS)
    timezone: str | None = None                                         # None: WA_TIMEZONE
    jitter_minutes: Annotated[int, Field(ge=0, le=60)] = 0
    grace_minutes: Annotated[int, Field(ge=1, le=1440)] = 30            # how late a run may still start
    catch_up: bool = False                                              # after downtime, run the latest missed one

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (KeyError, ValueError) as e:
                raise ValueError(f"unknown time zone {value!r}") from e
        return value

    @model_validator(mode="after")
    def _check(self):
        if self.kind == "daily" and not self.times:
            raise ValueError("a daily schedule needs at least one time")
        if not self.days:
            raise ValueError("pick at least one day")
        if self.kind == "window" and self.start == self.end:
            raise ValueError("the window's start and end must differ")
        if self.jitter_minutes * 2 > self.every_minutes and self.kind != "daily":
            raise ValueError("jitter must be at most half the interval")
        return self

    def zone(self, settings: Settings) -> ZoneInfo:
        return ZoneInfo(self.timezone or settings.timezone)


def _hm(text: str) -> time:
    h, m = text.split(":")
    return time(int(h), int(m))


def wall_clock(day: date, at: time, tz: ZoneInfo) -> datetime:
    """The UTC instant of a wall-clock time. A time skipped by a spring-forward change moves forward by the gap
    (02:30 becomes 03:30); a time repeated by a fall-back change is the first one."""
    return datetime.combine(day, at, tzinfo=tz).replace(fold=0).astimezone(UTC)


def occurrences(s: Schedule, tz: ZoneInfo, anchor: datetime, after: datetime, until: datetime) -> list[datetime]:
    """Planned instants (UTC) with after < t <= until."""
    out: list[datetime] = []
    if s.kind == "interval":
        step = timedelta(minutes=s.every_minutes)
        k = max(0, int((after - anchor) / step))
        t = anchor + k * step
        while t <= until:
            if t > after and DAYS[t.astimezone(tz).weekday()] in s.days:
                out.append(t)
            t += step
        return out
    first, last = after.astimezone(tz).date() - timedelta(days=1), until.astimezone(tz).date()
    day = first
    while day <= last:
        if DAYS[day.weekday()] in s.days:
            if s.kind == "daily":
                candidates = [wall_clock(day, _hm(x), tz) for x in sorted(set(s.times))]
            else:
                start, end = _hm(s.start), _hm(s.end)
                begin = datetime.combine(day, start)
                finish = datetime.combine(day + timedelta(days=1) if end <= start else day, end)
                candidates, wall = [], begin
                while wall < finish:
                    candidates.append(wall_clock(wall.date(), wall.time(), tz))
                    wall += timedelta(minutes=s.every_minutes)
            out += [t for t in candidates if after < t <= until]
        day += timedelta(days=1)
    return sorted(set(out))


def jitter(key: str, minutes: int) -> timedelta:
    if not minutes:
        return timedelta(0)
    n = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
    return timedelta(seconds=n % (minutes * 60 + 1))


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


# ---------- schedule records ----------
class ScheduleError(ValueError):
    pass


def get(con: sqlite3.Connection, automation_id: int) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM schedules WHERE automation_id = ?", (automation_id,)).fetchone()


def can_schedule(con: sqlite3.Connection, automation_id: int) -> str | None:
    """Why the latest version can't run on a schedule, or None."""
    v = automations.latest(con, automation_id)
    if v.tested_at is None:
        return f"version {v.version} hasn't passed a test run"
    secrets = [x.name for x in v.automation.variables if x.kind == "secret" and x.required]
    if secrets:
        return f"it needs secret values at run time ({', '.join(secrets)}), which are never stored"
    missing = [x.name for x in v.automation.variables if x.required and x.default is None and x.kind != "secret"]
    if missing:
        return f"variables without a default: {', '.join(missing)}"
    return None


def save(con: sqlite3.Connection, automation_id: int, schedule: Schedule, enabled: bool, user: str | None,
         now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    if enabled:
        why = can_schedule(con, automation_id)
        if why:
            raise ScheduleError(f"Can't turn the schedule on: {why}.")
    row = get(con, automation_id)
    with db.transaction(con):
        if row is None:
            con.execute("INSERT INTO schedules(automation_id, definition, enabled, planned_until, anchor, updated_at, "
                        "updated_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (automation_id, schedule.model_dump_json(), int(enabled), _iso(now), _iso(now), _iso(now),
                         user))
        else:
            changed = row["definition"] != schedule.model_dump_json()
            turned_on = enabled and not row["enabled"]
            con.execute("UPDATE schedules SET definition = ?, enabled = ?, updated_at = ?, updated_by = ?, "
                        "planned_until = CASE WHEN ? THEN ? ELSE planned_until END, "
                        "anchor = CASE WHEN ? THEN ? ELSE anchor END WHERE automation_id = ?",
                        (schedule.model_dump_json(), int(enabled), _iso(now), user, changed or turned_on, _iso(now),
                         changed, _iso(now), automation_id))
            if changed or not enabled:
                con.execute("UPDATE jobs SET status = 'cancelled', detail = 'schedule changed', updated_at = ? "
                            "WHERE automation_id = ? AND status = 'pending'", (_iso(now), automation_id))
        db.audit(con, "schedule_saved", user, f"automation {automation_id}: {'on' if enabled else 'off'}")


def resume(con: sqlite3.Connection, automation_id: int, user: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    with db.transaction(con):
        n = con.execute("UPDATE schedules SET paused_reason = NULL, planned_until = ?, updated_at = ?, updated_by = ? "
                        "WHERE automation_id = ? AND paused_reason IS NOT NULL",
                        (_iso(now), _iso(now), user, automation_id)).rowcount
        if n:
            db.audit(con, "schedule_resumed", user, f"automation {automation_id}")
    return bool(n)


def upcoming(con: sqlite3.Connection, settings: Settings, automation_id: int, count: int = 5,
             now: datetime | None = None) -> list[datetime]:
    row = get(con, automation_id)
    if row is None or not row["enabled"] or row["paused_reason"]:
        return []
    s = Schedule.model_validate_json(row["definition"])
    now = now or datetime.now(UTC)
    found = occurrences(s, s.zone(settings), _parse(row["anchor"]), now, now + timedelta(days=8))
    return found[:count]


def jobs(con: sqlite3.Connection, automation_id: int, limit: int = 20) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM jobs WHERE automation_id = ? ORDER BY id DESC LIMIT ?",
                       (automation_id, limit)).fetchall()


def cancel_job(con: sqlite3.Connection, job_id: int, user: str) -> sqlite3.Row | None:
    """Cancel a pending job, or return a leased one's row so its run can be cancelled."""
    with db.transaction(con):
        row = con.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        if row["status"] == "pending":
            con.execute("UPDATE jobs SET status = 'cancelled', detail = ?, updated_at = ? WHERE id = ?",
                        (f"cancelled by {user}", _iso(datetime.now(UTC)), job_id))
    return row


def recover(con: sqlite3.Connection) -> int:
    with db.transaction(con):
        return con.execute("UPDATE jobs SET status = 'interrupted', detail = 'the app stopped during this run', "
                           "lease_owner = NULL, updated_at = ? WHERE status = 'leased'",
                           (_iso(datetime.now(UTC)),)).rowcount


# ---------- the worker ----------
class Scheduler:
    """plan() adds due occurrences to the queue; work() starts the next due job. tick() does both; a thread calls
    it every few seconds. `start_run(run_id)` hands a run to the runner and returns a callable that reports
    whether it has finished; `cancel_run(run_id)` asks it to stop."""

    def __init__(self, settings: Settings, start_run: Callable[[int], Callable[[], bool]],
                 cancel_run: Callable[[int], bool], clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 busy: Callable[[], bool] = lambda: False,
                 maintenance: Callable[[sqlite3.Connection], object] | None = None):
        self.settings, self.start_run, self.cancel_run, self.clock = settings, start_run, cancel_run, clock
        self.busy = busy        # another (manual) run is going: wait
        self.maintenance, self._maintained = maintenance, datetime.min.replace(tzinfo=UTC)   # hourly
        self.owner = f"{socket.gethostname()}:{os.getpid()}"
        self._active: dict[int, Callable[[], bool]] = {}    # job id -> finished?
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # planning
    def plan(self, con: sqlite3.Connection) -> int:
        now = self.clock()
        added = 0
        for row in con.execute("SELECT * FROM schedules WHERE enabled = 1 AND paused_reason IS NULL").fetchall():
            s = Schedule.model_validate_json(row["definition"])
            since = max(_parse(row["planned_until"]), now - MAX_PLAN)
            found = occurrences(s, s.zone(self.settings), _parse(row["anchor"]), since, now)
            grace = timedelta(minutes=s.grace_minutes)
            late = [t for t in found if now - t > grace]
            with db.transaction(con):
                for t in found:
                    key = f"{row['automation_id']}:{_iso(t)}"
                    status, detail = "pending", ""
                    if t in late:
                        status, detail = "missed", "the app wasn't running at this time"
                        if s.catch_up and t == late[-1] and t == found[-1]:
                            status, detail = "pending", "catching up on a missed time"
                    added += con.execute(
                        "INSERT OR IGNORE INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, "
                        "detail, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (row["automation_id"], key, _iso(t), _iso(max(t + jitter(key, s.jitter_minutes), t)), status,
                         detail, _iso(now), _iso(now))).rowcount
                con.execute("UPDATE schedules SET planned_until = ? WHERE automation_id = ?",
                            (_iso(now), row["automation_id"]))
        return added

    # working
    def _finish(self, con: sqlite3.Connection, job_id: int, status: str, detail: str) -> None:
        with db.transaction(con):
            con.execute("UPDATE jobs SET status = ?, detail = ?, lease_owner = NULL, updated_at = ? WHERE id = ?",
                        (status, detail[:500], _iso(self.clock()), job_id))

    def _reap(self, con: sqlite3.Connection) -> None:
        """Finished runs end their jobs; a run past its lease is cancelled (watchdog)."""
        now = self.clock()
        for job_id, finished in list(self._active.items()):
            job = con.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None or job["status"] != "leased":
                self._active.pop(job_id)
                continue
            if finished():
                run = con.execute("SELECT status, message FROM runs WHERE id = ?", (job["run_id"],)).fetchone()
                status = run["status"] if run else "missing"
                self._finish(con, job_id, "done", f"run {status}")
                if status == "blocked":
                    with db.transaction(con):
                        con.execute("UPDATE schedules SET paused_reason = ? WHERE automation_id = ?",
                                    (f"run {job['run_id']} was blocked: review the site before resuming",
                                     job["automation_id"]))
                    log.warning("Schedule of automation %s paused: run %s was blocked", job["automation_id"],
                                job["run_id"])
                self._active.pop(job_id)
            elif _parse(job["lease_until"]) < now:
                log.warning("Job %s ran past its lease: cancelling run %s", job_id, job["run_id"])
                self.cancel_run(job["run_id"])
                self._finish(con, job_id, "interrupted", "stopped by the watchdog: the run took too long")
                self._active.pop(job_id)

    def work(self, con: sqlite3.Connection) -> int | None:
        """Start the next due job if nothing is running. Returns the job id started (or skipped)."""
        self._reap(con)
        if self._active or self.busy() or con.execute("SELECT 1 FROM jobs WHERE status = 'leased'").fetchone():
            return None
        now = self.clock()
        job = con.execute("SELECT j.*, s.enabled, s.paused_reason, s.definition FROM jobs j JOIN schedules s "
                          "ON s.automation_id = j.automation_id WHERE j.status = 'pending' AND j.due_at <= ? "
                          "ORDER BY j.due_at LIMIT 1", (_iso(now),)).fetchone()
        if job is None:
            return None
        s = Schedule.model_validate_json(job["definition"])
        if not job["enabled"] or job["paused_reason"]:
            self._finish(con, job["id"], "skipped", "the schedule is off or paused")
            return job["id"]
        if now - _parse(job["due_at"]) > timedelta(minutes=s.grace_minutes):
            self._finish(con, job["id"], "missed", "it couldn't start in time (another run was going)")
            return job["id"]
        why = can_schedule(con, job["automation_id"])
        if why:
            self._finish(con, job["id"], "skipped", why)
            return job["id"]
        v = automations.latest(con, job["automation_id"])
        lease = timedelta(seconds=v.automation.limits.run_timeout + 120)
        with db.transaction(con):
            claimed = con.execute("UPDATE jobs SET status = 'leased', lease_owner = ?, lease_until = ?, updated_at = ? "
                                  "WHERE id = ? AND status = 'pending'",
                                  (self.owner, _iso(now + lease), _iso(now), job["id"])).rowcount
        if not claimed:
            return None
        run_id = automations.create_run(con, job["automation_id"], "scheduled", {}, None, v.id)
        with db.transaction(con):
            con.execute("UPDATE jobs SET run_id = ? WHERE id = ?", (run_id, job["id"]))
        self._active[job["id"]] = self.start_run(run_id)
        return job["id"]

    def tick(self) -> None:
        con = db.connect(self.settings.db_path)
        try:
            self.plan(con)
            self.work(con)
            if self.maintenance and self.clock() - self._maintained > timedelta(hours=1):
                self._maintained = self.clock()
                self.maintenance(con)
        except Exception:
            log.exception("Scheduler tick failed")
        finally:
            con.close()

    def start(self, every: float = 5) -> None:
        con = db.connect(self.settings.db_path)
        try:
            if recover(con):
                log.warning("Scheduled runs interrupted by a restart were marked interrupted")
        finally:
            con.close()

        def loop():
            while not self._stop.wait(every):
                self.tick()
        self._thread = threading.Thread(target=loop, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)


def describe(s: Schedule) -> str:
    days = "every day" if len(s.days) == 7 else ", ".join(d.title() for d in s.days)
    if s.kind == "interval":
        what = f"every {s.every_minutes} min"
    elif s.kind == "daily":
        what = f"at {', '.join(sorted(s.times))}"
    else:
        what = f"every {s.every_minutes} min from {s.start} to {s.end}"
    return f"{what}, {days}" + (f", ±{s.jitter_minutes} min" if s.jitter_minutes else "") + \
        (f" ({s.timezone})" if s.timezone else "")


def as_json(s: Schedule) -> str:
    return json.dumps(s.model_dump(), indent=2)
