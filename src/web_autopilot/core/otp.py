"""Read one-time codes from a mailbox over IMAP (Gmail by default, with an app password)."""
import email
import email.policy
import html
import imaplib
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

from .errors import MailboxError

log = logging.getLogger(__name__)

_KEYWORD = re.compile(r"\b(?:code|passcode|otp|pin)\b", re.I)


def html_to_text(markup):
    markup = re.sub(r"(?is)<(style|script|head)\b.*?</\1>|<!--.*?-->", " ", markup)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def extract_code(text, digits=6, pattern=None):
    """The code in `text`, or None. `pattern` (group 1 = the code) overrides the default, which takes
    a standalone run of `digits` digits, preferring one that follows the word "code"."""
    if pattern:
        m = re.search(pattern, text)
        return m.group(1) if m else None
    number = re.compile(rf"(?<![\w#.,-])\d{{{digits}}}(?![\w-]|[.,]\d)")
    for word in _KEYWORD.finditer(text):
        m = number.search(text, word.end(), min(len(text), word.end() + 200))
        if m:
            return m.group(0)
    m = number.search(text)
    return m.group(0) if m else None


def sender_matches(from_header, sender):
    """`sender` is a full address or a domain (subdomains count). Compares the real address, not the
    display name, so "noip.com <x@evil.example>" doesn't match noip.com."""
    address = parseaddr(str(from_header))[1].lower()
    sender = sender.lower()
    if "@" in sender:
        return address == sender
    domain = address.rpartition("@")[2]
    return domain == sender or domain.endswith("." + sender)


def message_text(msg):
    """Subject plus the plain-text body, or the HTML body as text when there is no plain part."""
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        text = body.get_content()
        if body.get_content_type() == "text/html":
            text = html_to_text(text)
    return f"{msg.get('Subject', '')}\n{text}"


class EmailCodeReader:
    """Waits for the mail with the code. Only mail that arrived after `since` counts, so an old code is
    never returned, and each mail is used once. Other mail is left unread."""

    CLOCK_SKEW = timedelta(seconds=30)

    def __init__(self, address, app_password, host="imap.gmail.com", mailbox="INBOX",
                 connect=imaplib.IMAP4_SSL, sleep=time.sleep):
        self.address, self._password = address, app_password
        self.host, self.mailbox = host, mailbox
        self._connect, self._sleep = connect, sleep
        self._used = set()

    def __repr__(self):
        return f"EmailCodeReader({self.address!r}, host={self.host!r})"

    def wait_for_code(self, sender, since=None, subject_contains=None, digits=6, pattern=None,
                      timeout=120, poll_interval=5):
        """The code, or None after `timeout` seconds. Take `since` (aware datetime) just before the step
        that triggers the mail; default: now."""
        if re.search(r'["\\\r\n]', sender):
            raise ValueError("sender must be a plain address or domain")
        since = since or datetime.now(timezone.utc)
        deadline = time.monotonic() + timeout
        while True:
            try:
                code = self._check(sender, since, subject_contains, digits, pattern)
            except (imaplib.IMAP4.abort, OSError) as e:    # dropped connection: try again next time
                log.warning("Mailbox check failed (%s); retrying", e.__class__.__name__)
                code = None
            if code:
                log.info("Verification code received")
                return code
            if time.monotonic() >= deadline:
                log.error("No verification code from %s within %ss", sender, timeout)
                return None
            self._sleep(poll_interval)

    def _check(self, sender, since, subject_contains, digits, pattern):
        conn = self._connect(self.host, timeout=30)
        try:
            try:
                conn.login(self.address, self._password)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error as e:
                raise MailboxError(f"{self.host} refused the sign-in for {self.address}: {e}") from None
            # read-write so the used mail can be marked read; PEEK below leaves the others unread
            if conn.select(self.mailbox)[0] != "OK":
                raise MailboxError(f"can't open mailbox {self.mailbox}")
            # IMAP's SINCE has day precision in the server's time zone: search wide, filter below
            day = imaplib.Time2Internaldate((since - timedelta(days=1)).timestamp())[1:12].strip()
            status, data = conn.uid("SEARCH", "SINCE", day, "FROM", f'"{sender}"')
            uids = data[0].split() if status == "OK" and data and data[0] else []
            for uid in reversed(uids):      # newest first
                if uid in self._used:
                    continue
                status, parts = conn.uid("FETCH", uid, "(INTERNALDATE BODY.PEEK[])")
                part = next((p for p in parts or [] if isinstance(p, tuple)), None)
                if status != "OK" or part is None:
                    continue
                arrived = imaplib.Internaldate2tuple(
                    part[0] + b" ".join(p for p in parts if isinstance(p, bytes)))
                if arrived is None or time.mktime(arrived) < (since - self.CLOCK_SKEW).timestamp():
                    continue
                msg = email.message_from_bytes(part[1], policy=email.policy.default)
                if not sender_matches(msg.get("From", ""), sender):
                    continue
                if subject_contains and subject_contains.lower() not in str(msg.get("Subject", "")).lower():
                    continue
                code = extract_code(message_text(msg), digits, pattern)
                if code:
                    self._used.add(uid)
                    conn.uid("STORE", uid, "+FLAGS", r"(\Seen)")
                    return code
            return None
        finally:
            try:
                conn.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
