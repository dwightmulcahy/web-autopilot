import io
import logging

import pytest

from web_autopilot.applog import MASK, RedactingFilter, Redactor, redact, setup_logging
from web_autopilot.settings import Settings


@pytest.mark.parametrize("text, kept", [
    ("password=hunter22 user=dwight", "user=dwight"),
    ("GET /cb?code=1&token=abc123def&next=/home", "next=/home"),
    ('{"username": "d", "password": "p@ss \\"word\\""}', '"username": "d"'),
    ("{'api_key': 'sk-123456'}", "'api_key'"),
    ("Authorization: Bearer abcdefghijklmnop", "Authorization:"),
    ("headers:\nCookie: sid=abc; theme=dark\nAccept: */*", "Accept: */*"),
    ("Set-Cookie: session=xyz; HttpOnly", "Set-Cookie:"),
    ("sent basic dXNlcjpwYXNzd29yZA== to proxy", "to proxy"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U ok", " ok"),
    ("csrf_token=deadbeef0123 otp=482913 SESSION_ID=q1w2e3", ""),
])
def test_secret_shapes_are_masked(text, kept):
    out = Redactor()(text)
    assert MASK in out and kept in out
    for secret in ("hunter22", "abc123def", "p@ss", "sk-123456", "abcdefghijklmnop", "sid=abc", "xyz",
                   "dXNlcjpw", "eyJhbGci", "deadbeef0123", "482913", "q1w2e3"):
        assert secret not in out


def test_ordinary_text_is_left_alone():
    text = "Fare dropped to $89 for 2026-03-14; 3 seats left. Code review passed."
    assert Redactor()(text) == text


def test_registered_values_are_masked_everywhere():
    r = Redactor()
    r.add("Tr0ub4dor&3")
    r.add("abc")            # too short to mask safely
    r.add(None)
    assert r("typed Tr0ub4dor&3 into abc box") == f"typed {MASK} into abc box"


def logger_with(filter_, stream):
    log = logging.getLogger(f"t{id(stream)}")
    log.propagate = False
    log.setLevel(logging.DEBUG)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(filter_)
    log.addHandler(handler)
    return log


def test_filter_redacts_arguments_tracebacks_and_stacks():
    out = io.StringIO()
    log = logger_with(RedactingFilter(Redactor()), out)
    log.warning("login %s", {"password": "s3cretpw"})
    try:
        raise ValueError("token=abcdef123")
    except ValueError:
        log.exception("failed with password=%s", "zzz999")
    log.info("where", stack_info=True)
    log.info("bad %d format", "x")
    text = out.getvalue()
    assert "s3cretpw" not in text and "abcdef123" not in text and "zzz999" not in text
    assert "ValueError" in text and "Stack (most recent call last)" in text and "'bad %d format'" in text


def test_filter_runs_once_per_record():
    record = logging.makeLogRecord({"msg": "password=%s", "args": ("x1234",)})
    f = RedactingFilter(Redactor())
    assert f.filter(record) and f.filter(record) and record.getMessage() == f"password={MASK}"


def test_setup_logging_writes_redacted_records_to_both(tmp_path):
    out = io.StringIO()
    settings = Settings(data_dir=tmp_path, log_level="DEBUG")
    events = setup_logging(settings, out)
    setup_logging(settings, out)            # again: handlers replaced, not doubled
    redact.add("app-pass-word")
    try:
        logging.getLogger("x").info("SMTP login with app-pass-word, token=t0k3n99")
    finally:
        redact._values.discard("app-pass-word")
    assert out.getvalue().count("SMTP login") == 1
    assert "app-pass-word" not in out.getvalue() and "t0k3n99" not in out.getvalue()
    stored = events.recent()[0]["message"]
    assert stored == f"SMTP login with {MASK}, token={MASK}"
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, "_web_autopilot", False)]:
        root.removeHandler(handler)
