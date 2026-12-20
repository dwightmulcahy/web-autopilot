"""A browser session: persistent profile, real window (Xvfb on servers), human-like input, screenshots."""
import hashlib
import json
import logging
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from .errors import Blocked
from .human import Human, persona
from .lock import RunLock

log = logging.getLogger(__name__)

CHALLENGE_TEXT = re.compile(
    r"the requested url was rejected|access denied|request (?:was )?(?:unsuccessful|blocked|rejected)|"
    r"pardon our interruption|verify (?:that )?you(?:'re| are) (?:a )?human|are you a robot|"
    r"unusual (?:traffic|activity)|too many requests|you have been blocked", re.I)


@dataclass
class BrowserConfig:
    data_dir: Path = Path("data")
    profile: str | None = None          # keeps cookies and logins between runs; None = throwaway
    headless: bool = False              # False on a server without a display starts Xvfb
    channel: str | None = None          # "chrome" = installed Google Chrome; None = Playwright's Chromium
    channel_fallback: bool = True       # use Playwright's Chromium if `channel` doesn't start
    executable_path: str | None = None
    window: tuple[int, int] = (1366, 768)
    timezone: str | None = None
    timeout: float = 30.0               # seconds, for every page action
    cookies: list = field(default_factory=list, repr=False)     # from parse_cookies()
    launch_options: dict = field(default_factory=dict)      # extra launch_persistent_context arguments

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)
        if self.profile is not None and not re.fullmatch(r"[\w-][\w.-]*", self.profile):
            raise ValueError("profile may only contain letters, digits, '.', '_' and '-'")


class BrowserSession:
    """`with BrowserSession(config) as s:` gives s.page (Playwright) and s.human (mouse/keyboard).
    Playwright's sync API belongs to one thread: use a session only in the thread that opened it."""

    def __init__(self, config=None, sleep=time.sleep):
        self.config = config or BrowserConfig()
        self._sleep = sleep
        self.page = self.human = self.context = None
        self._pw = self._xvfb = self._lock = self._tmp = None

    def __enter__(self):
        try:
            self._open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    def _open(self):
        c = self.config
        if c.profile is None:
            self._tmp = profile_dir = Path(tempfile.mkdtemp(prefix="autopilot-"))
        else:
            profiles = c.data_dir / "profiles"
            profile_dir = profiles / c.profile
            profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)      # holds login cookies
            self._lock = RunLock(profiles / f"{c.profile}.lock").acquire()
            # We own the profile, so these are leftovers of a killed browser or an old container.
            for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
                (profile_dir / name).unlink(missing_ok=True)
        env = dict(os.environ)
        if not c.headless and sys.platform.startswith("linux") and not env.get("DISPLAY"):
            self._xvfb, env["DISPLAY"] = start_xvfb((c.window[0] + 100, c.window[1] + 100))
        options = {"headless": c.headless, "no_viewport": True, "env": env, **c.launch_options}
        options["args"] = [f"--window-size={c.window[0]},{c.window[1]}", *c.launch_options.get("args", [])]
        for key, value in (("channel", c.channel), ("executable_path", c.executable_path),
                           ("timezone_id", c.timezone)):
            if value:
                options[key] = value
        self._pw = sync_playwright().start()
        self.context = self._launch(str(profile_dir), options)
        self.context.set_default_timeout(c.timeout * 1000)
        self._import_cookies()
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.human = Human(self.page, sleep=self._sleep, persona=persona(c.profile))

    def _launch(self, profile_dir, options, attempts=3):
        for attempt in range(1, attempts + 1):      # Chrome occasionally exits while starting
            try:
                return self._pw.chromium.launch_persistent_context(profile_dir, **options)
            except PlaywrightError as e:
                error, reason = e, str(e).splitlines()[0]
            if "is not found" in str(error) or "Executable doesn't exist" in str(error):
                break       # not installed: trying again won't help
            if attempt < attempts:
                log.warning("Browser didn't start (%s); retrying", reason)
                time.sleep(1.5 * attempt)
                if self._xvfb and self._xvfb.poll() is not None:
                    c = self.config
                    self._xvfb, options["env"]["DISPLAY"] = start_xvfb((c.window[0] + 100, c.window[1] + 100))
        if not (options.get("channel") and self.config.channel_fallback
                and Path(self._pw.chromium.executable_path).exists()):
            raise error
        log.warning("%s unavailable (%s); using Playwright's Chromium", options["channel"], reason)
        return self._pw.chromium.launch_persistent_context(
            profile_dir, **{k: v for k, v in options.items() if k != "channel"})

    def _import_cookies(self):
        """Add config.cookies, once per distinct import: afterwards the profile's own are newer."""
        c = self.config
        if not c.cookies:
            return
        digest = hashlib.sha256(json.dumps(c.cookies, sort_keys=True).encode()).hexdigest()
        mark = c.data_dir / "profiles" / f"{c.profile}.imported" if c.profile else None
        if mark and mark.exists() and mark.read_text() == digest:
            return
        self.context.add_cookies(c.cookies)
        if mark:
            mark.write_text(digest)

    def close(self):
        for step in (lambda: self.context and self.context.close(), lambda: self._pw and self._pw.stop()):
            try:
                step()
            except Exception as e:      # a crashed browser must not stop the rest of the clean-up
                log.warning("Closing the browser: %s", str(e).splitlines()[0] if str(e) else e)
        if self._xvfb:
            self._xvfb.terminate()
            try:
                self._xvfb.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._xvfb.kill()
                self._xvfb.wait()
        if self._lock:
            self._lock.release()
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
        self.context = self._pw = self._xvfb = self._lock = self._tmp = None

    # ---------- pages ----------
    def open(self, url, where=None, look_around=False):
        """Go to `url`; raises Blocked on a challenge page. look_around=True scrolls and reads a little."""
        response = self.page.goto(url, wait_until="domcontentloaded")
        self.check_blocked(where or url.split("?")[0], response)
        if look_around:
            self.human.read()
        return response

    def blocked_reason(self, response=None):
        if response is not None and response.status in (403, 429):
            return f"HTTP {response.status}"
        try:
            shown = self.page.evaluate(
                "() => document.title + ' ' + (document.body ? document.body.innerText.slice(0, 4000) : '')")
        except PlaywrightError:     # navigating
            return None
        hit = CHALLENGE_TEXT.search(shown)
        return f'page says "{hit.group(0)}"' if hit else None

    def check_blocked(self, where, response=None):
        """Raise Blocked if the current page is a challenge or block page."""
        reason = self.blocked_reason(response)
        if reason:
            raise Blocked(where, reason, self.screenshot(f"blocked-{where}"))

    def screenshot(self, tag):
        """Save what the window shows to data_dir/shots/<date>/. Returns the path, or None if it failed."""
        return self.save_screenshot(self._file("shots", tag, "png"))

    def _file(self, folder, tag, suffix):
        now = datetime.now()
        name = f"{now:%H%M%S-%f}-{re.sub(r'[^A-Za-z0-9_-]+', '-', tag)[:60]}.{suffix}"
        return self.config.data_dir / folder / f"{now:%Y-%m-%d}" / name

    def save_html(self, tag):
        """Save the page's HTML to data_dir/pages/<date>/. Returns the path, or None if it failed."""
        path = self._file("pages", tag, "html")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.page.content(), encoding="utf-8")
            return path
        except (PlaywrightError, OSError) as e:
            log.warning("Saving page %s failed: %s", tag, str(e).splitlines()[0])
            return None

    def save_screenshot(self, path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(path), timeout=10_000)
            return path
        except (PlaywrightError, OSError) as e:
            log.warning("Screenshot %s failed: %s", path.name, str(e).splitlines()[0])
            return None


def start_xvfb(size, timeout=10, attempts=3):
    """Start a private virtual display. Returns (process, ':N'). Retries, because a display number that
    another Xvfb is still releasing can be picked."""
    if not shutil.which("Xvfb"):
        raise RuntimeError("no display: install Xvfb or use headless=True")
    for attempt in range(1, attempts + 1):
        r, w = os.pipe()
        try:
            proc = subprocess.Popen(
                ["Xvfb", "-displayfd", str(w), "-screen", "0", f"{size[0]}x{size[1]}x24", "-nolisten", "tcp"],
                pass_fds=(w,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            os.close(w)
        try:
            ready = select.select([r], [], [], timeout)[0]
            number = os.read(r, 32).decode().strip() if ready else ""
        finally:
            os.close(r)
        if number.isdigit() and proc.poll() is None:
            return proc, f":{number}"
        proc.kill()
        proc.wait()
        if attempt < attempts:
            time.sleep(0.5 * attempt)
    raise RuntimeError("Xvfb did not start")
