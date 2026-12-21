import smtplib

import pytest

from web_autopilot.core import Mailer, render_notice


class Server:
    def __init__(self, login_error=None, quit_error=None):
        self.sent, self.login_error, self.quit_error = [], login_error, quit_error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.quit_error and not exc[0]:
            raise self.quit_error

    def login(self, user, password):
        self.password = password
        if self.login_error:
            raise self.login_error

    def send_message(self, msg):
        self.sent.append(msg)


def mailer(**by_port):
    m = Mailer("bot@gmail.com", "abcd efgh")
    m.tried = []

    def connect(port, timeout=30):
        m.tried.append(port)
        s = by_port[f"p{port}"]
        if isinstance(s, Exception):
            raise s
        return s
    m._connect = connect
    return m


def test_sends_html_text_and_attachments(tmp_path):
    (tmp_path / "a.png").write_bytes(b"png")
    s = Server()
    assert mailer(p465=s).send("me@x.org", "Hi\nBcc: evil@x.org", "<p>Tom &amp; co</p>", [tmp_path / "a.png"],
                               cc=["ME@x.org", "b@x.org", "b@x.org"])
    msg = s.sent[0]
    assert s.password == "abcdefgh" and msg["Cc"] == "b@x.org"
    assert msg["Subject"] == "Hi Bcc: evil@x.org" and msg["Bcc"] is None
    assert msg.get_body(("plain",)).get_content().strip() == "Tom & co"
    assert [(a.get_filename(), a.get_content()) for a in msg.iter_attachments()] == [("a.png", b"png")]


def test_falls_back_to_the_other_port():
    s = Server()
    m = mailer(p465=ConnectionResetError(), p587=s)
    assert m.send("me@x.org", "s", "b") and len(s.sent) == 1 and m.tried == [465, 587]


def test_bad_password_is_not_tried_on_the_other_port():
    m = mailer(p465=Server(login_error=smtplib.SMTPAuthenticationError(535, b"no")))
    assert m.check_login()[0] is False and m.tried == [465]


def test_a_failed_goodbye_does_not_send_twice():
    s = Server(quit_error=smtplib.SMTPServerDisconnected("bye"))
    m = mailer(p465=s, p587=s)
    assert m.send("me@x.org", "s", "b") and len(s.sent) == 1


def test_all_ports_failing_returns_false():
    assert not mailer(p465=OSError("x"), p587=OSError("y")).send("me@x.org", "s", "b")


@pytest.mark.parametrize("url", [None, "https://x.org/?a=1&b='"])
def test_notice_is_escaped(url):
    out = render_notice("<T>", ["<script>"], url)
    assert "<script>" not in out and "&lt;T&gt;" in out and "b='" not in out
