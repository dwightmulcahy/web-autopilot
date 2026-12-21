"""Less common engine paths: locator kinds, frames, browser errors, limits and refusals."""
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from web_autopilot.core import EgressDenied, ElementCovered
from web_autopilot.engine import schema as s
from web_autopilot.engine.locate import Unresolved, _visible, fingerprint_agrees, resolve_once
from web_autopilot.engine.replay import Replay

from .test_engine_replay import automation, css, run


def target(**kw):
    return s.Target.model_validate(kw)


def test_testid_role_and_tag_only_fingerprints(shop, session):
    shop.pages["/ids"] = "<button data-testid=save>Save</button><a href=/x role=button>Go</a>"
    session.open(shop.url + "/ids")
    found = resolve_once(session.page, target(candidates=[{"kind": "testid", "value": "save"}],
                                              fingerprint={"tag": "button"}))
    assert found.facts["text"] == "Save"
    assert fingerprint_agrees(s.Fingerprint(tag="a", role="button", text="nope", id="zz"),
                              {"tag": "a", "role": "button"}) is False


def test_frame_scoped_targets(shop, session):
    shop.pages["/inner"] = "<button>Inner</button>"
    shop.pages["/outer"] = "<button>Outer</button><iframe src=/inner></iframe>"
    session.open(shop.url + "/outer")
    session.page.wait_for_timeout(300)
    t = target(candidates=[{"kind": "role", "value": "button", "name": "."}], frame=shop.url + "/inner")
    assert resolve_once(session.page, t).facts["text"] == "Inner"
    with pytest.raises(Unresolved, match="matched 2"):
        resolve_once(session.page, target(candidates=[{"kind": "role", "value": "button", "name": "."}]))


def test_locator_errors_are_survived(shop, session, monkeypatch):
    class Broken:
        def count(self):
            raise PlaywrightError("detached")
    assert _visible(Broken()) == []
    session.open(shop.url + "/shop")
    from web_autopilot.engine import locate

    class Fails:
        def locate(self, scope):
            raise PlaywrightError("frame gone")
    monkeypatch.setattr(locate, "strategy", lambda loc: Fails())
    with pytest.raises(Unresolved, match="no candidate"):
        resolve_once(session.page, target(candidates=[{"kind": "css", "value": "#find"}]))


def test_fingerprint_read_failure_moves_on(shop, session, monkeypatch):
    session.open(shop.url + "/shop")
    from playwright.sync_api import Locator
    monkeypatch.setattr(Locator, "evaluate", lambda self, *a, **kw: (_ for _ in ()).throw(PlaywrightError("gone")))
    with pytest.raises(Unresolved):
        resolve_once(session.page, target(candidates=[{"kind": "css", "value": "#find"}]))


@pytest.mark.parametrize("error, kind", [
    (EgressDenied("evil.org", "not allowed"), "egress"), (ElementCovered("banner"), "covered"),
    (PlaywrightTimeout("Timeout 15000ms exceeded"), "timeout")])
def test_browser_and_guard_errors(shop, session, monkeypatch, error, kind):
    a = automation(shop, [{"type": "assert", "text_contains": "search"}])
    replay = Replay(session, a, {}, lambda *x: False)

    def fail(step, deadline):
        raise error
    monkeypatch.setattr(replay, "_do", fail)
    result = replay.run()
    assert result.status == "failed" and result.error_kind == kind


def test_leaving_the_allowed_domains_between_steps(shop, session):
    other = shop.url.replace("127.0.0.1", "localhost")
    shop.pages["/away"] = f"<script>setTimeout(() => location.href = '{other}/home', 50)</script>"
    a = automation(shop, [{"type": "goto", "url": shop.url + "/away"}, {"type": "wait_for", "url_contains": "/home"},
                          {"type": "pause", "seconds": 0.1}])
    result = run(session, a)
    assert result.status == "failed" and result.error_kind == "navigation"


def test_missing_value_at_run_time(shop, session):
    a = automation(shop, [{"type": "fill", "target": css("input[name=q]"), "value": "{{ term }}"}],
                   variables=[{"name": "term"}])
    assert run(session, a, {}).error_kind == "variables"


def test_slow_load_is_tolerated_and_page_limit_inside_steps(shop, session, monkeypatch):
    a = automation(shop, [{"type": "click", "target": css("#find")}, {"type": "pause", "seconds": 0.1}])
    replay = Replay(session, a, {}, lambda *x: False)
    real = session.page.wait_for_load_state

    def slow(state, timeout):
        raise PlaywrightTimeout("still loading")
    monkeypatch.setattr(session.page, "wait_for_load_state", slow)
    result = replay.run()
    monkeypatch.setattr(session.page, "wait_for_load_state", real)
    assert result.status == "succeeded"
    over = Replay(session, automation(shop, [{"type": "pause", "seconds": 0.1}], limits={"max_pages": 1}), {},
                  lambda *x: False)
    over._goto = lambda url, deadline: setattr(over, "pages", 5)
    assert over.run().error_kind == "budget"


def test_fields_and_boxes_that_refuse(shop, session):
    shop.pages["/stubborn"] = ("<input id=up oninput=\"this.value=this.value.toUpperCase()\">"
                               "<input type=checkbox id=no onclick='return false'>")
    a = automation(shop, [{"type": "fill", "target": css("#up"), "value": "abc"}], start_url=shop.url + "/stubborn")
    assert run(session, a).error_kind == "input"
    b = automation(shop, [{"type": "check", "target": css("#no")}], start_url=shop.url + "/stubborn")
    assert run(session, b).error_kind == "input"


def test_element_text_assertion(shop, session):
    a = automation(shop, [{"type": "assert", "target": css("#find"), "text_contains": "nope"}])
    result = run(session, a)
    assert result.error_kind == "assertion" and "the element" in result.message


def test_closed_page_at_the_end(shop, session, monkeypatch):
    a = automation(shop, [{"type": "pause", "seconds": 0.1}])

    def gone(*args):
        raise PlaywrightError("closed")
    monkeypatch.setattr(session.page, "remove_listener", gone)
    assert run(session, a).status == "succeeded"
