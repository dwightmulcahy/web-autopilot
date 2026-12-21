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
    assert status["sandboxed"] and status["details"]["Seccomp-BPF sandbox"] == "Yes"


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
