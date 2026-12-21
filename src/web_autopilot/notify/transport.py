"""SMTP delivery with checked TLS. Another port is tried only before anything is handed over; an error while
the message is being handed over is 'uncertain' (it may have been sent) and waits for review, never resent."""
import hashlib
import logging
import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formatdate

from ..core.otp import html_to_text
from ..settings import Settings

log = logging.getLogger(__name__)

# (recipient, subject, text, html, event key) -> (status, detail); status is sent, failed or uncertain
Transport = Callable[[str, str, str, str, str], tuple[str, str]]


class SmtpTransport:
    def __init__(self, settings: Settings, timeout: float = 30,
                 connect: Callable[[str, int, float], smtplib.SMTP] | None = None):
        if not settings.smtp_configured:
            raise ValueError("SMTP isn't set up (WA_SMTP_HOST, WA_SMTP_USER, WA_SMTP_PASSWORD)")
        self.host, self.user = str(settings.smtp_host), str(settings.smtp_user)
        self._password = str(settings.smtp_password)
        self.ports = (settings.smtp_port,) if settings.smtp_port else (465, 587)
        self.timeout = timeout
        self._connect = connect or self._tls

    def __repr__(self) -> str:
        return f"SmtpTransport({self.user!r}, host={self.host!r})"

    @staticmethod
    def _tls(host: str, port: int, timeout: float) -> smtplib.SMTP:
        context = ssl.create_default_context()
        if port == 465:
            return smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
        server = smtplib.SMTP(host, port, timeout=timeout)
        try:
            server.starttls(context=context)
        except BaseException:
            server.close()
            raise
        return server

    def message(self, to: str, subject: str, text: str, html: str, key: str) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, self.user, to
        msg["Date"] = formatdate(localtime=False)
        domain = self.user.rsplit("@", 1)[-1]
        msg["Message-ID"] = f"<{hashlib.sha256(key.encode()).hexdigest()[:32]}@{domain}>"   # same event, same id
        msg.set_content(text or html_to_text(html))
        msg.add_alternative(html, subtype="html")
        return msg

    def check(self) -> tuple[bool, str]:
        """Sign in without sending anything."""
        try:
            server, port = self._open()
        except (smtplib.SMTPException, OSError) as e:
            return False, str(e)
        self._close(server)
        return True, f"{self.host}:{port}"

    def _open(self) -> tuple[smtplib.SMTP, int]:
        errors = []
        for port in self.ports:
            try:
                server = self._connect(self.host, port, self.timeout)
            except (smtplib.SMTPException, OSError) as e:
                errors.append(f"port {port}: {e.__class__.__name__}: {e}")
                continue
            try:
                server.login(self.user, self._password)
                return server, port
            except smtplib.SMTPAuthenticationError as e:
                self._close(server)
                raise smtplib.SMTPException(f"{self.host} rejected the sign-in ({e.smtp_code})") from None
            except (smtplib.SMTPException, OSError) as e:
                self._close(server)
                errors.append(f"port {port}: {e.__class__.__name__}: {e}")
        raise smtplib.SMTPException("; ".join(errors) or "no port to try")

    @staticmethod
    def _close(server: smtplib.SMTP) -> None:
        try:
            server.quit()
        except (smtplib.SMTPException, OSError):
            server.close()

    def __call__(self, to: str, subject: str, text: str, html: str, key: str) -> tuple[str, str]:
        msg = self.message(to, subject, text, html, key)
        try:
            server, port = self._open()
        except (smtplib.SMTPException, OSError) as e:
            return "failed", str(e)[:300]
        try:
            server.send_message(msg)
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError,
                smtplib.SMTPHeloError, smtplib.SMTPNotSupportedError) as e:
            self._close(server)
            return "failed", f"refused: {e.__class__.__name__}: {e}"[:300]
        except (smtplib.SMTPException, OSError) as e:
            server.close()
            return "uncertain", f"connection lost while sending ({e.__class__.__name__}): it may have arrived"
        self._close(server)
        return "sent", f"{self.host}:{port}"
