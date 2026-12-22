"""Notifications: format rules, settings, conditions, templates, SMTP transport and the outbox (no browser)."""
import json
import smtplib
import socket
import threading

import pytest

from web_autopilot import automations, db
from web_autopilot.engine import schema as s
from web_autopilot.notify import conditions, outbox, templates
from web_autopilot.notify.transport import SmtpTransport
from web_autopilot.settings import Settings, SettingsError

ME, OTHER = "me@example.com", "other@example.com"


UUID = "0" * 32


def automation(notifications, steps=None):
    return s.parse({"name": "prices", "uuid": UUID, "start_url": "https://shop.example.com/", "allowed_domains": ["shop.example.com"],
                    "steps": steps or [{"type": "extract", "name": "fares", "mode": "list", "row": "li", "key": ["id"],
                                        "fields": [{"name": "id", "type": "integer"}, {"name": "price", "type": "money"}]}],
                    "notifications": notifications})


def note(**kw):
    return {"to": [ME], "subject": "{{ automation }}: {{ data.fares.summary }}", "body": "Run {{ run.id }}", **kw}


# ---------- format ----------
@pytest.mark.parametrize("n, error", [
    (note(conditions=[{"field": "price", "op": "lt", "value": 1}]), "conditions need a dataset"),
    (note(when="failed", dataset="fares"), "no data"),
    (note(subject="a\nb"), "one line"),
    (note(body="{% if %}"), "template error on line 1"),
    (note(to=[ME, ME.upper()]), "recipients repeat"),
    (note(to=["not-an-address"]), "to.0"),
    (note(to=["a@b.com\nBcc: x@y.com"]), "to.0"),
    (note(dataset="nope"), "no extract step named nope"),
    (note(conditions=[{"field": "price", "op": "exists", "value": 1}], dataset="fares"), "takes no value"),
    (note(conditions=[{"field": "price", "op": "lt"}], dataset="fares"), "needs a value"),
    (note(conditions=[{"field": "Price!", "op": "lt", "value": 1}], dataset="fares"), "field"),
])
def test_format_rules(n, error):
    with pytest.raises(ValueError, match=error):
        automation([n])


def test_notification_ids_must_differ():
    with pytest.raises(ValueError, match="ids must be unique"):
        automation([note(id="a"), note(id="a")])


# ---------- settings ----------
def test_email_settings(tmp_path):
    secret = tmp_path / "pw"
    secret.write_text("app password\n")
    st = Settings.from_env({"WA_SMTP_HOST": "smtp.example.com", "WA_SMTP_USER": "bot@example.com",
                            "WA_SMTP_PASSWORD_FILE": str(secret), "WA_SMTP_PORT": "587",
                            "WA_NOTIFY_RECIPIENTS": f"{ME}, {OTHER.upper()},{ME}", "WA_ADMIN_EMAIL": ME,
                            "WA_BASE_URL": "https://autopilot.example.lan/"})
    assert st.smtp_configured and st.smtp_password == "app password" and st.smtp_port == 587
    assert st.notify_recipients == (ME, OTHER) and st.base_url == "https://autopilot.example.lan"
    assert "app password" not in repr(st) and st.unknown == ()
    assert not Settings().smtp_configured


def test_email_setting_problems(tmp_path):
    with pytest.raises(SettingsError) as e:
        Settings.from_env({"WA_SMTP_HOST": "smtp.example.com", "WA_NOTIFY_RECIPIENTS": "x", "WA_ADMIN_EMAIL": "y",
                           "WA_BASE_URL": "ftp://x", "WA_SMTP_PORT": "99999",
                           "WA_SMTP_PASSWORD_FILE": str(tmp_path / "missing")})
    text = str(e.value)
    for part in ("WA_NOTIFY_RECIPIENTS", "WA_ADMIN_EMAIL", "WA_BASE_URL", "WA_SMTP_PORT", "can't be read",
                 "needs WA_SMTP_USER"):
        assert part in text


# ---------- conditions ----------
ROW = {"id": 7, "route": "SJO-LIR", "price": {"amount": "89.00", "currency": "USD"}, "seats": None, "ok": True}


@pytest.mark.parametrize("field, op, value, result", [
    ("price", "lt", 100, True), ("price.amount", "ge", "89", True), ("price", "gt", 89, False),
    ("price", "le", 89, True), ("price", "eq", "89.00", True), ("price", "ne", 89, False),
    ("route", "eq", "sjo-lir", True), ("route", "ne", "x", True), ("route", "lt", 5, False),
    ("route", "contains", "lir", True), ("price", "contains", "89", True), ("seats", "exists", None, False),
    ("seats", "missing", None, True), ("nothing", "missing", None, True), ("seats", "eq", "x", False),
    ("id", "gt", 6.5, True), ("ok", "eq", True, True), ("price.currency", "eq", "usd", True),
])
def test_conditions(field, op, value, result):
    assert conditions.holds(ROW, s.Condition(field=field, op=op, value=value)) is result


def test_matching_needs_every_condition():
    rows = [ROW, {**ROW, "id": 8, "price": {"amount": "150.00", "currency": "USD"}}]
    cs = [s.Condition(field="price", op="lt", value=100), s.Condition(field="route", op="contains", value="SJO")]
    assert conditions.matching(rows, cs) == [ROW]


# ---------- templates ----------
def test_templates_render_plain_text():
    out = templates.render("{{ rows | length }} {{ rows | map(attribute='id') | join(',') }} {{ name | upper }}",
                           {"rows": [{"id": 1}, {"id": 2}], "name": "<b>x</b>"})
    assert out == "2 1,2 <B>X</B>"
    html = templates.body_html("<b>x</b>\n\nsecond", "T <i>", "https://a.example/runs/1?x='y'")
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "T &lt;i&gt;" in html and "&#x27;y&#x27;" in html and "<b>" not in html
    assert "Open in" not in templates.body_html("x", "t", None)


@pytest.mark.parametrize("template, error", [
    ("{{ missing }}", "undefined"), ("{{ ''.__class__ }}", "unsafe"), ("{{ x | attr('y') }}", "No filter"),
    ("{{ range(5) | list }}", "undefined"), ("{{ 'a' * 30000 }}", "longer than"), ("{{ 1 / 0 }}", "Division"),
    ("{{ lipsum() }}", "undefined"), ("{{ x.mro() }}", "no attribute"),
])
def test_templates_are_sandboxed(template, error):
    with pytest.raises(templates.RenderError, match=error):
        templates.render(template, {"x": 1})


def test_subjects_are_one_line():
    assert templates.subject("a\r\nBcc: x@y.com\t{{ v }}", {"v": "\u0007b"}) == "a Bcc: x@y.com b"
    assert templates.subject("{{ '' }}", {}) == "(no subject)"
    assert len(templates.subject("{{ 'x' * 500 }}", {})) == 200


# ---------- transport ----------
class FakeServer:
    def __init__(self, log, login=None, send=None, quit=None):
        self.log, self._login, self._send, self._quit = log, login, send, quit

    def login(self, user, password):
        self.log.append(("login", user, password))
        if self._login:
            raise self._login

    def send_message(self, msg):
        self.log.append(("send", msg))
        if self._send:
            raise self._send

    def quit(self):
        self.log.append(("quit",))
        if self._quit:
            raise self._quit

    def close(self):
        self.log.append(("close",))


SMTP = Settings(smtp_host="smtp.example.com", smtp_user="bot@example.com", smtp_password="pw")


def transport(*servers, settings=SMTP):
    log, queue = [], list(servers)

    def connect(host, port, timeout):
        log.append(("connect", host, port))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeServer(log, **item)
    return SmtpTransport(settings, connect=connect), log


def test_sent_with_headers():
    t, log = transport({})
    assert t(ME, "Subject", "text", "<p>html</p>", "run:1:a:me") == ("sent", "smtp.example.com:465")
    msg = next(entry[1] for entry in log if entry[0] == "send")
    assert msg["To"] == ME and msg["From"] == "bot@example.com" and msg["Subject"] == "Subject"
    again = t.message(ME, "S", "t", "h", "run:1:a:me")
    assert again["Message-ID"] == msg["Message-ID"] and msg["Message-ID"].endswith("@example.com>")
    assert "pw" not in repr(t) and log[-1] == ("quit",)


@pytest.mark.parametrize("servers, status, detail", [
    ((OSError("refused"), {}), "sent", ":587"),
    (({"login": smtplib.SMTPAuthenticationError(535, b"bad")},), "failed", "rejected the sign-in (535)"),
    ((OSError("a"), OSError("b")), "failed", "port 465: OSError: a; port 587: OSError: b"),
    (({"login": smtplib.SMTPServerDisconnected("x")}, {}), "sent", ":587"),
    (({"send": smtplib.SMTPRecipientsRefused({ME: (550, b"no")})},), "failed", "refused"),
    (({"send": smtplib.SMTPServerDisconnected("gone")},), "uncertain", "may have arrived"),
    (({"send": TimeoutError("slow")},), "uncertain", "may have arrived"),
    (({"quit": smtplib.SMTPServerDisconnected("bye")},), "sent", ":465"),
])
def test_delivery_outcomes(servers, status, detail):
    t, log = transport(*servers)
    got = t(ME, "S", "t", "<p>h</p>", "k")
    assert got[0] == status and detail in got[1]
    if status == "uncertain":       # never tried again on another port
        assert sum(1 for e in log if e[0] == "send") == 1 and sum(1 for e in log if e[0] == "connect") == 1


def test_check_and_configuration():
    t, log = transport({})
    assert t.check() == (True, "smtp.example.com:465") and ("send",) not in [e[:1] for e in log]
    t, _ = transport(OSError("x"), OSError("y"))
    assert t.check()[0] is False
    with pytest.raises(ValueError, match="isn't set up"):
        SmtpTransport(Settings())
    one, log = transport({}, settings=Settings(smtp_host="h", smtp_user="u@example.com", smtp_password="p",
                                                smtp_port=2525))
    assert one.ports == (2525,)


@pytest.fixture
def plain_smtp():
    """A local server that greets but has no STARTTLS: the real connection code must refuse to go on."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def serve():
        try:
            conn, _ = server.accept()
        except OSError:
            return
        with conn:
            f = conn.makefile("rwb")
            f.write(b"220 local\r\n")
            f.flush()
            for line in f:
                cmd = line.strip().upper()
                f.write(b"250 local\r\n" if cmd.startswith((b"EHLO", b"HELO")) else
                        b"221 bye\r\n" if cmd == b"QUIT" else b"502 no\r\n")
                f.flush()
                if cmd == b"QUIT":
                    return
    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


def test_real_connection_needs_tls(plain_smtp):
    with pytest.raises(smtplib.SMTPNotSupportedError):
        SmtpTransport._tls("127.0.0.1", plain_smtp, 5)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed = sock.getsockname()[1]
    sock.close()
    with pytest.raises(OSError):
        SmtpTransport._tls("127.0.0.1", closed, 2)


# ---------- outbox ----------
@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "app.db")
    db.migrate(c)
    yield c
    c.close()


def finished_run(con, v, status="succeeded", kind="manual", rows=None, error=None):
    run_id = automations.create_run(con, v.automation_id, kind, {}, None, v.id)
    with db.transaction(con):
        con.execute("UPDATE runs SET status = ?, error_kind = ?, message = ?, finished_at = ? WHERE id = ?",
                    (status, error, f"{error}: details" if error else "", db.utcnow(), run_id))
    if rows is not None:
        automations.store_outputs(con, v.automation_id, run_id, v.automation, {"fares": rows})
    return run_id


ALLOW = Settings(notify_recipients=(ME,), admin_email=OTHER, base_url="https://ap.example.lan")
R1 = [{"id": 1, "price": {"amount": "89.00", "currency": "USD"}}]
R2 = [{"id": 1, "price": {"amount": "79.00", "currency": "USD"}}]


def statuses(con):
    return [(r["recipient"], r["status"]) for r in con.execute("SELECT * FROM outbox ORDER BY id")]


def test_changed_data_with_approval_and_refused_recipients(con):
    v = automations.save(con, automation([note(to=[ME, OTHER], dataset="fares")]), None)
    first = finished_run(con, v, rows=R1)
    assert outbox.queue_for_run(con, ALLOW, first) == [] and statuses(con) == []     # first run: nothing changed
    second = finished_run(con, v, rows=R2)
    assert outbox.queue_for_run(con, ALLOW, second) == []
    assert statuses(con) == [(ME, "awaiting_approval"), (OTHER, "refused")]
    m = con.execute("SELECT * FROM outbox WHERE recipient = ?", (ME,)).fetchone()
    assert m["subject"] == "prices: 1 changed" and m["body"] == f"Run {second}"
    assert m["link"] == f"https://ap.example.lan/runs/{second}"
    assert outbox.queue_for_run(con, ALLOW, second) == [] and len(statuses(con)) == 2    # same event: once
    assert outbox.waiting(con) == 1
    sent = []
    assert outbox.decide(con, m["id"], "send", "dwight")
    assert outbox.deliver(con, m["id"], lambda *a: sent.append(a) or ("sent", "ok")) == "sent"
    assert sent[0][0] == ME and "Run" in sent[0][3]
    assert outbox.deliver(con, m["id"], None) == "sent"            # not queued any more: not sent twice
    refused = con.execute("SELECT id FROM outbox WHERE recipient = ?", (OTHER,)).fetchone()["id"]
    assert not outbox.decide(con, refused, "send", "dwight") and not outbox.decide(con, 999, "send", "dwight")
    with pytest.raises(Exception, match="immutable"):
        with db.transaction(con):
            con.execute("UPDATE outbox SET body = 'x'")


def test_auto_send_conditions_interval_and_test_runs(con):
    v = automations.save(con, automation([note(when="succeeded", dataset="fares", auto_send=True,
                                               min_interval_minutes=60,
                                               conditions=[{"field": "price", "op": "lt", "value": 80}],
                                               body="{% for r in matches %}{{ r.price.amount }}{% endfor %}")]), None)
    assert outbox.queue_for_run(con, ALLOW, finished_run(con, v, rows=R1)) == []        # 89 isn't under 80
    ready = outbox.queue_for_run(con, ALLOW, finished_run(con, v, rows=R2))
    assert len(ready) == 1 and outbox.deliver_all(con, ready, lambda *a: ("sent", "ok")) == {ready[0]: "sent"}
    assert con.execute("SELECT body FROM outbox").fetchone()[0] == "79.00"
    assert outbox.queue_for_run(con, ALLOW, finished_run(con, v, rows=R2)) == []         # within the hour
    assert statuses(con)[-1] == (ME, "suppressed")
    v2 = automations.save(con, automation([note(when="always", auto_send=True)]), None)
    test = finished_run(con, v2, kind="test", rows=R1)
    assert outbox.queue_for_run(con, ALLOW, test) == [] and statuses(con)[-1] == (ME, "awaiting_approval")


def test_failures_alerts_and_template_errors(con):
    v = automations.save(con, automation([note(when="failed", subject="{{ run.error }}", body="{{ run.message }}",
                                               auto_send=True), note(id="bad", when="always", body="{{ nope }}")]),
                         None)
    blocked = finished_run(con, v, status="blocked", error="blocked")
    ready = outbox.queue_for_run(con, ALLOW, blocked)
    rows = con.execute("SELECT * FROM outbox ORDER BY id").fetchall()
    assert [r["status"] for r in rows] == ["queued", "failed", "queued"]
    assert [r["notification_id"] for r in rows][1:] == ["bad", None]
    assert rows[1]["detail"].startswith("template: UndefinedError") and len(ready) == 2
    alert = rows[2]
    assert alert["recipient"] == OTHER and "was blocked" in alert["subject"] and "review" in alert["body"]
    assert not outbox.decide(con, rows[1]["id"], "send", "x")       # nothing to send
    assert outbox.deliver(con, ready[0], None) == "failed"
    assert "SMTP isn't set up" in con.execute("SELECT detail FROM outbox WHERE id = ?", (ready[0],)).fetchone()[0]

    def broken(*a):
        raise RuntimeError("boom")
    assert outbox.deliver(con, alert["id"], broken) == "uncertain"
    assert outbox.decide(con, alert["id"], "mark_sent", "dwight") and not outbox.decide(con, alert["id"], "discard", "x")
    assert outbox.decide(con, ready[0], "send", "dwight")          # retry a failed one
    assert outbox.deliver(con, ready[0], lambda *a: ("failed", "again")) == "failed"
    assert outbox.decide(con, ready[0], "discard", "dwight")
    scheduled = finished_run(con, v, status="failed", kind="scheduled", error="timeout")
    outbox.queue_for_run(con, ALLOW, scheduled)
    assert con.execute("SELECT subject FROM outbox WHERE event_key = ?", (f"alert:{scheduled}",)).fetchone()[0] \
        == "Web Autopilot: prices failed"
    manual = finished_run(con, v, status="failed", error="timeout")
    outbox.queue_for_run(con, Settings(notify_recipients=(ME,)), manual)
    assert con.execute("SELECT COUNT(*) FROM outbox WHERE event_key LIKE 'alert:%'").fetchone()[0] == 2
    assert outbox.queue_for_run(con, ALLOW, 999) == []
    pending = finished_run(con, v, status="awaiting_approval")
    assert outbox.queue_for_run(con, ALLOW, pending) == []


def test_dropped_recipients_and_recovery(con):
    v = automations.save(con, automation([note(id="n", when="succeeded")]), None)
    outbox.queue_for_run(con, ALLOW, finished_run(con, v, rows=R1))
    m = con.execute("SELECT id FROM outbox").fetchone()["id"]
    automations.save(con, automation([note(id="n", when="succeeded", to=[OTHER])]), None)
    assert not outbox.decide(con, m, "send", "dwight")          # the newer version no longer emails ME
    with db.transaction(con):
        con.execute("UPDATE outbox SET status = 'sending'")
    assert outbox.recover(con) == 1 and statuses(con) == [(ME, "uncertain")]
    assert [r["status"] for r in outbox.summary(con, 1)] == ["uncertain"] and outbox.listing(con)[0]["name"] == "prices"


@pytest.mark.parametrize("when, status, rows, fires", [
    ("changed", "succeeded", None, False), ("always", "failed", None, True), ("always", "cancelled", None, False),
    ("succeeded", "failed", None, False), ("failed", "succeeded", None, False),
])
def test_when(con, when, status, rows, fires):
    n = s.Notification.model_validate(note(when=when))
    row = {"status": status}
    assert outbox.fires(n, row, [])[0] is fires


def test_context_has_no_values_or_secrets(con):
    v = automations.save(con, automation([note()]), None)
    run_id = automations.create_run(con, v.automation_id, "manual", {"term": "private"}, None, v.id)
    run = con.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert "private" not in json.dumps(outbox.context(run, v.automation, [], [], None))
