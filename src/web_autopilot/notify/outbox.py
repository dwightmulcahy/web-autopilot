"""Turn finished runs into outbox messages, and deliver, approve or discard them.

A message is made once per event (run, notification, recipient). Recipients must be in WA_NOTIFY_RECIPIENTS.
Messages wait for approval unless the notification has auto_send on; test runs always wait. Operational alerts
(a blocked run, a failed scheduled run) go to WA_ADMIN_EMAIL without approval and carry no extracted data."""
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import automations, db
from ..engine import schema
from ..settings import Settings
from . import conditions, templates
from .transport import Transport

log = logging.getLogger(__name__)
TERMINAL = ("succeeded", "failed", "blocked")
OPEN = ("awaiting_approval", "queued", "sending", "sent", "uncertain", "failed")


def run_link(settings: Settings, run_id: int) -> str | None:
    return f"{settings.base_url}/runs/{run_id}" if settings.base_url else None


def context(run: sqlite3.Row, automation: schema.Automation, outputs: list[dict], matches: list[dict],
            link: str | None) -> dict:
    """What templates can use. No variable values, secrets or credentials."""
    data = {o["name"]: {"rows": o["rows"][:50], "count": o["count"], "summary": o["summary"],
                        "added": o["changes"].get("added", [])[:50], "removed": o["changes"].get("removed", [])[:50],
                        "changed": o["changes"].get("changed", [])[:50], "first": bool(o["changes"].get("first"))}
            for o in outputs}
    return {"automation": automation.name, "link": link or "", "matches": matches[:50], "data": data,
            "run": {"id": run["id"], "status": run["status"], "kind": run["kind"], "error": run["error_kind"] or "",
                    "message": run["message"] or "", "finished": run["finished_at"] or ""}}


def fires(n: schema.Notification, run: sqlite3.Row, outputs: list[dict]) -> tuple[bool, list[dict]]:
    status = run["status"]
    if n.when == "failed":
        return status in ("failed", "blocked"), []
    if n.when in ("succeeded", "changed") and status != "succeeded":
        return False, []
    if n.when == "always" and status not in TERMINAL:
        return False, []
    chosen = [o for o in outputs if n.dataset in (None, o["name"])]
    if n.when == "changed":
        def changed(o: dict) -> bool:
            c = o["changes"]
            return not c.get("first") and any(c["counts"][k] for k in ("added", "removed", "changed"))
        if not any(changed(o) for o in chosen):
            return False, []
    if not n.conditions:
        return True, []
    rows: list[dict] = next((o["rows"] for o in chosen), [])
    matches = conditions.matching(rows, n.conditions)
    return bool(matches), matches


def _insert(con: sqlite3.Connection, key: str, automation_id: int | None, run_id: int | None, nid: str | None,
            recipient: str, subject: str, body: str, link: str | None, status: str, detail: str) -> int | None:
    now = db.utcnow()
    cur = con.execute("INSERT OR IGNORE INTO outbox(event_key, automation_id, run_id, notification_id, recipient, "
                      "subject, body, link, status, detail, created_at, updated_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (key, automation_id, run_id, nid, recipient, subject, body, link, status, detail, now, now))
    return cur.lastrowid if cur.rowcount else None


def _recent(con: sqlite3.Connection, automation_id: int, nid: str, minutes: int) -> bool:
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds")
    marks = ",".join("?" * len(OPEN))
    return con.execute(f"SELECT 1 FROM outbox WHERE automation_id = ? AND notification_id = ? AND created_at >= ? "
                       f"AND status IN ({marks}) LIMIT 1", (automation_id, nid, since, *OPEN)).fetchone() is not None


def queue_for_run(con: sqlite3.Connection, settings: Settings, run_id: int) -> list[int]:
    """Make the messages for a finished run. Returns the ids ready to deliver now."""
    run = con.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None or run["status"] not in TERMINAL:
        return []
    automation = automations.version(con, run["version_id"]).automation
    outputs = automations.outputs_of(con, run_id)
    link = run_link(settings, run_id)
    ready: list[int] = []
    with db.transaction(con):
        for n in automation.notifications:
            fire, matches = fires(n, run, outputs)
            if not fire:
                continue
            base = f"run:{run_id}:{n.id}"
            if n.min_interval_minutes and _recent(con, run["automation_id"], n.id, n.min_interval_minutes):
                for to in n.to:
                    _insert(con, f"{base}:{to.lower()}", run["automation_id"], run_id, n.id, to.lower(), "", "",
                            link, "suppressed", f"another message went out in the last {n.min_interval_minutes} min")
                continue
            ctx = context(run, automation, outputs, matches, link)
            try:
                subject = templates.subject(n.subject, ctx)
                body = templates.render(n.body, ctx)
                status, detail = ("queued", "") if n.auto_send and run["kind"] != "test" else (
                    "awaiting_approval", "test run: send it from the outbox" if run["kind"] == "test" else "")
            except templates.RenderError as e:
                subject, body, status, detail = "", "", "failed", f"template: {e}"
            for to in n.to:
                to = to.lower()
                st, why = (status, detail) if to in settings.notify_recipients else (
                    "refused", "not in WA_NOTIFY_RECIPIENTS")
                new = _insert(con, f"{base}:{to}", run["automation_id"], run_id, n.id, to, subject, body, link, st, why)
                if new and st == "queued":
                    ready.append(new)
        alert = _alert(con, settings, run, automation.name, link)
        if alert:
            ready.append(alert)
    return ready


def _alert(con: sqlite3.Connection, settings: Settings, run: sqlite3.Row, name: str, link: str | None) -> int | None:
    if not settings.admin_email:
        return None
    if not (run["status"] == "blocked" or run["status"] == "failed" and run["kind"] == "scheduled"):
        return None
    what = "was blocked" if run["status"] == "blocked" else "failed"
    body = (f"The {run['kind']} run {run['id']} of {name} {what}.\n\nReason: {run['error_kind'] or 'unknown'}: "
            f"{(run['message'] or '')[:500]}\n\n"
            + ("Nothing runs again on this site until you review it." if run["status"] == "blocked" else ""))
    return _insert(con, f"alert:{run['id']}", run["automation_id"], run["id"], None, settings.admin_email,
                   f"Web Autopilot: {name} {what}", body.strip(), link, "queued", "operational alert")


def deliver(con: sqlite3.Connection, message_id: int, transport: Transport | None) -> str:
    """Send one queued message. Claims it first, so two workers can't both send it."""
    with db.transaction(con):
        claimed = con.execute("UPDATE outbox SET status = 'sending', attempts = attempts + 1, updated_at = ? "
                              "WHERE id = ? AND status = 'queued'", (db.utcnow(), message_id)).rowcount
    if not claimed:
        row = con.execute("SELECT status FROM outbox WHERE id = ?", (message_id,)).fetchone()
        return row["status"] if row else "missing"
    m = con.execute("SELECT * FROM outbox WHERE id = ?", (message_id,)).fetchone()
    if transport is None:
        status, detail = "failed", "SMTP isn't set up (WA_SMTP_HOST, WA_SMTP_USER, WA_SMTP_PASSWORD)"
    else:
        try:
            status, detail = transport(m["recipient"], m["subject"], m["body"],
                                       templates.body_html(m["body"], m["subject"], m["link"]), m["event_key"])
        except Exception as e:      # a broken transport must not leave the message claimed
            log.exception("Sending message %s crashed", message_id)
            status, detail = "uncertain", f"{e.__class__.__name__}: {e}"[:300]
    with db.transaction(con):
        con.execute("UPDATE outbox SET status = ?, detail = ?, updated_at = ? WHERE id = ?",
                    (status, detail[:500], db.utcnow(), message_id))
    log.log(logging.INFO if status == "sent" else logging.WARNING, "Message %s to %s: %s (%s)", message_id,
            m["recipient"], status, detail)
    return status


def deliver_all(con: sqlite3.Connection, ids: list[int], transport: Transport | None) -> dict[int, str]:
    return {i: deliver(con, i, transport) for i in ids}


ACTIONS = {"send": (("awaiting_approval", "failed"), "queued"), "discard": (("awaiting_approval", "failed",
           "uncertain"), "discarded"), "mark_sent": (("uncertain",), "sent")}


def decide(con: sqlite3.Connection, message_id: int, action: str, user: str) -> bool:
    """send (approve or retry), discard, or mark_sent (after checking an uncertain one arrived)."""
    allowed, to = ACTIONS[action]
    marks = ",".join("?" * len(allowed))
    with db.transaction(con):
        m = con.execute("SELECT * FROM outbox WHERE id = ?", (message_id,)).fetchone()
        if m is None or m["status"] not in allowed or (action == "send" and not m["body"]):
            return False
        if action == "send" and m["notification_id"] is not None and m["recipient"] not in _allowed(con, m):
            return False
        con.execute(f"UPDATE outbox SET status = ?, decided_by = ?, updated_at = ?, detail = ? "
                    f"WHERE id = ? AND status IN ({marks})",
                    (to, user, db.utcnow(), f"{action} by {user}", message_id, *allowed))
        db.audit(con, f"outbox_{action}", user, f"message {message_id} to {m['recipient']}")
    return True


def _allowed(con: sqlite3.Connection, m: sqlite3.Row) -> set[str]:
    """Recipients the notification still lists (a later version may have dropped one)."""
    if m["automation_id"] is None:
        return set()
    automation = automations.latest(con, m["automation_id"]).automation
    return {t.lower() for n in automation.notifications if n.id == m["notification_id"] for t in n.to}


def listing(con: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    return con.execute("SELECT o.*, a.name FROM outbox o LEFT JOIN automations a ON a.id = o.automation_id "
                       "ORDER BY o.id DESC LIMIT ?", (limit,)).fetchall()


def waiting(con: sqlite3.Connection) -> int:
    return con.execute("SELECT COUNT(*) FROM outbox WHERE status IN ('awaiting_approval', 'uncertain')").fetchone()[0]


def recover(con: sqlite3.Connection) -> int:
    """At start-up: a message left 'sending' may or may not have gone out, so it waits for review."""
    with db.transaction(con):
        return con.execute("UPDATE outbox SET status = 'uncertain', detail = 'the app stopped while sending: check "
                           "whether it arrived', updated_at = ? WHERE status = 'sending'", (db.utcnow(),)).rowcount


def summary(con: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    return con.execute("SELECT id, recipient, status, detail FROM outbox WHERE run_id = ? ORDER BY id",
                       (run_id,)).fetchall()
