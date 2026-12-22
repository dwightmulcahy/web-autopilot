"""Live sessions: one browser per session, owned by one thread, streamed to the web page and recorded as steps.

The page sees screenshots (CDP screencast) and sends mouse and keyboard input; nothing else of the browser is
exposed. The injected recorder reports actions; this module turns them into steps of the automation format.
"""
import base64
import logging
import queue
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from .automations import browser_config
from .core.browser import BrowserSession
from .core.errors import AutopilotError
from .core.find import page_text
from .engine import schema
from .settings import Settings

log = logging.getLogger(__name__)
NAMED_KEYS = {"Enter", "Tab", "Escape", "Backspace", "Delete", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight",
              "PageDown", "PageUp", "Home", "End", "Space", " "}
MODIFIERS = {"Shift", "Control", "Alt", "Meta"}
IDLE_LIMIT = 15 * 60
RECORDER_JS = (resources.files("web_autopilot.web") / "static" / "recorder.js").read_text(encoding="utf-8")


@dataclass
class Draft:
    """What is being recorded."""
    name: str
    start_url: str
    allowed_domains: list[str]
    uuid: str = field(default_factory=lambda: __import__("uuid").uuid4().hex)

    def automation(self, steps: list[dict], variables: list[dict]) -> schema.Automation:
        return schema.parse({"uuid": self.uuid, "name": self.name, "start_url": self.start_url,
                             "allowed_domains": self.allowed_domains, "variables": variables, "steps": steps})

    def allows(self, url: str) -> bool:
        probe = schema.Automation.model_construct(allowed_domains=self.allowed_domains)
        return schema.Automation.allows(probe, url)


def variable_name(hint: str) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", hint.lower()).strip("_")[:40] or "secret"
    return name if re.match(r"[a-z_]", name) else f"s_{name}"[:40]


class Recording:
    """Turns recorder events into steps. Separate from the browser so it can be tested on its own."""

    def __init__(self, draft: Draft):
        self.draft = draft
        self.steps: list[dict] = []
        self.variables: list[dict] = []
        self.notices: deque[str] = deque(maxlen=20)
        self.version = 0
        self._last_action_at = 0.0
        self.extract_next = False

    def _add(self, step: dict) -> None:
        self.steps.append(step)
        self.version += 1

    def notice(self, text: str) -> None:
        self.notices.append(text)
        self.version += 1

    def event(self, event: Any, frame_url: str | None, now: float) -> None:
        """One event from the injected recorder (page-supplied data: checked, never trusted)."""
        if not isinstance(event, dict) or event.get("type") not in ("click", "fill", "select", "check", "press"):
            return
        try:
            target = schema.Target.model_validate({**event.get("target", {}),
                                                   "frame": _frame_prefix(frame_url) if frame_url else None})
        except Exception:
            self.notice("An action couldn't be recorded: the element has no usable locator.")
            return
        t = target.model_dump(mode="json", exclude_none=True)
        kind = event["type"]
        if kind == "fill":
            if event.get("secret"):
                name = variable_name(str(event.get("hint") or "secret"))
                if name not in {v["name"] for v in self.variables}:
                    self.variables.append({"name": name, "kind": "secret"})
                step = {"type": "fill", "target": t, "value": "{{ " + name + " }}", "secret": True}
                self.notice(f"Secret field recorded as variable '{name}': runs will ask for it, it isn't stored.")
            else:
                step = {"type": "fill", "target": t, "value": str(event.get("value", ""))[:2000]}
            last = self.steps[-1] if self.steps else None
            if last and last["type"] == "fill" and last["target"] == t:      # same field again: keep the latest
                self.steps[-1] = step
                self.version += 1
                return
        elif kind == "select":
            step = {"type": "select", "target": t, "value": str(event.get("value", ""))[:300]}
        elif kind == "check":
            step = {"type": "check", "target": t, "checked": bool(event.get("checked"))}
        elif kind == "press":
            step = {"type": "press", "key": "Enter", "target": t}
            if event.get("inForm"):
                self.notice("Enter in a form may submit it: runs will ask for approval.")
        elif self.extract_next:
            step = self._extract_step(t)
        else:
            step = {"type": "click", "target": t}
            if event.get("submit"):
                self.notice("This click submits a form: runs will ask for approval.")
        self._add(step)
        if kind in ("click", "press"):
            self._last_action_at = now

    def _extract_step(self, target: dict) -> dict:
        """The element just clicked becomes a value to read, with a type guessed from its text."""
        self.extract_next = False
        text = (target.get("fingerprint") or {}).get("text") or ""
        taken = {s["name"] for s in self.steps if s["type"] == "extract"}
        name = re.sub(r"[^a-z0-9]+", "_", text[:30].lower()).strip("_") or "value"
        name, n = (f"v_{name}" if name[0].isdigit() else name)[:36], 2
        base = name
        while name in taken:
            name = f"{base[:36]}_{n}"
            n += 1
        if re.search(r"[$€£¥₡]|\b[A-Z]{3}\b", text) and re.search(r"\d", text):
            kind = "money"
        elif re.fullmatch(r"[\d.,\s%-]+", text or "x"):
            kind = "number"
        else:
            kind = "text"
        self.notice(f"Reading this element as {name} ({kind}). Change the type in the editor if needed.")
        return {"type": "extract", "name": name, "mode": "field", "target": target,
                "fields": [{"name": "value", "type": kind}]}

    def navigated(self, url: str, now: float) -> None:
        """The top page moved. Right after a click or Enter, add a wait for the new address."""
        if now - self._last_action_at > 3 or not self.steps:
            return
        path = urlsplit(url).path
        if path and path != "/" and self.steps[-1].get("type") != "wait_for":
            self._add({"type": "wait_for", "url_contains": path[:300], "label": "wait for the next page"})
        self._last_action_at = 0

    def goto(self, url: str) -> None:
        self._add({"type": "goto", "url": url})

    def assert_text(self, text: str) -> None:
        self._add({"type": "assert", "text_contains": text[:300]})

    def wait_text(self, text: str) -> None:
        self._add({"type": "wait_for", "text": text[:300]})

    def undo(self) -> None:
        if self.steps:
            self.steps.pop()
            self.version += 1

    def toggle_effect(self) -> None:
        for step in reversed(self.steps):
            if step["type"] in ("click", "check", "press"):
                step["effect"] = not step.get("effect", False)
                self.version += 1
                return

    def mark_secret(self) -> None:
        """The last fill held a secret the page didn't mark: forget its value, use a secret variable."""
        for step in reversed(self.steps):
            if step["type"] == "fill" and not step.get("secret"):
                name = variable_name("secret_" + str(len(self.variables) + 1))
                self.variables.append({"name": name, "kind": "secret"})
                step.update(value="{{ " + name + " }}", secret=True)
                self.version += 1
                return

    def summary(self) -> list[str]:
        return [describe(step) for step in self.steps]

    def build(self) -> schema.Automation:
        if not self.steps:
            raise ValueError("Nothing was recorded yet.")
        return self.draft.automation(self.steps, self.variables)


def describe(step: dict) -> str:
    target = step.get("target") or {}
    first = (target.get("candidates") or [{}])[0]
    what = first.get("name") or first.get("value") or ""
    what = re.sub(r"^\^|\$$", "", what).replace("\\", "")[:60]
    kind = step["type"]
    if kind == "fill":
        return f"fill {what!r} with " + ("a secret" if step.get("secret") else repr(step["value"][:40]))
    if kind == "goto":
        return f"go to {step['url']}"
    if kind == "extract":
        return f"read {step['name']} ({step.get('mode', 'field')}" + (f" from {what!r}" if what else "") + ")"
    if kind in ("assert", "wait_for"):
        detail = step.get("text_contains") or step.get("text") or step.get("url_contains")
        return f"{'check' if kind == 'assert' else 'wait'} for {detail!r}"
    extra = " (changes something: needs approval)" if step.get("effect") else ""
    if kind == "select":
        return f"choose {step['value']!r} in {what!r}"
    if kind == "check":
        return f"{'tick' if step['checked'] else 'untick'} {what!r}{extra}"
    if kind == "press":
        return f"press {step['key']} in {what!r}{extra}"
    return f"click {what!r}{extra}"


def _frame_prefix(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


class LiveSession:
    """A browser owned by one thread. Other threads only call send(), snapshot(), frame() and close()."""

    def __init__(self, settings: Settings, draft: Draft, user_id: int,
                 session_factory: Callable[..., BrowserSession] = BrowserSession):
        self.id = secrets.token_urlsafe(16)
        self.settings, self.draft, self.user_id = settings, draft, user_id
        self.recording = Recording(draft)
        self.state, self.error = "starting", ""
        self._factory = session_factory
        self._commands: queue.Queue[dict] = queue.Queue(maxsize=200)
        # re-entrant: the owner thread can get a frame event while it holds the lock
        self._lock = threading.RLock()
        self._frame: tuple[int, str, dict] | None = None
        self._closed = threading.Event()
        self._acks: list[int] = []
        self.last_activity = time.monotonic()
        self.controller: object | None = None     # the viewer currently allowed to send input
        self._thread = threading.Thread(target=self._own, name=f"live-{self.id[:6]}", daemon=True)

    def start(self) -> "LiveSession":
        self._thread.start()
        return self

    def close(self, wait: float = 10) -> None:
        self._closed.set()
        if threading.current_thread() is not self._thread:
            self._thread.join(wait)

    @property
    def closed(self) -> bool:
        return self._closed.is_set() and not self._thread.is_alive()

    def send(self, command: dict) -> bool:
        """Queue a command from the viewer. Returns False if it was refused or the queue is full."""
        if not isinstance(command, dict) or not isinstance(command.get("t"), str):
            return False
        self.last_activity = time.monotonic()
        try:
            self._commands.put_nowait(command)
            return True
        except queue.Full:
            return False

    def flush(self, timeout: float = 5) -> bool:
        """Have the page record typing still pending in a focused field (before saving). Returns whether it
        finished in time."""
        done = threading.Event()
        if not self.send({"t": "flush", "done": done}):
            return False
        return done.wait(timeout)

    def frame(self) -> tuple[int, str, dict] | None:
        with self._lock:
            return self._frame

    def snapshot(self) -> dict:
        with self._lock:
            r = self.recording
            return {"state": self.state, "error": self.error, "version": r.version, "steps": r.summary(),
                    "notices": list(r.notices)}

    # ---------- owner thread ----------
    def _own(self) -> None:
        draft = self.draft
        try:
            probe = schema.parse({"uuid": draft.uuid, "name": draft.name, "start_url": draft.start_url,
                                  "allowed_domains": draft.allowed_domains,
                                  "steps": [{"type": "pause", "seconds": 1}]})
            with self._factory(browser_config(self.settings, probe)) as s:
                self.s = s
                s.context.add_init_script(script=RECORDER_JS)
                s.context.expose_binding("__waRecord", self._on_record)
                s.context.on("page", self._on_page)
                self._watch(s.page)
                s.open(draft.start_url)
                self._screencast(s.page)
                with self._lock:
                    self.state = "live"
                while not self._closed.is_set():
                    self._pump()
                    if time.monotonic() - self.last_activity > IDLE_LIMIT:
                        with self._lock:
                            self.recording.notice("Closed after 15 minutes without activity.")
                        break
        except (AutopilotError, PlaywrightError, OSError, ValueError) as e:
            log.warning("Live session %s: %s", self.id[:6], e)
            with self._lock:
                self.error = (str(e).splitlines() or [e.__class__.__name__])[0][:300]
        finally:
            with self._lock:
                self.state = "closed"
            self._closed.set()

    def _pump(self) -> None:
        for session_id in self._take_acks():
            try:
                self._cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
            except PlaywrightError:
                pass
        try:
            command = self._commands.get(timeout=0.02)
        except queue.Empty:
            self.page.wait_for_timeout(20)       # lets Playwright deliver events
            return
        try:
            self._do(command)
        except (PlaywrightError, AutopilotError) as e:
            with self._lock:
                self.recording.notice(f"That didn't work: {(str(e).splitlines() or ['error'])[0][:200]}")

    def _take_acks(self) -> list[int]:
        with self._lock:
            acks, self._acks = self._acks, []
        return acks

    def _screencast(self, page) -> None:
        self.page = page
        self._cdp = page.context.new_cdp_session(page)
        self._cdp.on("Page.screencastFrame", self._on_frame)
        w, h = self.s.config.window
        self._cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 60, "maxWidth": w, "maxHeight": h,
                                                "everyNthFrame": 1})

    def _on_frame(self, params: dict) -> None:
        meta = params.get("metadata", {})
        with self._lock:
            seq = (self._frame[0] + 1) if self._frame else 1
            self._frame = (seq, params["data"], {"w": meta.get("deviceWidth"), "h": meta.get("deviceHeight")})
            self._acks.append(params["sessionId"])

    def _watch(self, page) -> None:
        page.on("framenavigated", lambda frame: self._on_navigated(page, frame))

    def _on_page(self, page) -> None:
        """A popup or new tab: follow it; when it closes, go back to the previous page."""
        self._watch(page)
        previous = self.page

        def back(_):
            if self.page is page and not previous.is_closed():
                self._switch(previous)
        page.on("close", back)
        self._switch(page)

    def _switch(self, page) -> None:
        try:
            self._cdp.send("Page.stopScreencast")
            self._cdp.detach()
        except PlaywrightError:
            pass
        self._screencast(page)

    def _on_navigated(self, page, frame) -> None:
        if frame != page.main_frame or page is not getattr(self, "page", page):
            return
        url = frame.url
        with self._lock:
            if url.startswith("http") and not self.draft.allows(url):
                self.recording.notice(f"{urlsplit(url).hostname} isn't in the allowed domains: going back.")
                self._commands.put_nowait({"t": "back"})
                return
            self.recording.navigated(url, time.monotonic())

    def _on_record(self, source: dict, event: Any) -> None:
        frame = source.get("frame")
        page = source.get("page")
        frame_url = frame.url if frame is not None and page is not None and frame != page.main_frame else None
        with self._lock:
            self.recording.event(event, frame_url, time.monotonic())

    def _flush_page(self) -> None:
        """Ask the recorder in every frame to send the field still being typed in."""
        for frame in self.page.frames:
            try:
                frame.evaluate("() => window.__waRecorder && window.__waRecorder.flush()")
            except PlaywrightError:
                continue
        self.page.wait_for_timeout(50)          # let the binding calls arrive

    def _do(self, c: dict) -> None:
        page, kind = self.page, c["t"]
        if kind in ("flush", "goto", "assert_text", "wait_text", "undo", "effect", "secret", "extract_next"):
            self._flush_page()
        if kind == "flush":
            done = c.get("done")
            if isinstance(done, threading.Event):
                done.set()
            return
        if kind == "mouse":
            x, y = _number(c.get("x")), _number(c.get("y"))
            button = c.get("button") if c.get("button") in ("left", "right", "middle") else "left"
            page.mouse.move(x, y)
            if c.get("kind") == "down":
                page.mouse.down(button=button)
            elif c.get("kind") == "up":
                page.mouse.up(button=button)
        elif kind == "wheel":
            page.mouse.wheel(_number(c.get("dx"), 2000), _number(c.get("dy"), 2000))
        elif kind == "key":
            key = str(c.get("key", ""))
            mods = [m for m in c.get("mods", []) if m in MODIFIERS] if isinstance(c.get("mods"), list) else []
            if key not in NAMED_KEYS and len(key) != 1:
                return
            if len(key) == 1 and key != " " and not (set(mods) - {"Shift"}):
                page.keyboard.type(key)
            else:
                page.keyboard.press("+".join([*mods, "Space" if key == " " else key]))
        elif kind == "text":
            page.keyboard.insert_text(str(c.get("text", ""))[:500])
        elif kind == "goto":
            url = str(c.get("url", ""))[:2000]
            if not self.draft.allows(url):
                with self._lock:
                    self.recording.notice("That address isn't in the allowed domains.")
                return
            self.s.open(url)
            with self._lock:
                self.recording.goto(url)
        elif kind == "back":
            page.go_back(wait_until="domcontentloaded")
        elif kind in ("assert_text", "wait_text"):
            text = str(c.get("text", "")).strip()[:300]
            if not text:
                return
            shown = page_text(page).lower() if kind == "assert_text" else ""     # outside the lock
            with self._lock:
                if kind == "wait_text":
                    self.recording.wait_text(text)
                elif text.lower() in shown:
                    self.recording.assert_text(text)
                else:
                    self.recording.notice(f"{text!r} isn't on the page now, so it can't be checked.")
        elif kind == "extract_next":
            with self._lock:
                self.recording.extract_next = True
                self.recording.notice("Click the value to read.")
        elif kind in ("undo", "effect", "secret"):
            with self._lock:
                {"undo": self.recording.undo, "effect": self.recording.toggle_effect,
                 "secret": self.recording.mark_secret}[kind]()


def _number(value: Any, limit: float = 10000) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(-limit, min(limit, n))


def frame_message(frame: tuple[int, str, dict]) -> dict:
    seq, data, meta = frame
    return {"t": "frame", "seq": seq, "data": data, **meta}


def decode_frame(data: str) -> bytes:
    return base64.b64decode(data)


class LiveSessions:
    """The app's live sessions: at most `limit` at a time, each tied to the user who started it."""

    def __init__(self, limit: int = 1):
        self.limit = limit
        self._sessions: dict[str, LiveSession] = {}
        self._lock = threading.Lock()

    def reap(self) -> None:
        with self._lock:
            for sid in [k for k, v in self._sessions.items() if v.closed]:
                del self._sessions[sid]

    def add(self, session: LiveSession) -> LiveSession:
        self.reap()
        with self._lock:
            if len(self._sessions) >= self.limit:
                raise RuntimeError("Another recording is open. Finish or discard it first.")
            self._sessions[session.id] = session
        return session.start()

    def get(self, sid: str, user_id: int) -> LiveSession | None:
        with self._lock:
            s = self._sessions.get(sid)
        return s if s is not None and s.user_id == user_id else None

    def active_for(self, user_id: int) -> LiveSession | None:
        self.reap()
        with self._lock:
            return next((s for s in self._sessions.values() if s.user_id == user_id and not s.closed), None)

    def discard(self, sid: str) -> None:
        with self._lock:
            s = self._sessions.pop(sid, None)
        if s:
            s.close()

    def close_all(self) -> None:
        with self._lock:
            sessions, self._sessions = list(self._sessions.values()), {}
        for s in sessions:
            s.close()
