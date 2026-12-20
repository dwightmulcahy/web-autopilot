import imaplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import pytest

from web_autopilot.core import EmailCodeReader, MailboxError, extract_code
from web_autopilot.core.otp import sender_matches

NOW = datetime.now(timezone.utc)


def mail(text="Your code is 482913", sender="No-IP <no-reply@mail.noip.com>", at=NOW, subject="Verify", html=None):
    m = EmailMessage()
    m["From"], m["Subject"] = sender, subject
    if html:
        m.set_content(html, subtype="html")
    else:
        m.set_content(text)
    return at, m.as_bytes()


class FakeImap:
    """Enough of imaplib.IMAP4_SSL for the reader."""
    def __init__(self, mails, password="pw", drop=0):
        self.mails, self.password, self.drop, self.seen, self.logouts = mails, password, drop, [], 0

    def __call__(self, host, timeout):
        if self.drop:
            self.drop -= 1
            raise ConnectionResetError
        return self

    def login(self, user, password):
        if password != self.password:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, mailbox):
        return "OK", [b"1"]

    def uid(self, command, *args):
        if command == "SEARCH":
            return "OK", [b" ".join(str(i).encode() for i in range(len(self.mails)))]
        if command == "FETCH":
            at, raw = self.mails[int(args[0])]
            assert "PEEK" in args[1]
            date = imaplib.Time2Internaldate(at.timestamp())
            return "OK", [(f"1 (UID 1 INTERNALDATE {date} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        self.seen.append(int(args[0]))
        return "OK", []

    def logout(self):
        self.logouts += 1


def read(imap, password="pw", timeout=0, **kw):
    reader = EmailCodeReader("me@gmail.com", password, connect=imap, sleep=lambda s: None)
    return reader.wait_for_code("noip.com", since=NOW, timeout=timeout, **kw)


def test_reads_the_newest_code_and_marks_only_that_mail_read():
    imap = FakeImap([mail("code 111111"), mail("code 222222"), mail("hello")])
    assert read(imap) == "222222"
    assert imap.seen == [1] and imap.logouts == 1


def test_old_codes_and_other_senders_are_ignored():
    imap = FakeImap([mail(at=NOW - timedelta(minutes=5)), mail(sender="noip.com <x@evil.example>"),
                     mail(subject="Newsletter")])
    assert read(imap, subject_contains="verify") is None and imap.seen == []


def test_a_mail_is_used_once():
    reader = EmailCodeReader("me@gmail.com", "pw", connect=FakeImap([mail()]), sleep=lambda s: None)
    assert reader.wait_for_code("noip.com", since=NOW, timeout=0) == "482913"
    assert reader.wait_for_code("noip.com", since=NOW, timeout=0) is None


def test_dropped_connection_is_retried_but_a_bad_password_is_not():
    assert read(FakeImap([mail()], drop=2), timeout=5) == "482913"
    with pytest.raises(MailboxError):
        read(FakeImap([mail()]), password="wrong", timeout=60)


def test_waits_until_the_mail_arrives():
    imap = FakeImap([])
    reader = EmailCodeReader("me@gmail.com", "pw", connect=imap, sleep=lambda s: imap.mails.append(mail()))
    assert reader.wait_for_code("noip.com", since=NOW, timeout=5) == "482913"


def test_since_holds_in_other_time_zones(monkeypatch):
    monkeypatch.setenv("TZ", "America/Costa_Rica")
    time.tzset()
    try:
        assert read(FakeImap([mail()])) == "482913"
        assert read(FakeImap([mail(at=NOW - timedelta(hours=1))])) is None
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("text, kw, code", [
    ("Order 123456. Your verification code: 482913.", {}, "482913"),
    ("482913 is all we say", {}, "482913"),
    ("482913 is your code. Case 2026-118822", {}, "482913"),
    ("Expires in 2026, call 1234567", {}, None),
    ("Your code is 4829", {"digits": 4}, "4829"),
    ("Use G-77AB now", {"pattern": r"G-(\w+)"}, "77AB"),
])
def test_extract_code(text, kw, code):
    assert extract_code(text, **kw) == code


def test_html_mail_colours_are_not_codes():
    body = "<style>a{color:#123456}</style><p style='color:#654321'>Your code</p><b>482913</b>"
    assert read(FakeImap([mail(html=body)])) == "482913"


def test_sender_matches():
    assert sender_matches("A <a@noip.com>", "noip.com") and sender_matches("a@x.noip.com", "noip.com")
    assert not sender_matches("a@evilnoip.com", "noip.com")
    assert sender_matches("A <A@noip.com>", "a@noip.com") and not sender_matches("b@noip.com", "a@noip.com")


def test_sender_cannot_inject_imap_commands():
    with pytest.raises(ValueError):
        EmailCodeReader("a", "b").wait_for_code('x" OR ALL "')
