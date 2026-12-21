"""Cookie import, browser fallback, step log, reports, remember me and manual help, in a real browser."""
import dataclasses
from datetime import timedelta

import pytest
from playwright.sync_api import Error as PlaywrightError

from web_autopilot.core import (BrowserSession, ChangeReporter, LoginFlow, PageContract, StateStore, StepLog,
                           StructureWatch, parse_cookies)

from .test_browser_login import GOOD, spec


def quick(config):
    return BrowserSession(config, sleep=lambda s: None)


def test_imported_cookies_sign_in_once(site, config):
    cookies = parse_cookies('[{"name":"sid","value":"1","domain":"127.0.0.1"}]', "127.0.0.1")
    config = dataclasses.replace(config, cookies=cookies)
    with quick(config) as s:
        assert LoginFlow(s, spec(site), GOOD).run().status == "already_signed_in"
        s.context.clear_cookies()
    with quick(config) as s:        # the profile is newer than the import now
        assert s.context.cookies() == []


class Chromium:
    def __init__(self, failures, path):
        self.failures, self.executable_path, self.calls = list(failures), path, []

    def launch_persistent_context(self, profile, **options):
        self.calls.append(options.get("channel"))
        if self.failures:
            raise PlaywrightError(self.failures.pop(0))
        return "context"


@pytest.mark.parametrize("failures, calls", [
    (["crashed"], ["chrome", "chrome"]),
    (["Chromium distribution 'chrome' is not found"], ["chrome", None]),
    (["crashed"] * 3, ["chrome", "chrome", "chrome", None])])
def test_start_is_retried_then_falls_back(config, monkeypatch, failures, calls, tmp_path):
    monkeypatch.setattr("web_autopilot.core.browser.time.sleep", lambda s: None)
    s = BrowserSession(dataclasses.replace(config, channel="chrome"))
    chromium = Chromium(failures, tmp_path)
    s._pw = type("Pw", (), {"chromium": chromium})
    assert s._launch("p", {"channel": "chrome"}) == "context" and chromium.calls == calls


def test_no_fallback_when_turned_off(config, tmp_path):
    s = BrowserSession(dataclasses.replace(config, channel="chrome", channel_fallback=False))
    s._pw = type("Pw", (), {"chromium": Chromium(["is not found"], tmp_path)})
    with pytest.raises(PlaywrightError):
        s._launch("p", {"channel": "chrome"})


def test_step_log_records_the_sign_in_without_secrets(site, session):
    steps = StepLog(session, "login")
    steps.watch_network("127.0.0.1")
    assert LoginFlow(session, spec(site), GOOD, steps=steps).run().ok
    session.page.goto(site.url + "/home?token=abc")
    session.page.wait_for_timeout(200)
    text = (steps.dir / "steps.log").read_text() + (steps.dir / "network.log").read_text()
    assert "Submitting" in text and "Result: success" in text and "POST 127.0.0.1/login" in text
    assert "s3cret" not in text and "abc" not in text
    assert [p.name for p in sorted(steps.dir.glob("*.png"))] == ["01-filled.png", "02-success.png"]


@pytest.mark.parametrize("style", ["", "position:absolute;opacity:0;pointer-events:none;width:0;height:0"])
def test_ticks_remember_me(site, session, style):
    site.pages["/remember"] = f"""<form method=post action=/login><input name=username>
        <input name=password type=password><label><input type=checkbox name=keep style="{style}"> Remember me</label>
        <button>Log in</button></form>"""
    s = dataclasses.replace(spec(site), url=site.url + "/remember")
    assert LoginFlow(session, s, GOOD).run().ok
    assert site.posts[0][1]["keep"] == "on"


def test_asks_for_help_when_the_login_form_is_missing(site, session):
    site.pages["/empty"] = "<p>nothing</p>"
    asked = []

    def helper(message):
        asked.append(message)
        session.page.goto(site.url + "/login")
        return True
    s = dataclasses.replace(spec(site), url=site.url + "/empty", timeout=1.5)
    assert LoginFlow(session, s, GOOD, manual_assist=helper).run().ok and len(asked) == 1
    session.context.clear_cookies()
    assert LoginFlow(session, s, GOOD).run().status == "not_found"


@pytest.mark.parametrize("help_available", [True, False])
def test_choosing_how_to_get_the_code(site, session, help_available):
    site.needs_code = True
    site.choose = True

    def helper(message):
        session.page.goto(site.url + "/code")
        return True
    result = LoginFlow(session, spec(site), GOOD, lambda since: "482913",
                       manual_assist=helper if help_available else None).run()
    assert result.status == ("success" if help_available else "code_required")


class Outbox:
    ok = True

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, attachments=()):
        self.sent.append((to, subject, [p.suffix for p in attachments]))
        return self.ok


def test_changes_are_mailed_once_with_screenshot_and_html(site, session, tmp_path):
    store, out = StateStore(tmp_path / "s.json"), Outbox()
    reporter = ChangeReporter(store, out, to="me@x.org")
    contract = PageContract("login", {"password": "input[type=password]", "map": "#map"})
    session.open(site.url + "/login")
    out.ok = False
    reporter.contract(session, contract)        # not delivered: tried again next time
    out.ok = True
    assert reporter.contract(session, contract) == ["map"]
    reporter.contract(session, contract)
    assert out.sent == [("me@x.org", "Page change: login: elements are missing", [".png", ".html"])] * 2
    assert reporter.step_failed(session, "seat", ValueError("row 12"))
    assert not reporter.step_failed(session, "seat", ValueError("row 34"))
    assert ChangeReporter(store, out, "me@x.org", repeat=timedelta(0)).contract(session, contract)
    assert len(out.sent) == 4


def test_only_lost_controls_are_mailed(site, session, tmp_path):
    store, out = StateStore(tmp_path / "s.json"), Outbox()
    reporter, watch = ChangeReporter(store, out, "me@x.org"), StructureWatch(store)

    def visit(html):
        site.pages["/p"] = html
        session.open(site.url + "/p")
        return reporter.structure(session, watch, "p")
    visit("<input name=a>")
    visit("<input name=a><input name=b>")
    assert visit("<input name=a><input name=b>").new == ["input|b"] and out.sent == []
    visit("<input name=a>")
    assert visit("<input name=a>").gone == ["input|b"] and len(out.sent) == 1
