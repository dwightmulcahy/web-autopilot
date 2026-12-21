"""A browser session: persistent profile, real window (Xvfb on servers), human-like input, screenshots."""
import hashlib
import json
import logging
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from . import protection
from .egress import EgressPolicy, EgressProxy
from .errors import Blocked, PageBudgetExceeded, SandboxUnavailable
from .human import Human, persona
from .lock import RunLock
from .pacing import daily_budget, step_pause
from .state import StateStore

log = logging.getLogger(__name__)

CHALLENGE_TEXT = re.compile(
    r"the requested url was rejected|access denied|request (?:was )?(?:unsuccessful|blocked|rejected)|"
    r"pardon our interruption|verify (?:that )?you(?:'re| are) (?:a )?human|are you a robot|"
    r"unusual (?:traffic|activity)|too many requests|you have been blocked", re.I)
# Browser defaults that change nothing a page can see: no first-run and default-browser prompts, no OS keyring.
DEFAULT_ARGS = ["--no-first-run", "--no-default-browser-check", "--password-store=basic",
                "--disk-cache-size=67108864"]
# Draw through ANGLE on Vulkan, so WebGL uses the machine's real GPU (works under Xvfb with Mesa drivers).
GPU_ARGS = ["--ignore-gpu-blocklist", "--enable-gpu-rasterization", "--use-angle=vulkan",
            "--enable-features=Vulkan,DefaultANGLEVulkan,VulkanFromANGLE"]
# Playwright's defaults that real Chrome doesn't use; restore_chrome_defaults=True drops them so popups,
# back/forward cache, colour management and component extensions behave as in a normal install.
# --enable-automation always stays.
PLAYWRIGHT_DEFAULTS = ["--disable-component-extensions-with-background-pages", "--disable-popup-blocking",
                       "--disable-back-forward-cache", "--force-color-profile=srgb"]
TASKBAR = 40    # default room below the window on the virtual screen


def gpu_problem(device):
    """Why the GPU can't be used, or None."""
    if not os.path.exists(device):
        return f"{device} doesn't exist (Docker: devices: [/dev/dri:/dev/dri])"
    if not os.access(device, os.R_OK | os.W_OK):
        return f"{device} isn't readable and writable by uid {os.getuid()}"
    return None


@dataclass
class BrowserConfig:
    data_dir: Path = Path("data")
    profile: str | None = None          # keeps cookies and logins between runs; None = throwaway
    headless: bool = False              # False on a server without a display starts Xvfb
    channel: str | None = None          # "chrome" = installed Google Chrome; None = Playwright's Chromium
    channel_fallback: bool = True       # use Playwright's Chromium if `channel` doesn't start
    executable_path: str | None = None
    window: tuple[int, int] = (1366, 768)
    screen: tuple[int, int] | None = None   # virtual display (Xvfb); default: window plus a taskbar's height
    window_position: tuple[int, int] = (0, 0)
    lang: str = "en-US"
    gpu: bool = False                       # use the real GPU through gpu_device
    gpu_device: str = "/dev/dri/renderD128"
    max_pages_per_day: int | tuple[int, int] | None = None  # open() calls per profile per day; (lo, hi) = varies by day
    min_page_interval: float | tuple[float, float] = 0.0    # seconds between open() calls; (lo, hi) = step_pause
    restore_chrome_defaults: bool = False
    # Chromium's own sandbox around page renderers. Needs a non-root user with user namespaces.
    sandbox: bool = True
    verify_sandbox: bool = False            # check chrome://sandbox at start; raise if not adequately sandboxed
    # Where the browser may connect; None turns the guard off. Default: any public host over https.
    egress: EgressPolicy | None = field(default_factory=EgressPolicy)
    # Added to the defaults, after them. A list, or one string split like a shell command line
    # (e.g. from an environment variable).
    extra_args: list[str] | str = field(default_factory=list)                 # added to DEFAULT_ARGS
    extra_gpu_args: list[str] | str = field(default_factory=list)             # added to GPU_ARGS when gpu is used
    extra_ignore_default_args: list[str] | str = field(default_factory=list)  # added to PLAYWRIGHT_DEFAULTS
    timezone: str | None = None
    timeout: float = 30.0               # seconds, for every page action
    cookies: list = field(default_factory=list, repr=False)     # from parse_cookies()
    launch_options: dict = field(default_factory=dict)      # extra launch_persistent_context arguments

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)
        for name in ("extra_args", "extra_gpu_args", "extra_ignore_default_args"):
            value = getattr(self, name)
            setattr(self, name, shlex.split(value) if isinstance(value, str) else list(value))
        if self.profile is not None and not re.fullmatch(r"[\w-][\w.-]*", self.profile):
            raise ValueError("profile may only contain letters, digits, '.', '_' and '-'")
        (x, y), (w, h) = self.window_position, self.window
        sw, sh = self.screen or (x + w, y + h + TASKBAR)
        self.screen = (int(sw), int(sh))
        if self.screen[0] < x + w or self.screen[1] < y + h:
            raise ValueError(f"a {w}x{h} window at {x},{y} doesn't fit on a {self.screen[0]}x{self.screen[1]} screen")


class BrowserSession:
    """`with BrowserSession(config) as s:` gives s.page (Playwright) and s.human (mouse/keyboard).
    Playwright's sync API belongs to one thread: use a session only in the thread that opened it."""

    def __init__(self, config=None, sleep=time.sleep):
        self.config = config or BrowserConfig()
        self._sleep = sleep
        # page, human and context exist only while the session is open
        self.page: Page = cast(Page, None)
        self.human: Human = cast(Human, None)
        self.context: BrowserContext = cast(BrowserContext, None)
        self._pw: Playwright | None = None
        self._xvfb: subprocess.Popen[bytes] | None = None
        self._lock: RunLock | None = None
        self._tmp: Path | None = None
        self._headers, self._last_open = {}, None
        self.egress: EgressProxy | None = None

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
            self._xvfb, env["DISPLAY"] = start_xvfb(c.screen)
        if c.sandbox and hasattr(os, "geteuid") and os.geteuid() == 0:
            raise SandboxUnavailable("Chromium's sandbox can't run as root: run as a normal user, "
                                     "or set sandbox=False (pages then run unconfined)")
        options = self._options(env)
        if c.egress is not None:
            self.egress = EgressProxy(c.egress).start()
            # Playwright also sends loopback through the proxy (<-loopback>); WebRTC UDP would bypass it.
            options["proxy"] = {"server": self.egress.url}
            options["args"] = [*options["args"], "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
        self._pw = sync_playwright().start()
        self._profile_dir = profile_dir.resolve()
        self.context = self._launch(str(profile_dir), options)
        self.context.on("request", self._note_request)
        self.context.set_default_timeout(c.timeout * 1000)
        self._import_cookies()
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        if c.sandbox and c.verify_sandbox:
            status = self.sandbox_status()
            if not status["sandboxed"]:
                raise SandboxUnavailable(f"Chromium isn't adequately sandboxed: {status['details']}")
        self.human = Human(self.page, sleep=self._sleep, persona=persona(c.profile))

    def _options(self, env):
        c = self.config
        args = [*DEFAULT_ARGS, *c.extra_args, f"--lang={c.lang}", f"--window-size={c.window[0]},{c.window[1]}",
                f"--window-position={c.window_position[0]},{c.window_position[1]}"]
        if c.gpu:
            problem = gpu_problem(c.gpu_device)
            if problem:
                log.warning("GPU not used: %s", problem)
            else:
                args += [*GPU_ARGS, *c.extra_gpu_args]
        options = {"headless": c.headless, "no_viewport": True, "env": env, "chromium_sandbox": c.sandbox,
                   **c.launch_options}
        options["args"] = [*args, *c.launch_options.get("args", [])]
        ignore = c.launch_options.get("ignore_default_args", [])
        if ignore is not True:          # True = Playwright adds none of its defaults
            ignore = [*(PLAYWRIGHT_DEFAULTS if c.restore_chrome_defaults else []), *c.extra_ignore_default_args,
                      *ignore]
        if ignore:
            options["ignore_default_args"] = ignore
        for key, value in (("channel", c.channel), ("executable_path", c.executable_path),
                           ("timezone_id", c.timezone)):
            if value:
                options[key] = value
        return options

    def sandbox_status(self):
        """{"sandboxed": bool, "details": {...}}. On Linux, from the renderer processes themselves: each must be
        under a seccomp filter and in its own PID namespace. Elsewhere, Chromium's chrome://sandbox page."""
        page = self.context.new_page()
        try:
            page.set_content("<p>sandbox check</p>")
            if sys.platform.startswith("linux"):
                return linux_renderer_sandbox(self._profile_dir)
            page.goto("chrome://sandbox")
            text = page.locator("body").inner_text(timeout=5000)
        finally:
            page.close()
        details = dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)
        return {"sandboxed": "You are adequately sandboxed" in text, "details": details}

    def _note_request(self, request):
        try:
            labels = {protection.header_label(name) for name in request.headers} - {None}
            if labels:
                self._headers.setdefault(urlsplit(request.url).hostname or "", set()).update(labels)
        except Exception as e:      # informational: never break the page
            log.debug("request headers: %s", e)

    def protection_signals(self, domain=None):
        """{vendor: [names]} for bot-protection products recognisable from this browser's cookies and request
        headers for `domain` (default: the current page's, without www.). Names only."""
        def ours(host):
            host = host.lstrip(".").lower()
            return host == domain or host.endswith("." + domain)
        domain = domain or (urlsplit(self.page.url).hostname or "").removeprefix("www.")
        if not domain:
            return {}
        try:
            names = {c["name"] for c in self.context.cookies() if ours(c.get("domain", ""))}
        except PlaywrightError:
            names = set()
        headers = {label for host, labels in self._headers.items() if ours(host) for label in labels}
        return protection.identify(names, headers)

    def _launch(self, profile_dir, options, attempts=3):
        pw = self._pw
        if pw is None:
            raise RuntimeError("Playwright isn't started")
        for attempt in range(1, attempts + 1):      # Chrome occasionally exits while starting
            try:
                return pw.chromium.launch_persistent_context(profile_dir, **options)
            except PlaywrightError as e:
                error, reason = e, str(e).splitlines()[0]
                if "No usable sandbox" in str(e):
                    raise SandboxUnavailable(
                        "Chromium found no usable sandbox. It needs unprivileged user namespaces: on Ubuntu 24.04 "
                        "set kernel.apparmor_restrict_unprivileged_userns=0; in Docker use the default seccomp "
                        "profile or one that allows clone/unshare. Or set sandbox=False.") from None
            if "is not found" in str(error) or "Executable doesn't exist" in str(error):
                break       # not installed: trying again won't help
            if attempt < attempts:
                log.warning("Browser didn't start (%s); retrying", reason)
                time.sleep(1.5 * attempt)
                if self._xvfb and self._xvfb.poll() is not None:
                    c = self.config
                    self._xvfb, options["env"]["DISPLAY"] = start_xvfb(c.screen)
        if not (options.get("channel") and self.config.channel_fallback
                and Path(pw.chromium.executable_path).exists()):
            raise error
        log.warning("%s unavailable (%s); using Playwright's Chromium", options["channel"], reason)
        return pw.chromium.launch_persistent_context(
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
        try:
            if self.context and self.page and self.page.url.startswith("http"):
                found = self.protection_signals()
                if found:
                    log.info("Bot protection seen on %s: %s", urlsplit(self.page.url).hostname,
                             protection.describe(found))
        except Exception as e:
            log.debug("protection signals: %s", e)
        for step in (self.context.close if self.context else None, self._pw.stop if self._pw else None):
            try:
                if step:
                    step()
            except Exception as e:      # a crashed browser must not stop the rest of the clean-up
                log.warning("Closing the browser: %s", str(e).splitlines()[0] if str(e) else e)
        if self.egress:
            self.egress.stop()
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
        self.context = cast(BrowserContext, None)
        self._pw = self._xvfb = self._lock = self._tmp = self.egress = None

    # ---------- pages ----------
    def open(self, url, where=None, look_around=False):
        """Go to `url`; raises Blocked on a challenge page and EgressDenied for a host the policy doesn't allow.
        look_around=True scrolls and reads a little."""
        if self.config.egress is not None:
            self.config.egress.check_url(url)
        self._pace()
        response = self.page.goto(url, wait_until="domcontentloaded")
        self.check_blocked(where or url.split("?")[0], response)
        if look_around:
            self.human.read()
        return response

    def _pace(self):
        c = self.config
        if c.max_pages_per_day:
            store, key, today = StateStore(c.data_dir / "page-budget.json"), c.profile or "-", date.today().isoformat()
            limit = c.max_pages_per_day
            limit = daily_budget(key, *limit) if isinstance(limit, tuple) else limit
            used = store.get(key, {})
            used = used.get("pages", 0) if used.get("day") == today else 0
            if used >= limit:
                raise PageBudgetExceeded(f"{key} has used its {limit} page loads for today")
            store.set(key, {"day": today, "pages": used + 1})
        if c.min_page_interval and self._last_open is not None:    # after the budget check: no wait for nothing
            interval = c.min_page_interval
            gap = step_pause(interval[0], interval[1], rng=self.human.rng) if isinstance(interval, tuple) else interval
            wait = gap - (time.monotonic() - self._last_open)
            if wait > 0:
                self._sleep(wait)
        self._last_open = time.monotonic()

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
            raise Blocked(where, reason, self.screenshot(f"blocked-{where}"), self.protection_signals())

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


def linux_renderer_sandbox(profile_dir, proc=Path("/proc")):
    """Check the renderer processes of the browser using this profile: seccomp mode 2 (filter) and a PID
    namespace not ours."""
    own_ns = os.readlink(proc / "self" / "ns" / "pid")
    parent, args = {}, {}
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text()
                parent[entry.name] = stat.rsplit(")", 1)[1].split()[1]
                args[entry.name] = (entry / "cmdline").read_bytes()
            except (OSError, IndexError):       # exited, or not ours to read
                continue
    # Chromium rewrites child processes' arguments into one space-separated string, so match substrings.
    marker = f"--user-data-dir={profile_dir}".encode()
    browsers = {pid for pid, a in args.items() if marker in a.replace(b"\0", b" ").split(b" ") and b"--type=" not in a}

    def ours(pid):
        for _ in range(16):
            pid = parent.get(pid)
            if pid is None or pid == "0":
                return False
            if pid in browsers:
                return True
        return False
    renderers = []
    for pid, a in args.items():
        if b"--type=renderer" in a.replace(b"\0", b" ").split(b" ") and ours(pid):
            try:
                seccomp = next((line.split(":")[1].strip() for line in (proc / pid / "status").read_text().splitlines()
                                if line.startswith("Seccomp:")), "?")
                renderers.append((seccomp, os.readlink(proc / pid / "ns" / "pid") != own_ns))
            except OSError:
                continue
    details = {"renderers": len(renderers), "seccomp filter": all(s == "2" for s, _ in renderers),
               "own PID namespace": all(ns for _, ns in renderers)}
    return {"sandboxed": bool(renderers) and details["seccomp filter"] and details["own PID namespace"],
            "details": details}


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
