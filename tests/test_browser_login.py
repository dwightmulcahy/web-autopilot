"""End to end: a real browser against a local fake site."""
import dataclasses
import shutil
from datetime import datetime, timezone

import pytest

from web_autopilot.core import (AlreadyRunning, Blocked, BrowserSession, Credentials, LoginFailed, LoginFlow,
                           LoginSpec, PageContract, PageContractError, StateStore, StructureWatch, role)

GOOD = Credentials("dwight", "s3cret Pass!")


def spec(site, **kw):
    return LoginSpec(url=site.url + "/login", signed_in=[role("link", "log out")], timeout=6, **kw)


def test_signs_in_and_the_profile_stays_signed_in(site, config):
    with BrowserSession(config, sleep=lambda s: None) as s:
        assert LoginFlow(s, spec(site), GOOD).run().status == "success"
    assert site.posts == [("/login", {"username": "dwight", "password": "s3cret Pass!"})]
    with BrowserSession(config, sleep=lambda s: None) as s:
        assert LoginFlow(s, spec(site), GOOD).run().status == "already_signed_in"
    assert len(site.posts) == 1


def test_wrong_password_is_tried_once(site, session):
    result = LoginFlow(session, spec(site), Credentials("dwight", "nope")).run()
    assert result.status == "bad_credentials" and len(site.posts) == 1
    with pytest.raises(LoginFailed):
        result.raise_for_status()


@pytest.mark.parametrize("boxes", [False, True])
def test_enters_the_emailed_code(site, session, boxes):
    site.needs_code, site.boxes = True, boxes
    asked = []

    def provider(since):
        asked.append(since)
        return "482913"
    started = datetime.now(timezone.utc)
    flow = LoginFlow(session, spec(site, code_boxes="#otp input" if boxes else None), GOOD, provider)
    assert flow.run().status == "success"
    assert site.posts[-1] == ("/code", {"code": "482913"}) and len(site.posts) == 2
    assert started <= asked[0] <= datetime.now(timezone.utc)


@pytest.mark.parametrize("provider, detail", [
    (None, "no code_provider"), (lambda s: None, "no code received"), (lambda s: "000000", "the code wasn't accepted")])
def test_code_problems_are_reported(site, session, provider, detail):
    site.needs_code = True
    result = LoginFlow(session, spec(site), GOOD, provider).run()
    assert (result.status, result.detail) == ("code_required", detail)


def test_never_types_credentials_on_another_host(site, session):
    result = LoginFlow(session, spec(site, hosts=["example.com"]), GOOD).run()
    assert result.status == "error" and "unexpected host" in result.detail and site.posts == []


def test_host_check_is_not_fooled_by_lookalikes():
    s = LoginSpec(url="https://www.noip.com/login", signed_in=[])
    assert s.allows("https://noip.com/x") and s.allows("https://my.noip.com/")
    assert not s.allows("https://evilnoip.com/") and not s.allows("https://noip.com.evil.example/")


def test_password_is_not_in_the_repr():
    assert "s3cret" not in repr(GOOD)


@pytest.mark.parametrize("path", ["/403", "/challenge"])
def test_challenge_pages_raise_blocked_with_a_screenshot(site, session, path):
    with pytest.raises(Blocked) as e:
        session.open(site.url + path)
    assert e.value.screenshot.exists()


def test_a_profile_is_used_by_one_browser_at_a_time(session, config):
    with pytest.raises(AlreadyRunning):
        BrowserSession(config).__enter__()


@pytest.mark.skipif(not shutil.which("Xvfb"), reason="needs Xvfb")
def test_headed_on_a_virtual_display(site, config, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    s = BrowserSession(dataclasses.replace(config, headless=False), sleep=lambda s: None)
    with s:
        s.open(site.url + "/home", look_around=True)
        assert s.page.title() == "Home"
        xvfb = s._xvfb
    assert xvfb.poll() is not None


def test_page_contract(site, session):
    session.open(site.url + "/login")
    PageContract("login", {"password": "input[type=password]"}).check(session.page)
    with pytest.raises(PageContractError, match="seat map"):
        PageContract("login", {"password": "input[type=password]", "seat map": "#seats"}).check(session.page)


def test_structure_change_is_reported_on_the_second_visit(site, session, tmp_path):
    watch = StructureWatch(StateStore(tmp_path / "s.json"))

    def visit(html):
        site.pages["/p"] = html
        session.open(site.url + "/p")
        return watch.check(session.page, "p")
    old, new = "<form id=f1><input name=a></form>", "<form id=f2><input name=b></form>"
    assert visit(old) is None and visit(old) is None
    assert visit(new) is None
    change = visit(new)
    assert (change.gone, change.new) == (["input|a"], ["input|b"])
    assert visit(new) is None
