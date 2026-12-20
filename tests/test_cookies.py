import json

import pytest

from web_autopilot.core import BrowserConfig, parse_cookies


def test_extension_export_and_storage_state():
    raw = [{"name": "a", "value": "1", "domain": ".example.com", "expirationDate": 99.5, "sameSite": "no_restriction",
            "secure": True},
           {"name": "b", "value": "2", "domain": "www.example.com", "session": True, "expirationDate": 5},
           {"name": "c", "value": "3", "domain": "example.com.evil.org"},
           {"name": "d", "value": "4", "domain": "notexample.com"}]
    a, b = parse_cookies(json.dumps(raw), "example.com")
    assert (a["name"], a["expires"], a["sameSite"], a["path"]) == ("a", 99.5, "None", "/")
    assert (b["name"], b["expires"], b["sameSite"]) == ("b", -1, "Lax")
    assert parse_cookies(json.dumps({"cookies": raw}), "example.com") == [a, b]


@pytest.mark.parametrize("raw", ["{}", "[]", '[{"name":"x","domain":"other.org"}]'])
def test_useless_files_are_refused(raw):
    with pytest.raises(ValueError):
        parse_cookies(raw, "example.com")


def test_cookies_are_not_in_the_repr():
    assert "s3cret" not in repr(BrowserConfig(cookies=[{"value": "s3cret"}]))
