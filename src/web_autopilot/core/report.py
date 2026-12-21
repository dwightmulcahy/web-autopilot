"""Tell someone when a site's pages change, with a screenshot and the page's HTML."""
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone

from .mail import render_notice

log = logging.getLogger(__name__)


class ChangeReporter:
    """Logs every problem and emails each distinct one once, then again after `repeat` if it persists.
    The HTML is from your own session and can hold personal data."""

    def __init__(self, store, mailer=None, to=(), repeat=timedelta(days=7)):
        self.store, self.mailer, self.repeat = store, mailer, repeat
        self.to = [to] if isinstance(to, str) else list(to)

    def contract(self, session, contract):
        """Report elements missing from the page. Returns their names."""
        missing = contract.missing(session.page)
        if missing:
            self.report(session, contract.name, "elements are missing", ", ".join(missing))
        return missing

    def structure(self, session, watch, name, ignore=()):
        """Run a StructureWatch; report controls that are gone, only log new ones."""
        change = watch.check(session.page, name, ignore)
        if change and change.gone:
            new = f"; new: {', '.join(change.new[:12])}" if change.new else ""
            self.report(session, name, "the structure changed", f"gone: {', '.join(change.gone[:12])}{new}")
        elif change:
            log.info("Page %s has new controls: %s", name, ", ".join(change.new))
        return change

    def step_failed(self, session, name, error):
        """Report a step that met something unexpected."""
        # digits out: one email per kind of failure
        return self.report(session, name, "a step failed",
                           f"{error.__class__.__name__}: {re.sub(r'[0-9]', '#', str(error))[:300]}")

    def report(self, session, name, what, details):
        """Returns whether an email was sent."""
        shot = session.screenshot(f"change-{name}")
        page = session.save_html(name)
        log.warning("Page change (%s): %s. %s", name, what, details, extra={"attachment": shot})
        key = "reported:" + hashlib.sha256(f"{name}|{what}|{details}".encode()).hexdigest()[:16]
        now, last = datetime.now(timezone.utc), self.store.get(key)
        if not self.mailer or not self.to or (last and now - datetime.fromisoformat(last) < self.repeat):
            return False
        body = render_notice(f"Page change: {name}", [
            f"{what}: {details}", "The app may stop working on this page until it's updated. The attached HTML "
            "comes from your own session: don't share it publicly."])
        sent = [self.mailer.send(to, f"Page change: {name}: {what}", body,
                                 attachments=[p for p in (shot, page) if p]) for to in self.to]
        if any(sent):       # not remembered otherwise, so the next visit tries again
            self.store.set(key, now.isoformat())
        return any(sent)
