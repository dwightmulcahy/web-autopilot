"""Find a step's target: the first candidate that matches exactly one visible element whose fingerprint agrees."""
import time
from dataclasses import dataclass

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator as PWLocator
from playwright.sync_api import Page

from ..core.find import Strategy
from .schema import Fingerprint, Locator, Target

# Describes an element without reading what was typed into it (fields can hold secrets).
FINGERPRINT_JS = """e => {
  const field = ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.tagName);
  const label = e.getAttribute('aria-label') || (field ? ((e.labels && e.labels[0] && e.labels[0].innerText)
                || e.getAttribute('placeholder') || '') : (e.innerText || e.getAttribute('value') || ''));
  return {
    tag: e.tagName.toLowerCase(),
    type: e.getAttribute('type'),
    name: e.getAttribute('name'),
    id: e.id || null,
    role: e.getAttribute('role'),
    text: label.trim().replace(/\\s+/g, ' ').slice(0, 80) || null,
    submit: (e.tagName === 'BUTTON' && (e.getAttribute('type') || 'submit') === 'submit' && !!e.form)
            || (e.tagName === 'INPUT' && ['submit', 'image'].includes((e.type || '').toLowerCase())),
    inForm: !!e.form,
  };
}"""


class Unresolved(Exception):
    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind, self.detail = kind, detail     # not_found, ambiguous, fingerprint_mismatch


@dataclass
class Resolved:
    element: PWLocator
    candidate: int
    facts: dict


def strategy(loc: Locator) -> Strategy:
    if loc.kind == "testid":
        return Strategy("css", f'[data-testid="{loc.value}"]')
    if loc.kind == "role":
        return Strategy("role", loc.value, loc.name or "")
    return Strategy(loc.kind, loc.value)


def fingerprint_agrees(want: Fingerprint | None, got: dict) -> bool:
    """The tag must match; of the other recorded attributes, at least half."""
    if want is None:
        return True
    if want.tag != got.get("tag"):
        return False
    pairs = [(getattr(want, k), got.get(k)) for k in ("type", "name", "id", "role", "text") if getattr(want, k)]
    if not pairs:
        return True
    same = sum(1 for a, b in pairs if (b or "").strip().lower() == a.strip().lower())
    return same * 2 >= len(pairs)


def _scopes(page: Page, frame: str | None):
    if frame:
        return [f for f in page.frames if f.url.startswith(frame)]
    return [page, *(f for f in page.frames if f != page.main_frame)]


def _visible(found: PWLocator, limit: int = 6) -> list[PWLocator]:
    out = []
    try:
        for i in range(min(found.count(), limit)):
            el = found.nth(i)
            if el.is_visible():
                out.append(el)
    except PlaywrightError:
        pass
    return out


def resolve_once(page: Page, target: Target) -> Resolved:
    problem = Unresolved("not_found", "no candidate matched a visible element")
    for index, loc in enumerate(target.candidates):
        matches = []
        for scope in _scopes(page, target.frame):
            try:
                matches += _visible(strategy(loc).locate(scope))
            except PlaywrightError:
                continue
        if len(matches) > 1:
            problem = Unresolved("ambiguous", f"candidate {index + 1} ({loc.kind}) matched {len(matches)} elements")
            continue
        if not matches:
            continue
        try:
            facts = matches[0].evaluate(FINGERPRINT_JS, timeout=2000)
        except PlaywrightError:
            continue
        if not fingerprint_agrees(target.fingerprint, facts):
            if problem.kind == "not_found":
                problem = Unresolved("fingerprint_mismatch",
                                     f"candidate {index + 1} found a {facts.get('tag')} that doesn't match the recording")
            continue
        return Resolved(matches[0], index, facts)
    raise problem


def resolve(page: Page, target: Target, timeout: float, poll: float = 0.25) -> Resolved:
    """Retry until `timeout` seconds pass: pages render late."""
    end = time.monotonic() + timeout
    while True:
        try:
            return resolve_once(page, target)
        except Unresolved:
            if time.monotonic() >= end:
                raise
        page.wait_for_timeout(poll * 1000)
