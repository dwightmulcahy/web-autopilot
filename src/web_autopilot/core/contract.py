"""Notice when a site changes its pages, before it breaks the app in confusing ways."""
import re
from dataclasses import dataclass

from .errors import PageContractError


@dataclass(frozen=True)
class PageContract:
    """Elements a page must have: PageContract("hosts", {"host rows": "div.zone-record"}).check(page)."""
    name: str
    required: dict[str, str]        # label -> CSS selector

    def missing(self, page):
        return [label for label, selector in self.required.items() if not page.locator(selector).count()]

    def check(self, page):
        missing = self.missing(page)
        if missing:
            raise PageContractError(self.name, missing)


# Form controls and landmarks. Digits and CSS-module hashes are normalised; pop-ups are skipped.
_STRUCTURE_JS = r"""() => {
  const keep = (v) => (v || "").replace(/[0-9]+/g, "#").replace(/__[A-Za-z0-9]{5}\b/g, "");
  const popup = "[role=dialog], [role=alertdialog], [aria-modal=true], dialog, [id^=onetrust], " +
                "[role=listbox], [role=option], [role=menu]";
  const out = new Set();
  document.querySelectorAll("form, input, select, textarea, button, [role=radio], [role=tab], [data-test], main, nav")
    .forEach((e) => {
      if (e.closest(popup)) return;
      const tag = e.tagName.toLowerCase();
      const bits = [e.getAttribute("role"), keep(e.id), keep(e.getAttribute("name")), keep(e.getAttribute("data-test"))];
      if (tag === "button" && !bits.slice(1).some(Boolean)) return;
      out.add([tag, ...bits].filter(Boolean).join("|"));
    });
  return [...out].sort();
}"""


@dataclass(frozen=True)
class StructureChange:
    page_name: str
    gone: list[str]
    new: list[str]


class StructureWatch:
    """Compares a page's controls with the last visit. A difference counts once it shows on two visits in
    a row; then check() returns a StructureChange and the new structure becomes the baseline."""

    def __init__(self, store):
        self.store = store

    def check(self, page, name, ignore=()):
        """`ignore`: regexes for controls that come and go."""
        now = [x for x in page.evaluate(_STRUCTURE_JS) if not any(re.search(p, x) for p in ignore)]
        key, pending_key = f"structure:{name}", f"structure-pending:{name}"
        before = self.store.get(key)
        if before is not None:
            before = [x for x in before if not any(re.search(p, x) for p in ignore)]
        if before is None or before == now:
            self.store.update({key: now, pending_key: None})
            return None
        if self.store.get(pending_key) != now:
            self.store.set(pending_key, now)
            return None
        self.store.update({key: now, pending_key: None})
        return StructureChange(name, sorted(set(before) - set(now)), sorted(set(now) - set(before)))
