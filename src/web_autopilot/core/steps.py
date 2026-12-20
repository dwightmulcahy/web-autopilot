"""A numbered record of one run: what was done, what the window showed, which requests were made."""
import logging
import re
from datetime import datetime
from urllib.parse import urlsplit

log = logging.getLogger(__name__)


class StepLog:
    """Writes to data_dir/steps/<name>-<time>/: steps.log, network.log and 01-….png screenshots."""

    def __init__(self, session, name):
        self.session, self.n, self.last = session, 0, None
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", name)
        self.dir = session.config.data_dir / "steps" / f"{slug}-{datetime.now():%Y%m%d-%H%M%S-%f}"
        self.dir.mkdir(parents=True)

    def _write(self, filename, line):
        with open(self.dir / filename, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%H:%M:%S} {line}\n")

    def log(self, message):
        log.info("%s", message)
        self._write("steps.log", message)

    def shot(self, name):
        """Screenshot of the current page. Returns the path, or None if it failed."""
        self.n += 1
        path = self.dir / f"{self.n:02d}-{re.sub(r'[^A-Za-z0-9_-]+', '-', name)[:60]}.png"
        self.last = self.session.save_screenshot(path) or self.last
        return path if self.last == path else None

    def watch_network(self, host):
        """Log status, method, host and path of requests to `host` and its subdomains: page loads,
        anything but GET, and errors. No query strings, headers or bodies."""
        def on_response(response):
            try:
                url, request = urlsplit(response.url), response.request
                name = url.hostname or ""
                if name != host and not name.endswith("." + host):
                    return
                if request.method != "GET" or response.status >= 400 or request.resource_type == "document":
                    self._write("network.log", f"{response.status} {request.method} {name}{url.path}")
            except Exception as e:      # a diagnostic must not break the run
                log.debug("network log: %s", e)
        self.session.context.on("response", on_response)
