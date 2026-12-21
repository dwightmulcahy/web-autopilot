"""Chromium's sandbox: on by default, verified from chrome://sandbox; refused clearly where it can't run."""
import dataclasses

import pytest
from playwright.sync_api import Error as PlaywrightError

from web_autopilot.core import BrowserConfig, BrowserSession, SandboxUnavailable

from .conftest import AS_ROOT


def test_on_by_default():
    assert BrowserConfig().sandbox is True
    assert BrowserSession(BrowserConfig())._options({})["chromium_sandbox"] is True


@pytest.mark.skipif(AS_ROOT, reason="covered by test_root_is_refused")
def test_pages_run_sandboxed(config):
    with BrowserSession(dataclasses.replace(config, sandbox=True, verify_sandbox=True)) as s:
        status = s.sandbox_status()
    assert status["sandboxed"] and status["details"]["renderers"] >= 1


@pytest.mark.skipif(not AS_ROOT, reason="covered by test_pages_run_sandboxed")
def test_root_is_refused(config):
    with pytest.raises(SandboxUnavailable, match="as root"):
        BrowserSession(dataclasses.replace(config, sandbox=True)).__enter__()


def test_unsandboxed_session_reports_it(config):
    with BrowserSession(dataclasses.replace(config, sandbox=False)) as s:
        assert s.sandbox_status()["sandboxed"] is False


def test_missing_sandbox_support_is_explained(config, tmp_path):
    class Chromium:
        executable_path = str(tmp_path / "none")

        def launch_persistent_context(self, profile, **options):
            raise PlaywrightError("Failed to launch: No usable sandbox! Update your kernel")
    s = BrowserSession(config)
    s._pw = type("Pw", (), {"chromium": Chromium()})
    with pytest.raises(SandboxUnavailable, match="user namespaces"):
        s._launch("p", {})


@pytest.mark.skipif(AS_ROOT, reason="needs a sandboxed browser")
def test_chromium_agrees(config):
    """Chromium's own report says the same, where the build has the page (not the headless-only build)."""
    with BrowserSession(dataclasses.replace(config, sandbox=True, headless=False)) as s:
        page = s.context.new_page()
        page.goto("chrome://sandbox")
        assert "You are adequately sandboxed" in page.locator("body").inner_text()


def test_linux_check_reads_each_renderer(tmp_path):
    from web_autopilot.core.browser import linux_renderer_sandbox
    proc = tmp_path / "proc"
    (proc / "self" / "ns").mkdir(parents=True)
    (proc / "self" / "ns" / "pid").symlink_to("pid:[1]")

    def process(pid, ppid, seccomp, ns, args):
        d = proc / str(pid)
        (d / "ns").mkdir(parents=True)
        joined = " " if pid != 10 else "\0"   # children: one space-separated string, as Chromium writes them
        (d / "cmdline").write_bytes(joined.join(["chrome", *args]).encode() + b"\0")
        (d / "stat").write_text(f"{pid} (chrome (x)) S {ppid} 1 1")
        (d / "status").write_text(f"Name:\tchrome\nSeccomp:\t{seccomp}\n")
        (d / "ns" / "pid").symlink_to(ns)
    process(10, 1, 0, "pid:[1]", ["--user-data-dir=/p"])            # our browser
    process(11, 10, 2, "pid:[2]", ["--type=zygote"])
    process(12, 11, 2, "pid:[2]", ["--type=renderer"])
    process(13, 10, 0, "pid:[1]", ["--type=gpu-process"])
    process(20, 1, 0, "pid:[1]", ["--user-data-dir=/other"])        # someone else's browser
    process(21, 20, 0, "pid:[1]", ["--type=renderer"])
    assert linux_renderer_sandbox("/p", proc) == {
        "sandboxed": True, "details": {"renderers": 1, "seccomp filter": True, "own PID namespace": True}}
    process(14, 11, 0, "pid:[1]", ["--type=renderer"])
    assert linux_renderer_sandbox("/p", proc)["details"] == {
        "renderers": 2, "seccomp filter": False, "own PID namespace": False}
    assert linux_renderer_sandbox("/none", proc)["sandboxed"] is False
