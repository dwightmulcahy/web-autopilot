"""Find elements by several strategies, so a small redesign doesn't break the app."""
import re
import time
from dataclasses import dataclass

from playwright.sync_api import Error as PlaywrightError


@dataclass(frozen=True)
class Strategy:
    kind: str
    value: str
    name: str = ""

    def locate(self, scope):
        if self.kind == "role":
            return scope.get_by_role(self.value, name=re.compile(self.name, re.I))
        if self.kind == "label":
            return scope.get_by_label(re.compile(self.value, re.I))
        if self.kind == "placeholder":
            return scope.get_by_placeholder(re.compile(self.value, re.I))
        if self.kind == "text":
            return scope.get_by_text(re.compile(self.value, re.I))
        return scope.locator(self.value)


def role(role_name, name):
    """ARIA role plus a case-insensitive regex for its accessible name."""
    return Strategy("role", role_name, name)


def label(pattern):
    return Strategy("label", pattern)


def placeholder(pattern):
    return Strategy("placeholder", pattern)


def text(pattern):
    return Strategy("text", pattern)


def css(selector):
    return Strategy("css", selector)


_IS_TEXT_FIELD = """e => (e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT' &&
    !['hidden','checkbox','radio','submit','button','image','reset','file'].includes((e.type||'').toLowerCase())))
    && !e.readOnly"""


def find(page, strategies, timeout=0.0, poll=0.25, within=None, fields=False):
    """First visible, enabled element matching any strategy, in order, or None. Searches the page and its
    iframes, or only inside the locator `within`. fields=True accepts only editable text inputs, never
    links or buttons that share a label."""
    end = time.monotonic() + timeout
    while True:
        scopes = [within] if within is not None else [page, *(f for f in page.frames if f != page.main_frame)]
        for scope in scopes:
            for strategy in strategies:
                try:
                    found = strategy.locate(scope)
                    for i in range(min(found.count(), 5)):
                        el = found.nth(i)
                        # short timeouts: if the page navigates right here, these would wait for an
                        # element that is gone
                        if (el.is_visible() and el.is_enabled(timeout=500)
                                and (not fields or el.evaluate(_IS_TEXT_FIELD, timeout=500))):
                            return el
                except PlaywrightError:     # re-rendered or navigated under us
                    continue
        if time.monotonic() >= end:
            return None
        page.wait_for_timeout(poll * 1000)


def container_of(el):
    """The form (or dialog) an element belongs to, or None."""
    for xpath in ("ancestor::form[1]", "ancestor::*[@role='dialog' or @aria-modal='true'][1]"):
        box = el.locator(f"xpath={xpath}")
        if box.count():
            return box.first
    return None


def page_text(page):
    """Visible text of the page and its iframes."""
    parts = []
    for frame in page.frames:
        try:
            parts.append(frame.locator("body").inner_text(timeout=2000))
        except PlaywrightError:
            pass
    return "\n".join(parts)


def type_checked(human, el, value, secret=False):
    """Type into a field and confirm it took; retries once without typos. Secrets are never mistyped
    on purpose, and only their length is compared."""
    def ok():
        try:
            got = el.input_value(timeout=2000)
        except PlaywrightError:
            return False
        return len(got) == len(value) if secret else got.strip() == value.strip()

    for typos in (not secret, False):
        human.type(el, value, typos=typos, clear=True)
        if ok():
            return True
    return False
