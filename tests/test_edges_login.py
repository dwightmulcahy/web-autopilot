"""Less common sign-in paths, in a real browser against the local fake site."""
import dataclasses
import io

import pytest

from web_autopilot.core import Credentials, LoginFlow, LoginResult, css, email_codes, role
from web_autopilot.core import login
from web_autopilot.core.login import _frame_url, console_assist

from .test_browser_login import GOOD, spec


def page_spec(site, path, html, **kw):
    site.pages[path] = html
    return dataclasses.replace(spec(site), url=site.url + path, **kw)


def test_credentials_from_the_environment(monkeypatch):
    monkeypatch.setenv("NOIP_USERNAME", "u")
    monkeypatch.setenv("NOIP_PASSWORD", "p")
    assert Credentials.from_env("NOIP") == Credentials("u", "p")


def test_raise_for_status_returns_a_good_result():
    result = LoginResult("success")
    assert result.raise_for_status() is result


def test_console_assist(monkeypatch):
    monkeypatch.setattr(login.sys, "stdin", io.StringIO())
    assert console_assist("Open the form.") is False
    tty = io.StringIO()
    tty.isatty = lambda: True
    monkeypatch.setattr(login.sys, "stdin", tty)
    asked = []
    monkeypatch.setattr("builtins.input", asked.append)
    assert console_assist("Open the form.") is True and "Open the form." in asked[0]


def test_email_codes_passes_the_options_on():
    class Reader:
        def wait_for_code(self, sender, **kw):
            return (sender, kw)
    assert email_codes(Reader(), "noip.com", digits=4)("t") == ("noip.com", {"since": "t", "digits": 4})


def test_missing_username_box(site, session):
    s = page_spec(site, "/pw-only", "<form><input type=password name=password></form>")
    assert LoginFlow(session, s, GOOD).run() == LoginResult("not_found", "username box")


@pytest.mark.parametrize("field, detail", [("username", "username didn't end up"), ("password", "password didn't")])
def test_fields_that_refuse_the_value(site, session, field, detail):
    short = {"username": "<input name=username maxlength=3>",
             "password": "<input name=password type=password maxlength=3>"}
    html = f"<form>{short['username'] if field == 'username' else '<input name=username>'}" \
           f"{short['password'] if field == 'password' else '<input name=password type=password>'}</form>"
    result = LoginFlow(session, page_spec(site, "/short", html), GOOD).run()
    assert result.status == "error" and detail in result.detail and site.posts == []


def test_no_submit_button_presses_enter(site, session):
    s = page_spec(site, "/enter", "<form method=post action=/login><input name=username>"
                  "<input name=password type=password><input type=submit style='display:none'></form>",
                  submit=[css("#nothing")])
    assert LoginFlow(session, s, GOOD).run().status == "success"


def test_entry_button_opens_the_form(site, session):
    html = ("<button onclick=\"document.getElementById('f').hidden=false\">Open login</button>"
            "<form id=f hidden method=post action=/login><input name=username><input name=password type=password>"
            "<button>Log in</button></form>")
    s = page_spec(site, "/entry", html, entry=[role("button", "open login")], remember_me=None)
    assert LoginFlow(session, s, GOOD).run().status == "success"


def test_code_box_count_must_match(site, session):
    site.needs_code, site.boxes = True, True
    flow = LoginFlow(session, dataclasses.replace(spec(site), code_boxes="#otp input"), GOOD, lambda s: "12345")
    assert flow.run() == LoginResult("error", "6 code boxes for a 5-digit code")


def test_code_without_a_submit_button_presses_enter(site, session):
    site.needs_code = True
    site.pages["/code"] = ("<form method=post action=/code><label>Verification code "
                           "<input name=code autocomplete=one-time-code></label></form>")
    flow = LoginFlow(session, dataclasses.replace(spec(site), code_submit=[css("#nothing")]), GOOD,
                     lambda s: " 482913 ")
    assert flow.run().status == "success"


def test_code_page_on_another_host_is_refused(site, session):
    site.needs_code = True
    other = site.url.replace("127.0.0.1", "localhost")

    def provider(since):
        session.page.goto(other + "/code")
        return "482913"
    result = LoginFlow(session, spec(site), GOOD, provider).run()
    assert result.status == "error" and "code form is on an unexpected host: localhost" in result.detail


def test_code_box_gone_when_the_code_arrives(site, session):
    site.needs_code = True

    def provider(since):
        session.page.goto(site.url + "/home")
        return "482913"
    assert LoginFlow(session, spec(site), GOOD, provider).run() == LoginResult("not_found", "code box")


def test_frame_url_of_a_detached_element(site, session):
    session.open(site.url + "/login")
    el = session.page.locator("input[name=username]")
    session.page.set_content("<p>gone</p>")
    assert _frame_url(el.first) == ""
