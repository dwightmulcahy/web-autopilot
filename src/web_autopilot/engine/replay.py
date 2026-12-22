"""Run an automation in an open BrowserSession, step by step.

Every step: resolve the target (unique, fingerprint checked), check the address is allowed, check approval
for steps that change something, act, wait, check. Failures are classified; only idempotent steps are retried,
and only on transient browser errors. A run never retries after a block.
"""
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from ..core.errors import Blocked, EgressDenied, ElementCovered, PageBudgetExceeded
from ..core.find import page_text
from . import extract as extraction
from . import schema as s
from .locate import Resolved, Unresolved, resolve
from .variables import VariableError, render, resolve_date

log = logging.getLogger(__name__)
IDEMPOTENT = (s.GoTo, s.WaitFor, s.Assert, s.Pause, s.Scroll, s.Fill, s.Select, s.Extract)
MAX_JSON = 2_000_000


class StepFailed(Exception):
    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind, self.detail = kind, detail


class NeedsApproval(Exception):
    def __init__(self, key: str, reason: str):
        super().__init__(reason)
        self.key, self.reason = key, reason


@dataclass
class StepResult:
    index: int
    step_id: str
    type: str
    status: str                 # ok, failed, skipped (optional step failed), awaiting_approval
    started: float
    finished: float
    detail: str = ""
    error_kind: str | None = None
    candidate: int | None = None
    approval_key: str | None = None
    screenshot: str | None = None


@dataclass
class RunResult:
    status: str                 # succeeded, failed, awaiting_approval, blocked, cancelled
    steps: list[StepResult] = field(default_factory=list)
    error_kind: str | None = None
    message: str = ""
    pages: int = 0
    outputs: dict[str, list[dict]] = field(default_factory=dict)


def resolve_values(automation: s.Automation, given: dict[str, str], today: date) -> dict[str, str]:
    """Final variable values: given ones, defaults, dates resolved and formatted. Raises VariableError."""
    out = {}
    for var in automation.variables:
        raw = given.get(var.name)
        if raw is None or raw == "":
            raw = var.default
        if raw is None:
            if var.required:
                raise VariableError(f"{var.name} needs a value")
            raw = ""
        if var.kind == "date" and raw:
            try:
                raw = resolve_date(raw, today).strftime(var.format)
            except VariableError:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                    raise
                raw = date.fromisoformat(raw).strftime(var.format)
        elif var.kind == "number" and raw:
            try:
                float(raw)
            except ValueError:
                raise VariableError(f"{var.name} must be a number") from None
        out[var.name] = raw
    unknown = set(given) - {v.name for v in automation.variables}
    if unknown:
        raise VariableError(f"unknown variables: {', '.join(sorted(unknown))}")
    return out


class Replay:
    def __init__(self, session, automation: s.Automation, values: dict[str, str],
                 approved: Callable[[str, str], bool], *, cancelled: Callable[[], bool] = lambda: False,
                 on_step: Callable[[StepResult], None] | None = None, clock: Callable[[], float] = time.monotonic,
                 screenshots: bool = True):
        self.s, self.a, self.values, self.approved = session, automation, values, approved
        self.cancelled, self.on_step, self.clock, self.screenshots = cancelled, on_step, clock, screenshots
        self.pages = 0
        self.outputs: dict[str, list[dict]] = {}
        self.responses: list[tuple[str, object]] = []
        self.wants_json = any(isinstance(step, s.Extract) and step.mode == "json" for step in automation.steps)
        self.secret_values = {automation.variables[i].name for i in range(len(automation.variables))
                              if automation.variables[i].kind == "secret"}

    # ---------- run ----------
    def run(self) -> RunResult:
        result = RunResult("succeeded")
        page = self.s.page
        page.on("framenavigated", self._navigated)
        if self.wants_json:
            page.on("response", self._response)
        deadline = self.clock() + self.a.limits.run_timeout
        try:
            self._goto(self.a.start_url, deadline)
            for index, step in enumerate(self.a.steps):
                if self.cancelled():
                    result.status, result.error_kind, result.message = "cancelled", "cancelled", "cancelled"
                    break
                step_result = self._step(index, step, deadline)
                result.steps.append(step_result)
                if self.on_step:
                    self.on_step(step_result)
                if step_result.status == "awaiting_approval":
                    result.status, result.error_kind = "awaiting_approval", "approval"
                    result.message = f"step {index + 1} needs approval: {step_result.detail}"
                    break
                if step_result.status == "failed":
                    result.status, result.error_kind = "failed", step_result.error_kind
                    result.message = f"step {index + 1} ({step.type}): {step_result.detail}"
                    break
        except Blocked as e:
            result.status, result.error_kind, result.message = "blocked", "blocked", str(e)
        except StepFailed as e:            # the start page
            result.status, result.error_kind, result.message = "failed", e.kind, f"start page: {e.detail}"
        finally:
            try:
                page.remove_listener("framenavigated", self._navigated)
                if self.wants_json:
                    page.remove_listener("response", self._response)
            except Exception:       # page closed
                pass
        result.pages = self.pages
        result.outputs = self.outputs if result.status == "succeeded" else {}
        return result

    def _response(self, response) -> None:
        """Keep recent JSON responses from allowed hosts, for json extraction (bounded; never logged)."""
        try:
            if not self.a.allows(response.url) or "json" not in (response.headers.get("content-type") or ""):
                return
            body = response.body()
            if len(body) > MAX_JSON:
                return
            import json
            self.responses = [*self.responses[-29:], (response.url, json.loads(body))]
        except Exception as e:      # redirects, aborted requests, invalid JSON
            log.debug("response not kept: %s", e)

    def _navigated(self, frame) -> None:
        if frame == self.s.page.main_frame:
            self.pages += 1

    def _step(self, index: int, step, deadline: float) -> StepResult:
        started = time.time()
        res = StepResult(index, step.id, step.type, "ok", started, started)
        if not self._location_allowed():
            res.status, res.error_kind = "failed", "navigation"
            res.detail = f"the page is outside the allowed domains ({_host(self.s.page.url)})"
            return res
        attempts = 3 if isinstance(step, IDEMPOTENT) else 1
        for attempt in range(1, attempts + 1):
            try:
                res.candidate, res.detail = self._do(step, deadline)
                break
            except NeedsApproval as e:
                res.status, res.approval_key, res.detail, res.error_kind = "awaiting_approval", e.key, e.reason, "approval"
                break
            except StepFailed as e:
                res.status, res.error_kind, res.detail = "failed", e.kind, e.detail
                break
            except (Blocked, PageBudgetExceeded):
                raise
            except EgressDenied as e:
                res.status, res.error_kind, res.detail = "failed", "egress", str(e)
                break
            except ElementCovered as e:
                res.status, res.error_kind, res.detail = "failed", "covered", str(e)
                break
            except PlaywrightTimeout as e:
                res.status, res.error_kind, res.detail = "failed", "timeout", _first_line(e)
                if attempt == attempts:
                    break
            except PlaywrightError as e:      # transient: navigation interrupted, target closed, network
                res.status, res.error_kind, res.detail = "failed", "browser", _first_line(e)
                if attempt == attempts:
                    break
            if attempt < attempts:
                log.info("Step %s: retrying after %s", index + 1, res.detail)
                res.status, res.error_kind = "ok", None
        if res.status == "failed" and step.optional:
            res.status = "skipped"
        if res.status in ("ok", "skipped") and not self._location_allowed():
            res.status, res.error_kind = "failed", "navigation"
            res.detail = f"the page left the allowed domains ({_host(self.s.page.url)})"
        if res.status != "ok" and self.screenshots:
            shot = self.s.screenshot(f"step{index + 1}-{res.status}")
            res.screenshot = str(shot) if shot else None
        res.finished = time.time()
        return res

    def _location_allowed(self) -> bool:
        url = self.s.page.url
        return url == "about:blank" or self.a.allows(url)

    # ---------- steps ----------
    def _remaining(self, deadline: float, want: float) -> float:
        left = deadline - self.clock()
        if left <= 0:
            raise StepFailed("timeout", "the run took longer than its time limit")
        return min(want, left)

    def _text(self, template: str) -> str:
        try:
            return render(template, self.values)
        except VariableError as e:
            raise StepFailed("variables", str(e)) from None

    def _goto(self, url: str, deadline: float) -> None:
        if not self.a.allows(url):
            raise StepFailed("navigation", f"{_host(url)} isn't in the allowed domains")
        if self.pages >= self.a.limits.max_pages:
            raise StepFailed("budget", f"the run already loaded {self.pages} pages (limit {self.a.limits.max_pages})")
        self.s.page.set_default_navigation_timeout(self._remaining(deadline, 30) * 1000)
        self.s.open(url, look_around=self.a.behavior.look_around)

    def _target(self, step, deadline: float) -> Resolved:
        try:
            return resolve(self.s.page, step.target, self._remaining(deadline, step.timeout))
        except Unresolved as e:
            raise StepFailed(e.kind, e.detail) from None

    def _approve(self, step, target, resolved: Resolved | None, why: str) -> None:
        key = s.target_key(target, resolved.candidate if resolved else 0)
        if not self.approved(step.id, key):
            if resolved and resolved.candidate:
                why += f" (matched by fallback candidate {resolved.candidate + 1}, which needs its own approval)"
            raise NeedsApproval(key, why)

    def _settle(self, deadline: float) -> None:
        """After an action: give a navigation time to start, then wait for the page to load."""
        self.s.page.wait_for_timeout(300)
        try:
            self.s.page.wait_for_load_state("domcontentloaded", timeout=self._remaining(deadline, 10) * 1000)
        except PlaywrightTimeout:
            pass
        self.s.check_blocked("after a step")

    def _do(self, step, deadline: float) -> tuple[int | None, str]:
        human = self.s.human
        if self.pages > self.a.limits.max_pages:
            raise StepFailed("budget", f"the run loaded more than {self.a.limits.max_pages} pages")
        if isinstance(step, s.GoTo):
            url = self._text(step.url)
            self._goto(url, deadline)
            return None, f"opened {_host(url)}"
        if isinstance(step, s.Pause):
            human.sleep(self._remaining(deadline, step.seconds))
            return None, ""
        if isinstance(step, s.WaitFor):
            return self._wait_for(step, deadline)
        if isinstance(step, s.Assert):
            return self._assert(step, deadline)
        if isinstance(step, s.Extract):
            return self._extract(step, deadline)
        if isinstance(step, s.Scroll):
            if step.target is not None:
                resolved = self._target(step, deadline)
                human.scroll_into_view(resolved.element)
                return resolved.candidate, ""
            for _ in range(step.pages):
                human.scroll(human.h * (0.85 if step.direction == "down" else -0.85))
            return None, ""
        if isinstance(step, s.Press) and step.target is None:
            if step.effect or step.key == "Enter":
                self._approve(step, None, None, f"pressing {step.key} may submit something")
            human.press(step.key)
            self._settle(deadline)
            return None, f"pressed {step.key}"

        resolved = self._target(step, deadline)
        el, facts = resolved.element, resolved.facts
        if isinstance(step, s.Click):
            if step.effect or facts.get("submit"):
                self._approve(step, step.target, resolved, "this click changes something on the site"
                              if step.effect else "this click submits a form")
            human.click(el) if self.a.behavior.humanize else el.click()
            self._settle(deadline)
            return resolved.candidate, f"clicked {facts.get('tag')}"
        if isinstance(step, s.Fill):
            value = self._text(step.value)
            secret = step.secret or facts.get("type") == "password"
            if secret and not step.secret:
                raise StepFailed("secret", "this is a password field: mark the step secret and use a secret variable")
            if self.a.behavior.humanize:
                human.type(el, value, typos=self.a.behavior.typos and not secret, clear=True)
            else:
                el.fill(value)
            if not secret and el.input_value().strip() != value.strip():
                raise StepFailed("input", "the field didn't keep the value")
            return resolved.candidate, "filled a secret field" if secret else f"filled {len(value)} characters"
        if isinstance(step, s.Select):
            value = self._text(step.value)
            if self.a.behavior.humanize:
                human.click(el)
            try:
                el.select_option(label=value, timeout=3000)
            except PlaywrightError:
                el.select_option(value=value, timeout=3000)
            return resolved.candidate, f"selected {value!r}"
        if isinstance(step, s.Check):
            if step.effect:
                self._approve(step, step.target, resolved, "this changes something on the site")
            if el.is_checked() != step.checked:
                human.click(el) if self.a.behavior.humanize else el.set_checked(step.checked)
            if el.is_checked() != step.checked:
                raise StepFailed("input", "the box didn't change")
            return resolved.candidate, "checked" if step.checked else "unchecked"
        assert isinstance(step, s.Press)
        if step.effect or (step.key == "Enter" and facts.get("inForm")):
            self._approve(step, step.target, resolved, f"pressing {step.key} here may submit a form")
        human.click(el) if self.a.behavior.humanize else el.focus()
        human.press(step.key)
        self._settle(deadline)
        return resolved.candidate, f"pressed {step.key}"

    def _extract(self, step: s.Extract, deadline: float) -> tuple[int | None, str]:
        element = scope = None
        candidate = None
        if step.target is not None:
            resolved = self._target(step, deadline)
            candidate = resolved.candidate
            element = scope = resolved.element
        elif step.mode == "list":
            # rows may render late: wait for the first one (or give up quietly if none are allowed)
            try:
                self.s.page.locator(step.row or "").first.wait_for(timeout=self._remaining(deadline, step.timeout) * 1000)
            except PlaywrightTimeout:
                pass
        elif step.mode == "json":
            # the response may still be loading: wait for it within the step's time
            until = time.monotonic() + self._remaining(deadline, step.timeout)
            while not any((step.url_contains or "") in url for url, _ in self.responses) and time.monotonic() < until:
                self.s.page.wait_for_timeout(100)
        try:
            rows = extraction.run(self.s.page, step, element, scope, self.responses)
        except extraction.ExtractionFailed as e:
            raise StepFailed("extraction", str(e)) from None
        self.outputs[step.name] = rows
        return candidate, f"{len(rows)} row(s)"

    def _wait_for(self, step: s.WaitFor, deadline: float) -> tuple[int | None, str]:
        page = self.s.page
        if step.target is not None:
            return self._target(step, deadline).candidate, "appeared"
        wanted = self._text(step.url_contains or step.text or "")
        end = self.clock() + self._remaining(deadline, step.timeout)
        while True:
            here = page.url if step.url_contains is not None else page_text(page)
            if wanted.lower() in here.lower():
                return None, "appeared"
            if self.clock() >= end:
                raise StepFailed("timeout", f"{'address' if step.url_contains else 'page'} never contained {wanted!r}")
            page.wait_for_timeout(250)

    def _assert(self, step: s.Assert, deadline: float) -> tuple[int | None, str]:
        page = self.s.page
        candidate = None
        if step.url_contains is not None:
            wanted = self._text(step.url_contains)
            if wanted.lower() not in page.url.lower():
                raise StepFailed("assertion", f"the address doesn't contain {wanted!r}")
        if step.target is not None and step.absent:
            try:
                resolve(page, step.target, 0)
                raise StepFailed("assertion", "the element is there, but it shouldn't be")
            except Unresolved:
                return None, "absent as expected"
        text = page_text(page)
        if step.target is not None:
            resolved = self._target(step, deadline)
            candidate, text = resolved.candidate, resolved.element.inner_text()
        if step.text_contains is not None:
            wanted = self._text(step.text_contains)
            if wanted.lower() not in text.lower():
                raise StepFailed("assertion", f"{'the element' if step.target else 'the page'} doesn't contain {wanted!r}")
        return candidate, "as expected"


def _first_line(e: Exception) -> str:
    return (str(e).splitlines() or [e.__class__.__name__])[0][:300]


def _host(url: str) -> str:
    from urllib.parse import urlsplit
    return urlsplit(url).hostname or url[:60]
