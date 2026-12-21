"""Edge paths of find, human, egress, mail, eventlog, otp, lock, state and steps."""
import fcntl
import imaplib
import logging
import random
import smtplib
import socket
import time
from email.message import EmailMessage

import pytest
from playwright.sync_api import Error as PlaywrightError

from web_autopilot.core import (AlreadyRunning, EgressDenied, EgressPolicy, EventLog, Human, Mailer, MailboxError,
                                RunLock, StateStore, StepLog, container_of, css, find, page_text, type_checked)
from web_autopilot.core import mail as mail_module
from web_autopilot.core.egress import EgressProxy, canonical_host
from web_autopilot.core.human import path
from web_autopilot.core.otp import EmailCodeReader, message_text

from .test_otp import NOW, FakeImap, mail


# ---------- find ----------
def test_find_waits_for_an_element_to_appear(site, session):
    site.pages["/late"] = "<button hidden id=a>A</button><script>setTimeout(() => a.hidden = false, 400)</script>"
    session.open(site.url + "/late")
    assert find(session.page, [css("#a")]) is None
    assert find(session.page, [css("#a")], timeout=5) is not None


def test_container_of_dialogs_and_loose_fields(site, session):
    site.pages["/dlg"] = "<div role=dialog><input id=d></div><input id=loose>"
    session.open(site.url + "/dlg")
    assert container_of(session.page.locator("#d")).get_attribute("role") == "dialog"
    assert container_of(session.page.locator("#loose")) is None


def test_type_checked_gives_up_on_a_field_that_changes_the_value(site, session):
    site.pages["/upper"] = "<input id=u oninput=\"this.value = this.value.toUpperCase()\">"
    session.open(site.url + "/upper")
    assert type_checked(session.human, session.page.locator("#u"), "abc") is False


def test_page_text_and_type_checked_survive_errors():
    class Frame:
        def locator(self, selector):
            raise PlaywrightError("detached")

    class Page:
        frames = [Frame()]
    assert page_text(Page()) == ""

    class Human:
        def type(self, *a, **kw):
            pass

    class Field:
        def input_value(self, timeout):
            raise PlaywrightError("gone")
    assert type_checked(Human(), Field(), "x") is False


# ---------- human ----------
class BrokenPage:
    viewport_size = None
    mouse = keyboard = None

    def evaluate(self, js):
        raise PlaywrightError("closed")

    def wait_for_timeout(self, ms):
        raise PlaywrightError("closed")


def test_human_copes_with_a_page_it_cannot_read():
    h = Human(BrokenPage(), rng=random.Random(1), sleep=lambda s: None)
    assert (h.w, h.h) == (1366, 768)
    h._refresh_size()
    assert h._scroll_y() is None and h._platform() == ""
    h._settle()

    class Field:
        def input_value(self, timeout):
            raise PlaywrightError("x")

        def evaluate(self, js):
            raise PlaywrightError("x")
    assert h._field_has_text(Field()) is True and h._room(Field()) is None


def test_path_to_the_same_point():
    assert path((10, 10), (10.5, 10), random.Random(1)) == [(10.5, 10)]


def test_element_without_a_box():
    class Hidden:
        def wait_for(self, state):
            pass

        def bounding_box(self):
            return None
    with pytest.raises(RuntimeError, match="no box"):
        Human(BrokenPage(), sleep=lambda s: None)._box(Hidden())


@pytest.mark.parametrize("where", ["below", "above"])
def test_clicks_scroll_offscreen_elements_into_view(site, session, where):
    site.pages["/tall"] = ("<button id=top onclick=\"this.dataset.n=1\">Top</button><div style='height:4000px'></div>"
                           "<button id=bottom onclick=\"this.dataset.n=1\">Bottom</button>")
    session.open(site.url + "/tall")
    if where == "above":
        session.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        session.page.wait_for_timeout(200)
    target = session.page.locator("#bottom" if where == "below" else "#top")
    session.human.click(target)
    assert target.get_attribute("data-n") == "1"


def test_read_and_drift(site, session):
    site.pages["/long"] = "<div style='height:5000px'>text</div>"
    session.open(site.url + "/long")
    for seed in range(6):
        session.human.rng = random.Random(seed)
        session.human.read(seconds=0.01)
        session.human.drift()
    assert session.page.evaluate("window.scrollY") >= 0


# ---------- egress ----------
def test_invalid_names_and_empty_answers():
    with pytest.raises(EgressDenied, match="invalid host name"):
        canonical_host("a" * 64 + ".example")
    with pytest.raises(EgressDenied, match="no addresses"):
        EgressPolicy().check("https", "example.com", 443, lambda h, p: [])


def raw(proxy, data, read=True):
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
        s.sendall(data)
        return s.recv(1024) if read else b""


def test_proxy_rejects_junk_and_reports_unreachable_upstreams():
    closed = socket.create_server(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    proxy = EgressProxy(EgressPolicy(test_hosts=("site.test",)), lambda h, p: ["127.0.0.1"]).start()
    try:
        assert raw(proxy, b"GET /relative HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 403")
        assert raw(proxy, b"garbage\r\n\r\n") == b""
        assert raw(proxy, b"X" * 70000) == b""
        assert raw(proxy, f"CONNECT site.test:{port} HTTP/1.1\r\n\r\n".encode()).startswith(b"HTTP/1.1 502")
    finally:
        proxy.stop()


def test_tunnel_forwards_early_data_and_closes_when_idle():
    upstream = socket.create_server(("127.0.0.1", 0))
    port = upstream.getsockname()[1]
    got = []
    proxy = EgressProxy(EgressPolicy(test_hosts=("site.test",)), lambda h, p: ["127.0.0.1"], idle_timeout=0.3).start()
    try:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
            s.sendall(f"CONNECT site.test:{port} HTTP/1.1\r\n\r\nHELLO".encode())
            conn, _ = upstream.accept()
            with conn:
                got.append(conn.recv(100))
                assert s.recv(100).startswith(b"HTTP/1.1 200")
                time.sleep(0.6)
                assert s.recv(100) == b""      # the proxy gave up on the idle tunnel
    finally:
        proxy.stop()
        upstream.close()
    assert got == [b"HELLO"]


# ---------- mail ----------
class FakeSMTP:
    made = []

    def __init__(self, host, port, timeout=None, context=None):
        self.args, self.closed = (host, port, context), False
        FakeSMTP.made.append(self)

    def starttls(self, context):
        if self.args[0] == "bad-tls":
            raise smtplib.SMTPException("no TLS")
        self.tls = context

    def close(self):
        self.closed = True


def test_connect_uses_verified_tls(monkeypatch):
    monkeypatch.setattr(mail_module.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(mail_module.smtplib, "SMTP", FakeSMTP)
    m = Mailer("bot@gmail.com", "pw")
    assert "pw" not in repr(m)
    assert m._connect(465).args[2].verify_mode.name == "CERT_REQUIRED"
    assert m._connect(587).tls.check_hostname
    with pytest.raises(smtplib.SMTPException):
        Mailer("bot", "pw", host="bad-tls")._connect(587)
    assert FakeSMTP.made[-1].closed


def test_refused_recipient(monkeypatch):
    m = Mailer("bot@gmail.com", "pw")

    class Server:
        def __enter__(self):
            return self

        def __exit__(self, *e):
            pass

        def login(self, *a):
            pass

        def send_message(self, msg):
            raise smtplib.SMTPRecipientsRefused({"x@y.org": (550, b"no")})
    m._connect = lambda port, timeout=30: Server()
    assert m.send("x@y.org", "s", "b") is False


# ---------- eventlog ----------
def test_eventlog_reports_its_own_failures(tmp_path):
    handler = EventLog(tmp_path)
    errors = []
    handler.handleError = errors.append
    (tmp_path / "events.db").unlink()
    (tmp_path / "events.db").mkdir()
    handler.handle(logging.makeLogRecord({"msg": "x", "levelno": 20, "name": "t"}))
    assert len(errors) == 1


# ---------- otp ----------
def test_mail_without_a_text_part():
    m = EmailMessage()
    m["Subject"] = "Code 482913"
    m.add_attachment(b"data", maintype="application", subtype="octet-stream", filename="a.bin")
    assert message_text(m).strip() == "Code 482913"


class Picky(FakeImap):
    def __init__(self, mails, abort_login=0, select="OK", fetch="OK", logout_fails=False):
        super().__init__(mails)
        self.abort_login, self.select_status, self.fetch_status, self.logout_fails = abort_login, select, fetch, logout_fails

    def login(self, user, password):
        if self.abort_login:
            self.abort_login -= 1
            raise imaplib.IMAP4.abort("dropped")

    def select(self, mailbox):
        return self.select_status, [b""]

    def uid(self, command, *args):
        if command == "FETCH" and self.fetch_status != "OK":
            return self.fetch_status, [None]
        return super().uid(command, *args)

    def logout(self):
        if self.logout_fails:
            raise OSError("gone")


def reader(imap):
    return EmailCodeReader("me@gmail.com", "pw", connect=imap, sleep=lambda s: None)


def test_imap_edge_cases():
    now = NOW
    assert "pw" not in repr(reader(Picky([])))
    assert reader(Picky([mail()], abort_login=1)).wait_for_code("noip.com", since=now, timeout=5) == "482913"
    with pytest.raises(MailboxError, match="can't open mailbox"):
        reader(Picky([mail()], select="NO")).wait_for_code("noip.com", since=now, timeout=0)
    assert reader(Picky([mail()], fetch="NO")).wait_for_code("noip.com", since=now, timeout=0) is None
    assert reader(Picky([mail()], logout_fails=True)).wait_for_code("noip.com", since=now, timeout=0) == "482913"


# ---------- lock, state ----------
def test_lock_held_by_a_process_that_wrote_no_details(tmp_path):
    path = tmp_path / "x.lock"
    with open(path, "w") as f:
        f.write("not json")
        f.flush()
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        with pytest.raises(AlreadyRunning) as e:
            RunLock(path).acquire()
    assert e.value.owner == {}


def test_failed_write_leaves_the_old_file(tmp_path):
    store = StateStore(tmp_path / "s.json")
    store.set("a", 1)
    with pytest.raises(TypeError):
        store.set("b", object())
    assert store.get("a") == 1 and store.get("b") is None
    assert [p.name for p in tmp_path.iterdir()] == ["s.json"]


# ---------- steps ----------
def test_network_log_filters_and_survives_odd_responses(session):
    handlers = []
    session.context.on = lambda event, fn: handlers.append(fn)
    steps = StepLog(session, "net")
    steps.watch_network("example.com")
    on_response = handlers[0]

    def response(url, method="GET", status=200, kind="script"):
        req = type("Req", (), {"method": method, "resource_type": kind})()
        return type("Resp", (), {"url": url, "status": status, "request": req})()
    on_response(response("https://other.org/x"))
    on_response(response("https://cdn.example.com/app.js"))
    on_response(response("https://www.example.com/api?token=1", "POST", 201, "fetch"))
    on_response(object())
    assert (steps.dir / "network.log").read_text().split(" ", 1)[1] == "201 POST www.example.com/api\n"
