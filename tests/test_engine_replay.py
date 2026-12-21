"""Replay in a real browser against local fixture pages."""
import pytest

from web_autopilot.core import Blocked
from web_autopilot.engine import schema as s
from web_autopilot.engine.replay import Replay

def css(value, tag=None, **fp):
    target = {"candidates": [{"kind": "css", "value": value}]}
    if tag:
        target["fingerprint"] = {"tag": tag, **fp}
    return target


def automation(site, steps, **kw):
    data = {"name": "shop", "start_url": site.url + "/shop", "allowed_domains": ["127.0.0.1"], "steps": steps,
            "behavior": {"humanize": True, "typos": False}}
    data.update(kw)
    return s.parse(data)


def run(session, a, values=None, approved=lambda step, key: False, **kw):
    return Replay(session, a, values or {}, approved, **kw).run()


def test_every_kind_of_step(shop, session):
    a = automation(shop, [
        {"type": "fill", "target": css("input[name=q]", "input", name="q"), "value": "{{ term }}"},
        {"type": "select", "target": css("select"), "value": "Large"},
        {"type": "select", "target": css("select"), "value": "M"},
        {"type": "check", "target": css("input[name=gift]")},
        {"type": "check", "target": css("input[name=gift]"), "checked": False},
        {"type": "click", "target": {"candidates": [{"kind": "role", "value": "button", "name": "^find$"}]}},
        {"type": "wait_for", "text": "found shoes"},
        {"type": "assert", "target": css("#out"), "text_contains": "{{ term }}"},
        {"type": "assert", "target": css("#nothing"), "absent": True},
        {"type": "press", "key": "Tab"},
        {"type": "scroll", "pages": 2},
        {"type": "scroll", "target": css("#bottom"), "direction": "up"},
        {"type": "pause", "seconds": 0.1},
        {"type": "click", "target": {"candidates": [{"kind": "text", "value": "^next page$"}]}},
        {"type": "wait_for", "url_contains": "/next"},
        {"type": "assert", "url_contains": "next", "text_contains": "page two"},
        {"type": "goto", "url": shop.url + "/shop?q={{ term }}"},
        {"type": "wait_for", "target": css("#find")},
    ], variables=[{"name": "term"}])
    result = run(session, a, {"term": "shoes"})
    assert result.status == "succeeded", result.message
    assert [r.status for r in result.steps] == ["ok"] * 18 and result.pages >= 3


def test_submit_needs_approval_then_runs(shop, session):
    a = automation(shop, [{"type": "click", "target": {"candidates": [{"kind": "role", "value": "button",
                                                                        "name": "buy"}]}},
                          {"type": "wait_for", "text": "thanks"}])
    first = run(session, a)
    assert first.status == "awaiting_approval" and "submits a form" in first.message and shop.posts == []
    key = first.steps[0].approval_key
    second = run(session, a, approved=lambda step, k: (step, k) == (a.steps[0].id, key))
    assert second.status == "succeeded" and shop.posts[-1][0] == "/buy"


def test_a_fallback_candidate_needs_its_own_approval(shop, session):
    target = {"candidates": [{"kind": "css", "value": "#gone"}, {"kind": "text", "value": "^buy now$"}]}
    a = automation(shop, [{"type": "click", "target": target, "effect": True}])
    approved_first = s.target_key(s.Target.model_validate(target), 0)
    result = run(session, a, approved=lambda step, key: key == approved_first)
    assert result.status == "awaiting_approval" and "fallback candidate 2" in result.message
    assert result.steps[0].approval_key.endswith("#1")


@pytest.mark.parametrize("step, kind", [
    ({"type": "click", "target": css(".item")}, "ambiguous"),
    ({"type": "click", "target": css("#missing"), "timeout": 1}, "not_found"),
    ({"type": "click", "target": css("#find", "a")}, "fingerprint_mismatch"),
    ({"type": "fill", "target": css("input[name=pw]"), "value": "x"}, "secret"),
    ({"type": "wait_for", "text": "never", "timeout": 1}, "timeout"),
    ({"type": "wait_for", "url_contains": "never", "timeout": 1}, "timeout"),
    ({"type": "assert", "text_contains": "never"}, "assertion"),
    ({"type": "assert", "url_contains": "never"}, "assertion"),
    ({"type": "assert", "target": css("#find"), "absent": True}, "assertion"),
    ({"type": "click", "target": {"candidates": [{"kind": "text", "value": "^elsewhere$"}]}}, "navigation"),
])
def test_failures_are_classified(shop, session, step, kind):
    result = run(session, automation(shop, [step]))
    assert result.status == "failed" and result.error_kind == kind, result.message
    assert result.steps[-1].screenshot


def test_optional_steps_are_skipped(shop, session):
    a = automation(shop, [{"type": "click", "target": css("#missing"), "optional": True, "timeout": 1},
                          {"type": "assert", "text_contains": "search"}])
    result = run(session, a)
    assert result.status == "succeeded" and [r.status for r in result.steps] == ["skipped", "ok"]


def test_secret_fields_are_filled_without_typos(shop, session):
    a = automation(shop, [{"type": "fill", "target": css("input[name=pw]"), "value": "{{ pw }}", "secret": True}],
                   variables=[{"name": "pw", "kind": "secret"}], behavior={"typos": True})
    result = run(session, a, {"pw": "hunter2-hunter2"})
    assert result.status == "succeeded" and "hunter2" not in result.steps[0].detail
    assert session.page.locator("input[name=pw]").input_value() == "hunter2-hunter2"


def test_without_humanizing(shop, session):
    a = automation(shop, [{"type": "fill", "target": css("input[name=q]"), "value": "x"},
                          {"type": "check", "target": css("input[name=gift]")},
                          {"type": "click", "target": css("#find")},
                          {"type": "press", "key": "Escape", "target": css("input[name=q]")},
                          {"type": "select", "target": css("select"), "value": "l"}],
                   behavior={"humanize": False})
    assert run(session, a).status == "succeeded"


@pytest.mark.parametrize("step", [{"type": "press", "key": "Enter"},
                                  {"type": "press", "key": "Enter", "target": css("input[name=q]")},
                                  {"type": "check", "target": css("input[name=gift]"), "effect": True}])
def test_enter_and_effects_need_approval(shop, session, step):
    assert run(session, automation(shop, [step])).status == "awaiting_approval"


def test_page_limit_and_disallowed_goto(shop, session):
    a = automation(shop, [{"type": "goto", "url": shop.url + "/next"}, {"type": "goto", "url": shop.url + "/shop"}],
                   limits={"max_pages": 2})
    result = run(session, a)
    assert result.status == "failed" and result.error_kind == "budget"
    b = automation(shop, [{"type": "goto", "url": "{{ where }}"}], variables=[{"name": "where"}])
    result = run(session, b, {"where": "https://evil.example/"})
    assert result.error_kind == "navigation" and "evil.example" in result.message


def test_run_time_limit(shop, session):
    ticks = iter([0, 0, 1000, 1000, 1000, 1000])
    a = automation(shop, [{"type": "pause", "seconds": 1}])
    result = run(session, a, clock=lambda: next(ticks, 1000))
    assert result.status == "failed" and result.error_kind == "timeout"


def test_cancel_and_start_page_problems(shop, session):
    a = automation(shop, [{"type": "pause", "seconds": 0.1}])
    assert run(session, a, cancelled=lambda: True).status == "cancelled"
    shop.pages["/shop"] = "<h1>Please verify you are human</h1>"
    assert run(session, a).status == "blocked"


def test_start_page_failure(shop, session):
    a = automation(shop, [{"type": "pause", "seconds": 0.1}], start_url=shop.url + "/shop",
                   limits={"max_pages": 1})
    r = Replay(session, a, {}, lambda *x: False)
    r.pages = 5
    result = r.run()
    assert result.status == "failed" and result.message.startswith("start page")


def test_transient_errors_are_retried_only_for_idempotent_steps(shop, session, monkeypatch):
    from playwright.sync_api import Error as PlaywrightError
    a = automation(shop, [{"type": "assert", "text_contains": "search"}, {"type": "click", "target": css("#find")}])
    replay = Replay(session, a, {}, lambda *x: False)
    real, calls = replay._do, []

    def flaky(step, deadline):
        calls.append(step.type)
        if calls.count(step.type) == 1:
            raise PlaywrightError("Execution context was destroyed")
        return real(step, deadline)
    monkeypatch.setattr(replay, "_do", flaky)
    result = replay.run()
    assert calls == ["assert", "assert", "click"] and result.status == "failed" and result.error_kind == "browser"


def test_blocked_mid_run(shop, session):
    shop.pages["/next"] = "<h1>Access denied</h1>"
    a = automation(shop, [{"type": "goto", "url": shop.url + "/next"}])
    result = run(session, a)
    assert result.status == "blocked" and isinstance(Blocked("a", "b"), Exception)
