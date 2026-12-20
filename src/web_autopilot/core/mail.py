"""Send email over SMTP (Gmail by default, with an app password)."""
import html
import logging
import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from .otp import html_to_text

log = logging.getLogger(__name__)


class Mailer:
    """Tries port 465 (TLS), then 587 (STARTTLS): some networks block one of them. Certificates are
    always checked."""

    def __init__(self, user, app_password, host="smtp.gmail.com", ports=(465, 587)):
        self.user, self.host, self.ports = user, host, tuple(ports)
        self._password = app_password.replace(" ", "")      # shown by Google as "abcd efgh ..."

    def __repr__(self):
        return f"Mailer({self.user!r}, host={self.host!r})"

    def _connect(self, port, timeout=30):
        context = ssl.create_default_context()      # smtplib's own default verifies nothing
        if port == 465:
            return smtplib.SMTP_SSL(self.host, port, timeout=timeout, context=context)
        s = smtplib.SMTP(self.host, port, timeout=timeout)
        try:
            s.starttls(context=context)
        except BaseException:
            s.close()
            raise
        return s

    def _with_server(self, action):
        """(ok, message). Moves to the next port only if nothing was handed over on this one."""
        errors = []
        for port in self.ports:
            done = False
            try:
                with self._connect(port) as s:
                    s.login(self.user, self._password)
                    action(s)
                    done = True
                return True, f"{self.host}:{port}"
            except smtplib.SMTPAuthenticationError as e:
                return False, f"{self.host} rejected the sign-in ({e.smtp_code}): check the address and app password"
            except smtplib.SMTPRecipientsRefused as e:
                return False, f"recipient refused: {', '.join(e.recipients)}"
            except (smtplib.SMTPException, OSError) as e:
                if done:        # sent; only the goodbye failed
                    return True, f"{self.host}:{port}"
                errors.append(f"port {port}: {e.__class__.__name__}: {e}")
        return False, "; ".join(errors)

    def check_login(self):
        """Sign in without sending anything: (ok, message)."""
        return self._with_server(lambda s: None)

    def send(self, to, subject, body_html, attachments=(), cc=()):
        """Send an HTML email with optional file attachments. Returns whether it was sent."""
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = " ".join(subject.split()), self.user, to
        cc = [c for c in dict.fromkeys(cc) if c and c.lower() != to.lower()]
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg.set_content(html_to_text(body_html))
        msg.add_alternative(body_html, subtype="html")
        for path in map(Path, attachments):
            kind = (mimetypes.guess_type(path.name)[0] or "application/octet-stream").split("/")
            msg.add_attachment(path.read_bytes(), maintype=kind[0], subtype=kind[1], filename=path.name)
        ok, detail = self._with_server(lambda s: s.send_message(msg))
        # WARNING, not ERROR, so a handler that mails errors can't loop
        log.log(logging.INFO if ok else logging.WARNING, "Email %r to %s %s (%s)", subject, to,
                "sent" if ok else "failed", detail)
        return ok


def render_notice(title, paragraphs, url=None, button="Open"):
    """A simple HTML notice. Everything is escaped."""
    e, font = html.escape, "font-family:Arial,Helvetica,sans-serif"
    body = "".join(f"<p style='{font};font-size:14px;color:#222'>{e(str(p))}</p>" for p in paragraphs)
    link = (f"<a href='{e(url)}' style='{font};background:#304cb2;color:#fff;font-size:14px;padding:8px 16px;"
            f"border-radius:4px;text-decoration:none;display:inline-block'>{e(button)}</a>") if url else ""
    return (f"<!doctype html><html><body style='margin:0;padding:16px;background:#f2f2f2'>"
            f"<div style='max-width:600px;margin:auto;background:#fff;border:1px solid #ccc;border-radius:6px'>"
            f"<div style='{font};font-size:18px;font-weight:bold;color:#fff;background:#222;padding:14px 16px'>"
            f"{e(title)}</div><div style='padding:14px 16px'>{body}{link}</div></div></body></html>")
