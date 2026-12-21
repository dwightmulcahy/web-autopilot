"""Locating, clicking and signing in inside iframes and shadow DOM, in a real browser."""
import dataclasses

import pytest

from web_autopilot.core import ElementCovered, LoginFlow, css, find, label, role, type_checked

from .test_browser_login import GOOD, spec

COUNTER = "<button id=b onclick=\"this.dataset.n = (+this.dataset.n || 0) + 1\">Go</button><input aria-label=Name>"
SHADOW = """<div id=host></div><script>
  const root = document.getElementById('host').attachShadow({mode: 'open'});
  root.innerHTML = `{inner}`;
</script>"""
LOGIN_FORM = """<form method=post action=/login><label>Username <input name=username></label>
  <label>Password <input name=password type=password></label><button>Log in</button></form>"""


def frame_page(src):
    return f"<h1>Outer</h1><iframe src='{src}' style='margin:80px 0 0 120px;width:500px;height:300px'></iframe>"


def open_page(site, session, path, html, **pages):
    site.pages.update(pages)
    site.pages[path] = html
    session.open(site.url + path)
    session.page.wait_for_timeout(300)


def clicks(el):
    return int(el.get_attribute("data-n") or 0)


@pytest.mark.parametrize("where", ["iframe", "cross-origin iframe", "shadow", "shadow in iframe"])
def test_find_type_and_click(site, session, where):
    other = site.url.replace("127.0.0.1", "localhost")
    html = {"iframe": frame_page("/inner"), "cross-origin iframe": frame_page(other + "/inner"),
            "shadow": SHADOW.replace("{inner}", COUNTER), "shadow in iframe": frame_page("/shadow-inner")}[where]
    open_page(site, session, "/outer", html, **{"/inner": COUNTER,
                                               "/shadow-inner": SHADOW.replace("{inner}", COUNTER)})
    button = find(session.page, [role("button", "^go$")], timeout=5)
    field = find(session.page, [label("^name$")], timeout=5, fields=True)
    assert button is not None and field is not None
    session.human.click(button)
    assert clicks(button) == 1
    assert type_checked(session.human, field, "Dwight")


def test_a_covered_button_is_not_clicked(site, session):
    open_page(site, session, "/covered", COUNTER + "<div style='position:fixed;inset:0;background:#fff8'>Cookies?</div>")
    button = find(session.page, [css("#b")])
    with pytest.raises(ElementCovered):
        session.human.click(button)
    assert clicks(button) == 0


def test_sign_in_inside_shadow_dom(site, session):
    open_page(site, session, "/shadow-login", SHADOW.replace("{inner}", LOGIN_FORM))
    s = dataclasses.replace(spec(site), url=site.url + "/shadow-login")
    assert LoginFlow(session, s, GOOD).run().status == "success"


@pytest.mark.parametrize("hosts, status", [((), "error"), (("127.0.0.1", "localhost"), "success")])
def test_sign_in_inside_a_cross_origin_frame_needs_its_host_allowed(site, session, hosts, status):
    other = site.url.replace("127.0.0.1", "localhost")
    site.pages["/framed-login"] = frame_page(other + "/login")
    s = dataclasses.replace(spec(site), url=site.url + "/framed-login", hosts=hosts)
    result = LoginFlow(session, s, GOOD).run()
    assert result.status == status
    if status == "error":
        assert "localhost" in result.detail and site.posts == []
