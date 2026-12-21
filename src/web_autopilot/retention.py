"""Deletes old screenshots, runs, jobs and messages. The latest run of each automation, and the run holding the
latest data of each dataset (needed to detect the next change), are always kept."""
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db
from .settings import Settings

log = logging.getLogger(__name__)
ARTIFACT_DIRS = ("shots", "steps")
DONE_JOBS = ("done", "skipped", "missed", "cancelled", "interrupted")
DONE_MESSAGES = ("sent", "discarded", "suppressed", "refused", "failed")


def _cutoff(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _remove(base: Path, relative: str | None) -> bool:
    """Delete an artifact file, only if it really is inside one of the artifact folders."""
    if not relative:
        return False
    path = (base / relative).resolve()
    if not any(path.is_relative_to((base / d).resolve()) for d in ARTIFACT_DIRS):
        return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def cleanup(settings: Settings, con: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    base = settings.data_dir
    counts = {"screenshots": 0, "runs": 0, "jobs": 0, "messages": 0}
    shots_before = _cutoff(now, settings.screenshot_retention_days)
    for row in con.execute("SELECT s.run_id, s.idx, s.screenshot FROM run_steps s JOIN runs r ON r.id = s.run_id "
                           "WHERE s.screenshot IS NOT NULL AND COALESCE(r.finished_at, r.created_at) < ?",
                           (shots_before,)).fetchall():
        counts["screenshots"] += _remove(base, row["screenshot"])
        with db.transaction(con):
            con.execute("UPDATE run_steps SET screenshot = NULL WHERE run_id = ? AND idx = ?", (row["run_id"], row["idx"]))
    before = _cutoff(now, settings.run_retention_days)
    keep = "(SELECT MAX(id) FROM runs GROUP BY automation_id UNION SELECT MAX(run_id) FROM run_outputs " \
           "GROUP BY automation_id, name)"
    old = con.execute(f"SELECT id FROM runs WHERE COALESCE(finished_at, created_at) < ? AND status NOT IN "
                      f"('queued', 'running') AND id NOT IN {keep}", (before,)).fetchall()
    for row in old:
        for shot in con.execute("SELECT screenshot FROM run_steps WHERE run_id = ? AND screenshot IS NOT NULL",
                                (row["id"],)).fetchall():
            counts["screenshots"] += _remove(base, shot["screenshot"])
        with db.transaction(con):
            counts["runs"] += con.execute("DELETE FROM runs WHERE id = ?", (row["id"],)).rowcount
    with db.transaction(con):
        counts["jobs"] = con.execute(f"DELETE FROM jobs WHERE updated_at < ? AND status IN "
                                     f"({','.join('?' * len(DONE_JOBS))})", (before, *DONE_JOBS)).rowcount
        counts["messages"] = con.execute(f"DELETE FROM outbox WHERE updated_at < ? AND status IN "
                                         f"({','.join('?' * len(DONE_MESSAGES))})", (before, *DONE_MESSAGES)).rowcount
        if any(counts.values()):
            db.audit(con, "retention", None, ", ".join(f"{v} {k}" for k, v in counts.items()))
    if any(counts.values()):
        log.info("Retention removed %s", ", ".join(f"{v} {k}" for k, v in counts.items()))
    return counts
