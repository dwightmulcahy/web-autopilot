import json
from datetime import date

import pytest

from web_autopilot.engine import schema as s
from web_autopilot.engine.replay import resolve_values
from web_autopilot.engine.variables import (VariableError, check_date_expression, check_date_format, render,
                                            resolve_date)

BUTTON = {"candidates": [{"kind": "role", "value": "button", "name": "^go$"}]}


def make(**kw):
    base = {"name": "t", "start_url": "https://www.example.com/", "allowed_domains": [".example.com"],
            "steps": [{"type": "click", "target": BUTTON}]}
    base.update(kw)
    return s.parse(base)


def test_minimal_automation_and_defaults():
    a = make()
    assert a.schema_version == 1 and len(a.uuid) == 32 and a.limits.max_pages == 50 and a.behavior.humanize
    assert a.allows("https://shop.example.com/x") and a.allows("http://example.com/")
    assert not a.allows("https://example.com.evil.org/") and not a.allows("ftp://example.com/")
    assert not a.allows("javascript:alert(1)")


def test_digest_is_stable_and_round_trips():
    a = make()
    again = s.parse(a.canonical_json())
    assert again == a and again.digest() == a.digest()
    assert make(name="other").digest() != a.digest()


@pytest.mark.parametrize("change, message", [
    ({"extra": 1}, "Extra inputs are not permitted"),
    ({"steps": [{"type": "eval", "code": "1"}]}, "does not match any of the expected tags"),
    ({"steps": [{"type": "click", "target": BUTTON, "script": "x"}]}, "Extra inputs"),
    ({"steps": [{"type": "click", "target": BUTTON}] * 201}, "at most 200"),
    ({"steps": []}, "at least 1"),
    ({"start_url": "https://evil.org/"}, "start_url must be http(s)"),
    ({"start_url": "https://example.com/{{ x }}"}, "can't contain placeholders"),
    ({"steps": [{"type": "goto", "url": "https://evil.org/"}]}, "outside allowed_domains"),
    ({"steps": [{"type": "goto", "url": "https://example.com/{{ q }}"}]}, "isn't a declared variable"),
    ({"variables": [{"name": "pw", "kind": "secret"}],
      "steps": [{"type": "goto", "url": "https://example.com/?p={{ pw }}"}]}, "may only fill a secret field"),
    ({"variables": [{"name": "pw", "kind": "secret"}],
      "steps": [{"type": "fill", "target": BUTTON, "value": "x{{ pw }}", "secret": True}]}, "exactly one secret"),
    ({"variables": [{"name": "q"}], "steps": [{"type": "fill", "target": BUTTON, "value": "{{ q }}", "secret": True}]},
     "exactly one secret"),
    ({"variables": [{"name": "pw", "kind": "secret", "default": "x"}]}, "can't have a stored default"),
    ({"variables": [{"name": "d", "kind": "date", "default": "tomorrow"}]}, "dates are 'today'"),
    ({"variables": [{"name": "d", "kind": "date", "format": "%H:%M"}]}, "date formats"),
    ({"variables": [{"name": "n", "kind": "number", "default": "ten"}]}, "variable n"),
    ({"variables": [{"name": "a"}, {"name": "a"}]}, "unique"),
    ({"variables": [{"name": "Bad-Name"}]}, "String should match pattern"),
    ({"steps": [{"type": "click", "target": BUTTON, "id": "x"}, {"type": "click", "target": BUTTON, "id": "x"}]},
     "step ids must be unique"),
    ({"steps": [{"type": "wait_for", "text": "a", "url_contains": "b"}]}, "exactly one of"),
    ({"steps": [{"type": "assert"}]}, "assert needs"),
    ({"steps": [{"type": "assert", "absent": True, "text_contains": "x"}]}, "absent needs a target"),
    ({"steps": [{"type": "press", "key": "F12"}]}, "Input should be"),
    ({"steps": [{"type": "pause", "seconds": 61}]}, "less than or equal to 60"),
    ({"steps": [{"type": "click", "target": {"candidates": [{"kind": "text", "value": "(unclosed"}]}}]},
     "invalid pattern"),
    ({"allowed_domains": []}, "at least 1"),
])
def test_rejected(change, message):
    with pytest.raises(ValueError, match=message.replace("(", r"\(").replace(")", r"\)")):
        make(**change)


def test_size_limit_and_json_errors():
    with pytest.raises(ValueError, match="larger than 1 MB"):
        s.parse("x" * 1_000_001)
    with pytest.raises(ValueError):
        s.parse("{not json")


def test_target_keys_differ_by_candidate():
    target = s.Target.model_validate({"candidates": [{"kind": "css", "value": "#a"}, {"kind": "css", "value": "#b"}],
                                      "fingerprint": {"tag": "button"}})
    assert s.target_key(target, 0) != s.target_key(target, 1) and s.target_key(target, 0).endswith("#0")
    assert s.target_key(None) == "page#0"


def test_secret_fill_is_allowed():
    a = make(variables=[{"name": "pw", "kind": "secret"}],
             steps=[{"type": "fill", "target": BUTTON, "value": "{{ pw }}", "secret": True}])
    assert a.steps[0].secret and json.loads(a.canonical_json())["variables"][0]["default"] is None


# ---------- variables ----------
@pytest.mark.parametrize("expr, expected", [
    ("today", date(2026, 1, 31)), ("today+7d", date(2026, 2, 7)), ("today - 2w", date(2026, 1, 17)),
    ("today+1m", date(2026, 2, 28)), ("today-1m", date(2025, 12, 31)), ("today+1y", date(2027, 1, 31)),
    ("TODAY+13m", date(2027, 2, 28))])
def test_dates(expr, expected):
    check_date_expression(expr)
    assert resolve_date(expr, date(2026, 1, 31)) == expected


def test_bad_dates_and_formats():
    for bad in ("tomorrow", "today+1h", "today+12345d", "now"):
        with pytest.raises(VariableError):
            check_date_expression(bad)
    with pytest.raises(VariableError):
        resolve_date("next week", date.today())
    check_date_format("%d/%m/%Y")
    for bad in ("%H", "%s", "x" * 41):
        with pytest.raises(VariableError):
            check_date_format(bad)


def test_render():
    assert render("go {{ a }} and {{b}}", {"a": "1", "b": "2"}) == "go 1 and 2"
    assert render("{{ a.b }} {a}", {}) == "{{ a.b }} {a}"         # not placeholders: left alone
    with pytest.raises(VariableError, match="no value"):
        render("{{ missing }}", {})


def test_resolve_values():
    a = make(variables=[{"name": "d", "kind": "date", "default": "today+1d", "format": "%d/%m/%Y"},
                        {"name": "n", "kind": "number"}, {"name": "opt", "required": False},
                        {"name": "pw", "kind": "secret"}])
    today = date(2026, 3, 1)
    got = resolve_values(a, {"n": "3.5", "pw": "x"}, today)
    assert got == {"d": "02/03/2026", "n": "3.5", "opt": "", "pw": "x"}
    assert resolve_values(a, {"n": "1", "pw": "x", "d": "2026-12-25"}, today)["d"] == "25/12/2026"
    for given, message in (({"pw": "x"}, "n needs a value"), ({"n": "x", "pw": "x"}, "must be a number"),
                           ({"n": "1", "pw": "x", "zz": "1"}, "unknown variables"),
                           ({"n": "1", "pw": "x", "d": "soon"}, "not a date")):
        with pytest.raises(VariableError, match=message):
            resolve_values(a, given, today)
