"""Sign in to a site described by a LoginSpec, including one-time codes."""
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from .errors import LoginFailed
from .find import Strategy, container_of, css, find, label, page_text, placeholder, role, text, type_checked

log = logging.getLogger(__name__)

USERNAME = (css("input[autocomplete='username'], input[name='username'], input[type='email'], input[name='email']"),
            label(r"^\s*(?:user\s*name|e-?mail(?: address)?)\s*\*?\s*$"))
PASSWORD = (css("input[type='password']"),)
SUBMIT = (role("button", r"^\s*(?:log|sign)\s*in\s*$"), css("button[type='submit'], input[type='submit']"))
CODE_INPUT = (css("input[autocomplete='one-time-code']"),
              label(r"verification|passcode|security code|one[- ]time|^\s*code\s*$"),
              placeholder(r"verification|passcode|security code|one[- ]time|^\s*code\s*$"),
              css("input[name*='otp' i], input[id*='otp' i], input[name*='passcode' i], "
                  "input[name*='verification' i], input[id*='verification' i]"))
CODE_SUBMIT = (role("button", r"verify|submit|continue|log\s*in|sign\s*in|confirm"), css("button[type='submit']"))
REMEMBER_ME = r"remember\s*me|keep me (?:logged|signed) in|stay (?:logged|signed) in"
CODE_TEXT = (r"we(?:'ve| have)? sent (?:a|you a) code|verify (?:that )?it'?s you|confirm (?:that )?it'?s you|"
             r"(?:get|send|receive) (?:a|your|the) (?:verification |security )?code")
BAD_LOGIN = (r"(?:user\s*name|account number|e-?mail|password)[^.]{0,60}(?:incorrect|invalid|doesn'?t match|"
             r"do not match|not recognized)|(?:incorrect|invalid) (?:user\s*name|e-?mail|password|credentials)|"
             r"account (?:is |has been )?locked")


@dataclass(frozen=True)
class Credentials:
    username: str
    password: str = field(repr=False)

    @classmethod
    def from_env(cls, prefix):
        """PREFIX_USERNAME and PREFIX_PASSWORD."""
        return cls(os.environ[f"{prefix}_USERNAME"], os.environ[f"{prefix}_PASSWORD"])


@dataclass
class LoginSpec:
    """Everything specific to one site's sign-in. Only `url` and `signed_in` are required."""
    url: str
    signed_in: Sequence[Strategy]           # any of these visible = signed in (e.g. a Log out link)
    entry: Sequence[Strategy] = ()          # button that opens the login form, if it isn't shown at `url`
    username: Sequence[Strategy] = USERNAME
    password: Sequence[Strategy] = PASSWORD
    submit: Sequence[Strategy] = SUBMIT
    code_input: Sequence[Strategy] = CODE_INPUT
    code_boxes: str | None = None           # CSS for one-digit-per-box code inputs
    code_submit: Sequence[Strategy] = CODE_SUBMIT
    bad_login: str = BAD_LOGIN              # regex on the page text
    code_text: str = CODE_TEXT              # regex: a code step without a code box yet
    remember_me: str | None = REMEMBER_ME   # regex for a checkbox to tick, so logins last longer
    hosts: Sequence[str] = ()               # where credentials may be typed; default: url's domain
    timeout: float = 30.0

    def allows(self, url):
        host = (urlsplit(url).hostname or "").lower()
        allowed = self.hosts or ((urlsplit(self.url).hostname or "").lower().removeprefix("www."),)
        return any(host == a or host.endswith("." + a) for a in allowed)


@dataclass(frozen=True)
class LoginResult:
    status: str     # success, already_signed_in, code_required, bad_credentials, not_found, error, timeout
    detail: str = ""

    @property
    def ok(self):
        return self.status in ("success", "already_signed_in")

    def raise_for_status(self):
        if not self.ok:
            raise LoginFailed(self)
        return self


# code_provider(since) -> the code, or None. `since`: when the step that triggers the code was started.
CodeProvider = Callable[[datetime], str | None]
# manual_assist(message) -> True once a watching person has done what the message asks in the window.
ManualAssist = Callable[[str], bool]


def console_assist(message):
    """A manual_assist that asks in the terminal; does nothing when nobody is there."""
    if not sys.stdin.isatty():
        return False
    input(f"{message} Then press Enter here. ")
    return True


class LoginFlow:
    """One attempt, never a retry with the same password: repeated failures lock accounts."""

    def __init__(self, session, spec, credentials, code_provider: CodeProvider | None = None,
                 manual_assist: ManualAssist | None = None, steps=None):
        """`steps`: a StepLog to record the sign-in."""
        self.s, self.spec, self.credentials, self.code_provider = session, spec, credentials, code_provider
        self.manual_assist, self.steps = manual_assist, steps

    def run(self):
        """Returns a LoginResult; raises Blocked if the site shows a challenge page."""
        result = self._run()
        log.log(logging.INFO if result.ok else logging.WARNING, "Sign-in: %s %s", result.status, result.detail)
        if self.steps:
            self._step(f"Result: {result.status} {result.detail}".strip(), result.status)
        elif not result.ok:
            self.s.screenshot(f"login-{result.status}")
        return result

    def _step(self, message, shot=None):
        if self.steps:
            self.steps.log(message)
            if shot:
                self.steps.shot(shot)

    def _assist(self, message):
        if not self.manual_assist:
            return False
        self._step(f"Asking for help: {message}", "needs-help")
        return self.manual_assist(message)

    def _run(self):
        page, human, spec = self.s.page, self.s.human, self.spec
        self._step(f"Opening {spec.url}")
        self.s.open(spec.url, where="login page")
        password = self._wait_form_or_signed_in()
        if password is None and self._assist("Couldn't find the login form. Open it in the browser window."):
            password = self._wait_form_or_signed_in()
        if password == "signed_in":
            return LoginResult("already_signed_in")
        if password is None:
            return LoginResult("not_found", "password box")
        form = container_of(password)
        username = find(page, spec.username, fields=True, within=form) or find(page, spec.username, fields=True)
        if username is None:
            return LoginResult("not_found", "username box")

        where = _frame_url(password)
        if not (spec.allows(page.url) and spec.allows(where) and spec.allows(_frame_url(username))):
            return LoginResult("error", f"login form is on an unexpected host: {urlsplit(where).hostname}")
        if not type_checked(human, username, self.credentials.username):
            return LoginResult("error", "username didn't end up in its box")
        if not (spec.allows(page.url) and spec.allows(_frame_url(password))):
            return LoginResult("error", "page changed while typing")
        if not type_checked(human, password, self.credentials.password, secret=True):
            return LoginResult("error", "password didn't end up in its box")

        self._tick_remember_me(form)
        self._step("Submitting", "filled")
        since = datetime.now(timezone.utc)
        submit = find(page, spec.submit, timeout=3, within=form)
        if submit is not None:
            human.click(submit)
        else:
            human.press("Enter")
        result = self._outcome()
        return self._enter_code(since) if result.status == "code_required" else result

    def _wait_form_or_signed_in(self):
        page, spec = self.s.page, self.spec
        end = time.monotonic() + spec.timeout
        opened = False
        while True:
            if find(page, spec.signed_in):
                return "signed_in"
            password = find(page, spec.password, fields=True)
            if password is not None:
                return password
            entry = None if opened else find(page, spec.entry)
            if entry is not None:
                self.s.human.click(entry)
                opened = True
            self.s.check_blocked("login page")
            if time.monotonic() >= end:
                return None
            page.wait_for_timeout(250)

    def _tick_remember_me(self, form):
        if not self.spec.remember_me or form is None:
            return
        try:
            box = form.get_by_role("checkbox", name=re.compile(self.spec.remember_me, re.I)).first
            if not box.count() or box.is_checked(timeout=500):
                return
            # a styled checkbox can be hidden behind its label
            target = box if box.is_visible() else find(self.s.page, [text(self.spec.remember_me)], within=form)
            if target is not None:
                self.s.human.click(target)
        except PlaywrightError as e:        # optional: sign in without it
            log.info("Remember me not ticked: %s", str(e).splitlines()[0])

    def _code_field(self):
        page = self.s.page
        if self.spec.code_boxes:
            return find(page, [css(self.spec.code_boxes)], fields=True)
        return find(page, self.spec.code_input, fields=True)

    def _status(self):
        self.s.check_blocked("sign-in")
        if self._code_field() is not None:
            return LoginResult("code_required")
        if find(self.s.page, self.spec.signed_in):
            return LoginResult("success")
        shown = page_text(self.s.page)
        bad = re.search(self.spec.bad_login, shown, re.I)
        if bad:
            return LoginResult("bad_credentials", bad.group(0))
        return LoginResult("code_required") if re.search(self.spec.code_text, shown, re.I) else None

    def _outcome(self, ignore=None):
        """Wait until the same result shows twice in a row: pages re-render while loading."""
        end, last = time.monotonic() + self.spec.timeout, None
        while time.monotonic() < end:
            result = self._status()
            if result and result.status != ignore and result == last:
                return result
            last = result
            self.s.page.wait_for_timeout(500)
        return LoginResult("timeout", f"no recognisable result after {self.spec.timeout:.0f}s")

    def _enter_code(self, since):
        page, human, spec = self.s.page, self.s.human, self.spec
        if self._code_field() is None:      # probably asks how to send the code
            since = datetime.now(timezone.utc)
            if not self._assist("The site wants to verify it's you. Choose how to get the code in the window."):
                return LoginResult("code_required", "no code box shown")
            find(page, [css(spec.code_boxes)] if spec.code_boxes else spec.code_input, timeout=10, fields=True)
        self._step("Waiting for the code")
        code = self.code_provider(since) if self.code_provider else None
        if not code:
            return LoginResult("code_required", "no code received" if self.code_provider else "no code_provider")
        code = code.strip()
        if not spec.allows(page.url):
            return LoginResult("error", f"code form is on an unexpected host: {urlsplit(page.url).hostname}")
        code_field = self._code_field()
        if code_field is None:
            return LoginResult("not_found", "code box")
        if not spec.allows(_frame_url(code_field)):
            return LoginResult("error", f"code box is on an unexpected host: {urlsplit(_frame_url(code_field)).hostname}")
        submit = find(page, spec.code_submit, within=container_of(code_field))
        if spec.code_boxes:
            boxes = page.locator(spec.code_boxes)
            if boxes.count() != len(code):
                return LoginResult("error", f"{boxes.count()} code boxes for a {len(code)}-digit code")
            for i, digit in enumerate(code):
                human.type(boxes.nth(i), digit, typos=False)
        else:
            human.type(code_field, code, typos=False, clear=True)
        page.wait_for_timeout(1500)         # many pages submit by themselves after the last digit
        if self._code_field() is not None:
            if submit is not None and submit.is_visible() and submit.is_enabled():
                human.click(submit)
            else:
                human.press("Enter")
        result = self._outcome(ignore="code_required")
        if result.status == "timeout" and self._code_field() is not None:
            return LoginResult("code_required", "the code wasn't accepted")
        return result


def _frame_url(el):
    """Address of the document (frame) the element is in; '' if it can't be read."""
    try:
        return el.evaluate("e => e.ownerDocument.location.href", timeout=2000)
    except PlaywrightError:
        return ""


def email_codes(reader, sender, **options):
    """A code_provider that reads the code from mail: email_codes(EmailCodeReader(...), "noip.com")."""
    return lambda since: reader.wait_for_code(sender, since=since, **options)
