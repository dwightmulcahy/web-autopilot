"""Failure and fallback paths of BrowserSession, Xvfb start-up and the renderer sandbox check."""
import dataclasses
import subprocess

import pytest
from playwright.sync_api import Error as PlaywrightError

from web_autopilot.core import BrowserConfig, BrowserSession, SandboxUnavailable
from web_autopilot.core import browser
from web_autopilot.core.browser import gpu_problem, linux_renderer_sandbox, start_xvfb


def test_gpu_device_permissions(tmp_path, monkeypatch):
    device = tmp_path / "renderD128"
    device.write_text("")
    monkeypatch.setattr(browser.os, "access", lambda path, mode: False)
    assert "readable and writable" in gpu_problem(str(device))


def test_profile_names_are_checked():
    with pytest.raises(ValueError, match="profile"):
        BrowserConfig(profile="../escape")


def test_throwaway_profile_is_deleted(config):
    s = BrowserSession(dataclasses.replace(config, profile=None))
    with s:
        tmp = s._tmp
        assert tmp.exists()
    assert not tmp.exists()


def test_failed_sandbox_check_stops_the_session(config, monkeypatch):
    monkeypatch.setattr(browser.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(BrowserSession, "sandbox_status", lambda self: {"sandboxed": False, "details": {"x": 1}})
    config = dataclasses.replace(config, sandbox=True, verify_sandbox=True, launch_options={"chromium_sandbox": False})
    with pytest.raises(SandboxUnavailable, match="adequately"):
        BrowserSession(config).__enter__()


class FakePage:
    def __init__(self, text="", fail=False):
        self.text, self.fail, self.closed, self.url = text, fail, False, "https://www.example.com/"

    def set_content(self, html):
        pass

    def goto(self, url):
        self.visited = url

    def locator(self, selector):
        return self

    def inner_text(self, timeout=None):
        return self.text

    def close(self):
        self.closed = True

    def evaluate(self, js):
        raise PlaywrightError("navigating")

    def screenshot(self, **kw):
        raise PlaywrightError("closed")

    def content(self):
        raise PlaywrightError("closed")


class FakeContext:
    def __init__(self, page=None, cookies_fail=False, close_fail=False):
        self.page, self.cookies_fail, self.close_fail = page, cookies_fail, close_fail

    def new_page(self):
        return self.page

    def cookies(self):
        if self.cookies_fail:
            raise PlaywrightError("gone")
        return []

    def close(self):
        if self.close_fail:
            raise PlaywrightError("Target closed\nmore")


def test_sandbox_report_elsewhere_comes_from_chromium(config, monkeypatch):
    monkeypatch.setattr(browser.sys, "platform", "darwin")
    page = FakePage("Sandbox Status\nSeccomp-BPF sandbox\tYes\nYou are adequately sandboxed.")
    s = BrowserSession(config)
    s.context = FakeContext(page)
    assert s.sandbox_status() == {"sandboxed": True, "details": {"Seccomp-BPF sandbox": "Yes"}}
    assert page.visited == "chrome://sandbox" and page.closed


def test_informational_parts_never_raise(config):
    s = BrowserSession(config)
    s._note_request(object())               # no headers attribute
    s.page = FakePage()
    s.page.url = "about:blank"
    s.context = FakeContext(cookies_fail=True)
    assert s.protection_signals() == {}
    assert s.protection_signals("example.com") == {}
    assert s.blocked_reason() is None       # page is navigating


def test_launch_needs_playwright(config):
    with pytest.raises(RuntimeError, match="isn't started"):
        BrowserSession(config)._launch("p", {})


def test_a_dead_virtual_display_is_restarted_between_attempts(config, monkeypatch):
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    monkeypatch.setattr(browser, "start_xvfb", lambda size: ("new-xvfb", ":9"))
    calls = []

    class Chromium:
        executable_path = "/none"

        def launch_persistent_context(self, profile, **options):
            calls.append(options["env"]["DISPLAY"])
            if len(calls) == 1:
                raise PlaywrightError("crashed")
            return "context"

    s = BrowserSession(config)
    s._pw = type("Pw", (), {"chromium": Chromium()})
    s._xvfb = type("Dead", (), {"poll": lambda self: 1})()
    assert s._launch("p", {"env": {"DISPLAY": ":1"}}) == "context"
    assert calls == [":1", ":9"] and s._xvfb == "new-xvfb"


def test_close_keeps_going_after_failures(config, tmp_path, caplog):
    class Xvfb:
        killed = False

        def terminate(self):
            pass

        def wait(self, timeout=None):
            if timeout and not self.killed:
                raise subprocess.TimeoutExpired("Xvfb", timeout)

        def kill(self):
            self.killed = True

    s = BrowserSession(config)
    s.context, s.page, s._xvfb = FakeContext(close_fail=True), None, Xvfb()
    xvfb = s._xvfb
    s._tmp = tmp_path / "tmp-profile"
    s._tmp.mkdir()
    s.close()
    assert "Closing the browser: Target closed" in caplog.text and xvfb.killed and not (tmp_path / "tmp-profile").exists()


def test_files_that_cannot_be_saved_return_none(config, tmp_path):
    s = BrowserSession(dataclasses.replace(config, data_dir=tmp_path / "file"))
    (tmp_path / "file").write_text("not a folder")
    s.page = FakePage()
    assert s.save_html("x") is None and s.screenshot("x") is None


def test_no_wait_when_enough_time_has_passed(site, config):
    slept = []
    with BrowserSession(dataclasses.replace(config, min_page_interval=0.01), sleep=slept.append) as s:
        s.open(site.url + "/home")
        s.page.wait_for_timeout(50)
        s.open(site.url + "/home")
    assert slept == []


def test_renderer_check_skips_unreadable_and_orphaned_processes(tmp_path):
    proc = tmp_path / "proc"
    (proc / "self" / "ns").mkdir(parents=True)
    (proc / "self" / "ns" / "pid").symlink_to("pid:[1]")
    (proc / "5").mkdir()                                     # exited: no files
    (proc / "6").mkdir()
    (proc / "6" / "stat").write_text("6 (chrome)")           # malformed stat
    (proc / "6" / "cmdline").write_bytes(b"chrome")
    d = proc / "7"                                           # a renderer whose parent is gone
    d.mkdir()
    (d / "stat").write_text("7 (chrome) S 99 1 1")
    (d / "cmdline").write_bytes(b"chrome --type=renderer\0")
    e = proc / "8"                                           # our browser
    e.mkdir()
    (e / "stat").write_text("8 (chrome) S 1 1 1")
    (e / "cmdline").write_bytes(b"chrome\0--user-data-dir=/p\0")
    f = proc / "9"                                           # our renderer, status unreadable
    f.mkdir()
    (f / "stat").write_text("9 (chrome) S 8 1 1")
    (f / "cmdline").write_bytes(b"chrome --type=renderer\0")
    assert linux_renderer_sandbox("/p", proc) == {
        "sandboxed": False, "details": {"renderers": 0, "seccomp filter": True, "own PID namespace": True}}


def test_xvfb_missing(monkeypatch):
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="install Xvfb"):
        start_xvfb((800, 600))


def test_xvfb_retries_then_gives_up(monkeypatch):
    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/Xvfb")
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    started = []

    class Exits:
        def __init__(self, *a, **kw):
            started.append(1)

        def poll(self):
            return 1

        def kill(self):
            pass

        def wait(self):
            pass
    monkeypatch.setattr(browser.subprocess, "Popen", Exits)
    with pytest.raises(RuntimeError, match="did not start"):
        start_xvfb((800, 600), timeout=0.01, attempts=2)
    assert len(started) == 2
