"""App logging: stderr plus the SQLite event log, with secrets redacted before anything is written."""
import logging
import re
import sys
import threading

from .core.eventlog import EventLog
from .settings import Settings

MASK = "[redacted]"
_KEYS = (r"pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|otp|passcode|"
         r"one[_-]?time[_-]?code|verification[_-]?code|session(?:[_-]?id)?|sid|csrf(?:[_-]?token)?|auth(?:orization)?|"
         r"cookie|set-cookie|credentials?")
_PATTERNS = [
    # Authorization: Bearer abc / Cookie: a=b; c=d / Set-Cookie: ... (to the end of the line)
    (re.compile(r"(?im)^(\s*(?:authorization|proxy-authorization|cookie|set-cookie)\s*:\s*).+$"), r"\1" + MASK),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + MASK),
    # "password": "x"  /  'token': 'x'
    (re.compile(rf"""(?i)(["']?(?:{_KEYS})["']?\s*:\s*)(["'])(?:\\.|(?!\2).)*\2"""), r"\1\2" + MASK + r"\2"),
    # password=x (query strings, form bodies, key=value logs)
    (re.compile(rf"(?i)\b((?:{_KEYS})\s*=\s*)[^\s&;,'\"]+"), r"\1" + MASK),
    # long opaque tokens (JWTs, API keys)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), MASK),
]


class Redactor:
    """Masks secrets in text: known secret values, and common secret-bearing shapes."""

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()

    def add(self, value: str | None) -> None:
        """Mask this exact value wherever it appears (passwords, app passwords, keys). Values under 4
        characters are ignored: masking them would garble ordinary text."""
        if value and len(value) >= 4:
            with self._lock:
                self._values.add(value)

    def __call__(self, text: str) -> str:
        with self._lock:
            values = sorted(self._values, key=len, reverse=True)
        for value in values:
            text = text.replace(value, MASK)
        for pattern, replacement in _PATTERNS:
            text = pattern.sub(replacement, text)
        return text


redact = Redactor()


class RedactingFilter(logging.Filter):
    """Formats the message once, redacts it, and drops the arguments, so no handler sees the raw text."""

    def __init__(self, redactor: Redactor = redact):
        super().__init__()
        self.redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "_redacted", False):
            return True
        try:
            message = record.getMessage()
        except Exception:       # bad format arguments: log what we have
            message = f"{record.msg!r} {record.args!r}"
        record.msg, record.args = self.redactor(message), None
        if record.exc_info:
            record.exc_text = self.redactor(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        if record.stack_info:
            record.stack_info = self.redactor(record.stack_info)
        record._redacted = True
        return True


FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging(settings: Settings, stream=None) -> EventLog:
    """Root logger -> stderr and data_dir/events.db, both redacted. Returns the event log."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_web_autopilot", False):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(settings.log_level)
    console = logging.StreamHandler(stream or sys.stderr)
    console.setFormatter(logging.Formatter(FORMAT))
    events = EventLog(settings.data_dir, retention_days=settings.log_retention_days)
    handlers: list[logging.Handler] = [console, events]
    for handler in handlers:
        handler.addFilter(RedactingFilter())
        setattr(handler, "_web_autopilot", True)
        root.addHandler(handler)
    logging.captureWarnings(True)
    return events
