"""The guard in a real browser: navigation, subresources, frames and fetches to disallowed hosts fail."""
import dataclasses

import pytest

from web_autopilot.core import BrowserSession, EgressDenied, EgressPolicy


def test_default_policy_refuses_local_sites(site, config):
    with BrowserSession(dataclasses.replace(config, egress=EgressPolicy()), sleep=lambda s: None) as s:
        with pytest.raises(EgressDenied, match="plain http"):
            s.open(site.url + "/home")


def test_page_cannot_reach_other_local_hosts(site, config):
    other = site.url.replace("127.0.0.1", "localhost")
    site.pages["/probe"] = f"<iframe src='{other}/home'></iframe><img src='{other}/pixel'>"
    config = dataclasses.replace(config, egress=EgressPolicy(test_hosts=("127.0.0.1",)))
    with BrowserSession(config, sleep=lambda s: None) as s:
        s.open(site.url + "/probe")
        s.page.wait_for_timeout(500)
        reached = s.page.evaluate(
            "u => fetch(u).then(r => r.status, () => 'failed')", other + "/home")
        assert reached in ("failed", 403)
        assert s.page.frames[1].url != other + "/home" or "Log out" not in s.page.frames[1].content()
        assert any(host == "localhost" for host, reason in s.egress.denied)
    assert not any(path == "/pixel" for path in site.paths)


def test_the_guard_can_be_turned_off(site, config):
    with BrowserSession(dataclasses.replace(config, egress=None), sleep=lambda s: None) as s:
        s.open(site.url + "/home")
        assert s.egress is None
