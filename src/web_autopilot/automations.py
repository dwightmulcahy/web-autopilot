"""Store automations and their versions, run them, and keep the record of each run."""
import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from . import db
from .applog import redact
from .core.browser import BrowserConfig, BrowserSession
from .core.egress import EgressPolicy
from .engine import changes as change_detection
from .engine import schema
from .engine.replay import Replay, RunResult, StepResult, resolve_values
from .engine.variables import VariableError
from .settings import Settings

log = logging.getLogger(__name__)
FINAL = ("succeeded", "failed", "awaiting_approval", "blocked", "interrupted", "cancelled")


@dataclass(frozen=True)
class Version:
    id: int
    automation_id: int
    version: int
    digest: str
    automation: schema.Automation
    tested_at: str | None


def save(con: sqlite3.Connection, automation: schema.Automation, user: str | None) -> Version:
    """Store an automation; a changed definition becomes a new version, an unchanged one returns the latest."""
    now = db.utcnow()
    with db.transaction(con):
        row = con.execute("SELECT id FROM automations WHERE uuid = ?", (automation.uuid,)).fetchone()
        if row is None:
            automation_id = con.execute("INSERT INTO automations(uuid, name, created_at, updated_at) "
                                        "VALUES (?, ?, ?, ?)", (automation.uuid, automation.name, now, now)).lastrowid
            db.audit(con, "automation_created", user, automation.name)
        else:
            automation_id = row["id"]
        digest = automation.digest()
        existing = con.execute("SELECT id FROM automation_versions WHERE automation_id = ? AND digest = ?",
                               (automation_id, digest)).fetchone()
        if existing is None:
            number = con.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM automation_versions "
                                 "WHERE automation_id = ?", (automation_id,)).fetchone()[0]
            con.execute("INSERT INTO automation_versions(automation_id, version, digest, definition, created_at, "
                        "created_by) VALUES (?, ?, ?, ?, ?, ?)",
                        (automation_id, number, digest, automation.canonical_json(), now, user))
            con.execute("UPDATE automations SET name = ?, updated_at = ? WHERE id = ?",
                        (automation.name, now, automation_id))
            db.audit(con, "automation_version", user, f"{automation.name} v{number}")
    return latest(con, int(automation_id or 0))


def _version(row: sqlite3.Row) -> Version:
    return Version(row["id"], row["automation_id"], row["version"], row["digest"],
                   schema.parse(row["definition"]), row["tested_at"])


def latest(con: sqlite3.Connection, automation_id: int) -> Version:
    row = con.execute("SELECT * FROM automation_versions WHERE automation_id = ? ORDER BY version DESC LIMIT 1",
                      (automation_id,)).fetchone()
    if row is None:
        raise LookupError(f"automation {automation_id} doesn't exist")
    return _version(row)


def version(con: sqlite3.Connection, version_id: int) -> Version:
    row = con.execute("SELECT * FROM automation_versions WHERE id = ?", (version_id,)).fetchone()
    if row is None:
        raise LookupError(f"version {version_id} doesn't exist")
    return _version(row)


def find(con: sqlite3.Connection, ref: str) -> int:
    """An automation id from its id, uuid or exact name."""
    row = con.execute("SELECT id FROM automations WHERE CAST(id AS TEXT) = ? OR uuid = ? OR name = ? "
                      "ORDER BY archived, id LIMIT 1", (ref, ref, ref)).fetchone()
    if row is None:
        raise LookupError(f"no automation called {ref!r}")
    return int(row["id"])


def listing(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT a.*, (SELECT MAX(version) FROM automation_versions v WHERE v.automation_id = a.id) AS version, "
        "(SELECT status FROM runs r WHERE r.automation_id = a.id ORDER BY r.id DESC LIMIT 1) AS last_status, "
        "(SELECT created_at FROM runs r WHERE r.automation_id = a.id ORDER BY r.id DESC LIMIT 1) AS last_run "
        "FROM automations a WHERE archived = 0 ORDER BY name").fetchall()


# ---------- approvals ----------
def is_approved(con: sqlite3.Connection, version_id: int, step_id: str, key: str) -> bool:
    return con.execute("SELECT 1 FROM approvals WHERE version_id = ? AND step_id = ? AND target_key = ? "
                       "AND revoked_at IS NULL", (version_id, step_id, key)).fetchone() is not None


def approve_run(con: sqlite3.Connection, run_id: int, user: str) -> list[str]:
    """Grant the approvals a run stopped for, for that run's version. Returns the step ids approved."""
    run = con.execute("SELECT version_id FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise LookupError(f"run {run_id} doesn't exist")
    rows = con.execute("SELECT step_id, approval_key FROM run_steps WHERE run_id = ? AND status = "
                       "'awaiting_approval'", (run_id,)).fetchall()
    with db.transaction(con):
        for row in rows:
            con.execute("INSERT INTO approvals(version_id, step_id, target_key, granted_by, granted_at, from_run_id) "
                        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (version_id, step_id, target_key) DO UPDATE SET "
                        "revoked_at = NULL, granted_by = excluded.granted_by, granted_at = excluded.granted_at",
                        (run["version_id"], row["step_id"], row["approval_key"], user, db.utcnow(), run_id))
            db.audit(con, "approval_granted", user, f"run {run_id} step {row['step_id']}")
    return [r["step_id"] for r in rows]


def revoke_approvals(con: sqlite3.Connection, version_id: int, user: str) -> int:
    with db.transaction(con):
        n = con.execute("UPDATE approvals SET revoked_at = ? WHERE version_id = ? AND revoked_at IS NULL",
                        (db.utcnow(), version_id)).rowcount
        db.audit(con, "approvals_revoked", user, f"version {version_id}: {n}")
    return n


# ---------- runs ----------
def browser_config(settings: Settings, automation: schema.Automation) -> BrowserConfig:
    return BrowserConfig(
        data_dir=settings.data_dir, profile=f"auto-{automation.uuid[:16]}", headless=settings.browser_headless,
        window=automation.behavior.window, timezone=settings.timezone, sandbox=settings.browser_sandbox,
        executable_path=settings.browser_executable, min_page_interval=automation.limits.min_page_interval,
        egress=EgressPolicy())


def create_run(con: sqlite3.Connection, automation_id: int, kind: str, values: dict[str, str],
               user: str | None, version_id: int | None = None) -> int:
    v = version(con, version_id) if version_id else latest(con, automation_id)
    secret = {var.name for var in v.automation.variables if var.kind == "secret"}
    with db.transaction(con):
        run_id = con.execute("INSERT INTO runs(automation_id, version_id, kind, status, created_at, values_json, "
                             "requested_by) VALUES (?, ?, ?, 'queued', ?, ?, ?)",
                             (automation_id, v.id, kind, db.utcnow(),
                              json.dumps({k: val for k, val in values.items() if k not in secret}), user)).lastrowid
    return int(run_id or 0)


def execute(settings: Settings, run_id: int, secrets: dict[str, str] | None = None,
            cancelled: Callable[[], bool] = lambda: False,
            session_factory: Callable[[BrowserConfig], BrowserSession] = BrowserSession,
            transport: Callable | None | bool = True) -> RunResult:
    """Run a queued run to the end and record it. `secrets` holds secret variable values for this run only."""
    con = db.connect(settings.db_path)
    try:
        run = con.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        v = version(con, run["version_id"])
        given = {**json.loads(run["values_json"]), **(secrets or {})}
        for value in (secrets or {}).values():
            redact.add(value)
        with db.transaction(con):
            con.execute("UPDATE runs SET status = 'running', started_at = ? WHERE id = ?", (db.utcnow(), run_id))
        try:
            values = resolve_values(v.automation, given, date.today())
        except VariableError as e:
            return _finish(con, run_id, RunResult("failed", error_kind="variables", message=str(e)))

        def record(step: StepResult) -> None:
            shot = _relative(settings.data_dir, step.screenshot)
            with db.transaction(con):
                con.execute("INSERT OR REPLACE INTO run_steps VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (run_id, step.index, step.step_id, step.type, step.status, _iso(step.started),
                             _iso(step.finished), step.detail[:1000], step.error_kind, step.candidate,
                             step.approval_key, shot))

        try:
            with session_factory(browser_config(settings, v.automation)) as session:
                result = Replay(session, v.automation, values,
                                lambda step_id, key: is_approved(con, v.id, step_id, key),
                                cancelled=cancelled, on_step=record).run()
        except Exception as e:
            log.exception("Run %s crashed", run_id)
            result = RunResult("failed", error_kind="internal", message=f"{e.__class__.__name__}: {e}"[:500])
        if result.status == "succeeded":
            store_outputs(con, run["automation_id"], run_id, v.automation, result.outputs)
        if result.status == "succeeded" and run["kind"] == "test":
            with db.transaction(con):
                con.execute("UPDATE automation_versions SET tested_at = ? WHERE id = ?", (db.utcnow(), v.id))
        _finish(con, run_id, result)
        notify_after(settings, con, run_id, transport)
        return result
    finally:
        con.close()


def notify_after(settings: Settings, con: sqlite3.Connection, run_id: int, transport: Callable | None | bool) -> None:
    """Queue the run's notifications and send those that need no approval. A problem here never fails the run.
    transport=True means SMTP from the settings (or none if it isn't set up)."""
    from .notify import outbox
    from .notify.transport import SmtpTransport
    try:
        ready = outbox.queue_for_run(con, settings, run_id)
        if ready:
            if transport is True:
                transport = SmtpTransport(settings) if settings.smtp_configured else None
            outbox.deliver_all(con, ready, transport or None)
    except Exception:
        log.exception("Notifications for run %s failed", run_id)


def store_outputs(con: sqlite3.Connection, automation_id: int, run_id: int, automation: schema.Automation,
                  outputs: dict[str, list[dict]]) -> None:
    keys = {step.name: step.key for step in automation.steps if isinstance(step, schema.Extract)}
    with db.transaction(con):
        for name, rows in outputs.items():
            previous = con.execute("SELECT rows FROM run_outputs WHERE automation_id = ? AND name = ? AND run_id < ? "
                                   "ORDER BY run_id DESC LIMIT 1", (automation_id, name, run_id)).fetchone()
            diff = change_detection.compare(json.loads(previous["rows"]) if previous else None, rows, keys.get(name, []))
            con.execute("INSERT INTO run_outputs VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (run_id, automation_id, name, change_detection.canonical(rows), len(rows),
                         change_detection.canonical(diff), db.utcnow()))


def outputs_of(con: sqlite3.Connection, run_id: int) -> list[dict]:
    return [{"name": r["name"], "rows": json.loads(r["rows"]), "count": r["row_count"],
             "changes": json.loads(r["changes"]), "summary": change_detection.summary(json.loads(r["changes"]))}
            for r in con.execute("SELECT * FROM run_outputs WHERE run_id = ? ORDER BY name", (run_id,))]


def datasets(con: sqlite3.Connection, automation_id: int) -> list[dict]:
    """The latest output of each dataset of an automation."""
    rows = con.execute("SELECT o.* FROM run_outputs o JOIN (SELECT name, MAX(run_id) AS run_id FROM run_outputs "
                       "WHERE automation_id = ? GROUP BY name) l ON l.name = o.name AND l.run_id = o.run_id "
                       "ORDER BY o.name", (automation_id,)).fetchall()
    return [{"name": r["name"], "run_id": r["run_id"], "count": r["row_count"], "at": r["created_at"],
             "summary": change_detection.summary(json.loads(r["changes"]))} for r in rows]


def history(con: sqlite3.Connection, automation_id: int, name: str, limit: int = 500) -> list[dict]:
    rows = con.execute("SELECT o.run_id, o.rows, o.created_at FROM run_outputs o WHERE automation_id = ? AND name = ? "
                       "ORDER BY run_id DESC LIMIT ?", (automation_id, name, limit)).fetchall()
    return [{"run_id": r["run_id"], "at": r["created_at"], "rows": json.loads(r["rows"])} for r in rows]


def _finish(con: sqlite3.Connection, run_id: int, result: RunResult) -> RunResult:
    with db.transaction(con):
        con.execute("UPDATE runs SET status = ?, finished_at = ?, error_kind = ?, message = ?, pages = ? WHERE id = ?",
                    (result.status, db.utcnow(), result.error_kind, redact(result.message)[:1000], result.pages,
                     run_id))
    log.log(logging.INFO if result.status == "succeeded" else logging.WARNING, "Run %s %s %s", run_id,
            result.status, result.message)
    return result


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")


def _relative(base: Path, path: str | None) -> str | None:
    if not path:
        return None
    try:
        return str(Path(path).resolve().relative_to(base.resolve()))
    except ValueError:
        return None
