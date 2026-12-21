import dataclasses
from datetime import datetime, timedelta, timezone

import pytest

from web_autopilot.core import (Blocked, BrowserConfig, BrowserSession, JobRunner, PageBudgetExceeded, Schedule,
                           identify_protection)
from web_autopilot.core import browser
from web_autopilot.core.protection import describe, header_label


def test_screen_defaults_and_validation():
    assert BrowserConfig(window=(1440, 900), window_position=(10, 20)).screen == (1450, 960)
    assert BrowserConfig(window=(1440, 900), screen=(1920, 1080)).screen == (1920, 1080)
    with pytest.raises(ValueError, match="doesn't fit"):
        BrowserConfig(window=(1920, 1080), window_position=(100, 0), screen=(1920, 1080))


def test_launch_options(tmp_path, caplog):
    device = tmp_path / "renderD128"
    device.write_text("")
    c = BrowserConfig(window=(1440, 900), window_position=(5, 6), lang="es-CR", gpu=True, gpu_device=str(device),
                      launch_options={"args": ["--mine"]})
    args = BrowserSession(c)._options({})["args"]
    assert {"--window-size=1440,900", "--window-position=5,6", "--lang=es-CR", "--no-first-run", "--mine",
            "--use-angle=vulkan"} <= set(args)
    assert not {"--disable-blink-features=AutomationControlled", "--test-type"} & set(args)
    args = BrowserSession(dataclasses.replace(c, gpu_device=str(tmp_path / "none")))._options({})["args"]
    assert "--use-angle=vulkan" not in args and "GPU not used" in caplog.text


def test_virtual_display_uses_the_screen_size(config, monkeypatch):
    sizes = []

    def fake_xvfb(size):
        sizes.append(size)
        raise RuntimeError("stop here")
    monkeypatch.setattr(browser, "start_xvfb", fake_xvfb)
    monkeypatch.setattr(browser.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    with pytest.raises(RuntimeError, match="stop here"):
        BrowserSession(dataclasses.replace(config, headless=False, screen=(1920, 1200))).__enter__()
    assert sizes == [(1920, 1200)]


def test_identify_protection():
    found = identify_protection(["TS01ab34cd", "TS01ab34ce", "_abck", "session"], [header_label("X-AbCd1234-a")])
    assert found == {"F5 BIG-IP ASM / Bot Defense": ["TS…"], "Akamai Bot Manager": ["_abck"],
                     "F5 Distributed Cloud / Shape": ["x-…-a"]}
    assert describe({}) == "none recognised" and header_label("x-requested-with") is None


def test_block_report_names_the_protection(site, session):
    session.context.add_cookies([{"name": "_abck", "value": "secret", "url": site.url}])
    session.open(site.url + "/home")
    session.page.evaluate("u => fetch(u, {headers: {'X-AbCd1234-b': '1'}})", site.url + "/home")
    session.page.wait_for_timeout(300)
    with pytest.raises(Blocked) as e:
        session.open(site.url + "/challenge")
    assert e.value.protection == {"Akamai Bot Manager": ["_abck"], "F5 Distributed Cloud / Shape": ["x-…-b"]}
    assert "secret" not in str(e.value.protection)


def test_daily_page_budget_and_interval(site, config):
    slept = []
    config = dataclasses.replace(config, max_pages_per_day=2, min_page_interval=30)
    with BrowserSession(config, sleep=slept.append) as s:
        s.open(site.url + "/home")
        s.open(site.url + "/home")
        with pytest.raises(PageBudgetExceeded):
            s.open(site.url + "/home")
    assert len(slept) == 1 and 25 < slept[0] <= 30
    with BrowserSession(config, sleep=slept.append) as s, pytest.raises(PageBudgetExceeded):
        s.open(site.url + "/home")


def test_runner_waits_until_tomorrow_when_over_budget(tmp_path):
    class Session:
        def __init__(self, config):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    def job(session):
        raise PageBudgetExceeded("used up")
    now = datetime(2026, 1, 1, 15, tzinfo=timezone.utc)
    o = JobRunner("j", job, BrowserConfig(data_dir=tmp_path), Schedule(), session_factory=Session,
                  now=lambda: now).run_once()
    local = now.astimezone()
    assert o.status == "over_budget" and o.failures == 0
    assert o.next_at == (local + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)


def test_extra_launch_args(tmp_path):
    device = tmp_path / "renderD128"
    device.write_text("")
    c = BrowserConfig(extra_args="--foo '--bar=a b'", extra_gpu_args=["--gpu-x"], extra_ignore_default_args="--ign",
                      gpu=True, gpu_device=str(device), restore_chrome_defaults=True)
    assert c.extra_args == ["--foo", "--bar=a b"] and c.extra_ignore_default_args == ["--ign"]
    options = BrowserSession(c)._options({})
    args = options["args"]
    assert args.index("--no-first-run") < args.index("--foo") and "--bar=a b" in args
    assert args.index("--use-angle=vulkan") < args.index("--gpu-x")
    assert options["ignore_default_args"][-1] == "--ign" and "--disable-popup-blocking" in options["ignore_default_args"]
    no_gpu = BrowserSession(dataclasses.replace(c, gpu=False))._options({})
    assert "--gpu-x" not in no_gpu["args"]
    plain = BrowserSession(BrowserConfig(extra_ignore_default_args=["--ign"]))._options({})
    assert plain["ignore_default_args"] == ["--ign"]
    everything = BrowserSession(BrowserConfig(launch_options={"ignore_default_args": True}, extra_ignore_default_args=["x"]))
    assert everything._options({})["ignore_default_args"] is True
