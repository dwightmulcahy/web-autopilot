"""Recording: event handling on its own, and a live session driven through its command queue."""
import dataclasses
import time

import pytest

from web_autopilot import live
from web_autopilot.live import Draft, LiveSession, LiveSessions, Recording, describe, variable_name

from .conftest import POSITIONS

T = {"candidates": [{"kind": "css", "value": "#q"}], "fingerprint": {"tag": "input"}}
PW = {"candidates": [{"kind": "css", "value": "#pw"}], "fingerprint": {"tag": "input", "type": "password"}}


def draft(url="https://shop.example.com/", domains=("shop.example.com",)):
    return Draft("Shop", url, list(domains))


def test_events_become_steps():
    r = Recording(draft())
    r.event({"type": "fill", "target": T, "value": "bo"}, None, 0)
    r.event({"type": "fill", "target": T, "value": "boston"}, None, 0)          # same field: replaced
    r.event({"type": "fill", "target": PW, "secret": True, "hint": "Pass-Word"}, None, 0)
    r.event({"type": "fill", "target": T | {"candidates": [{"kind": "css", "value": "#pw2"}]}, "secret": True,
             "hint": "pass word"}, None, 0)                                      # another field, same variable
    r.event({"type": "select", "target": T, "value": "Large"}, None, 0)
    r.event({"type": "check", "target": T, "checked": True}, "https://shop.example.com/frame?x=1", 0)
    r.event({"type": "press", "key": "Enter", "target": T, "inForm": True}, None, 0)
    r.event({"type": "click", "target": T, "submit": True}, None, 10)
    r.navigated("https://shop.example.com/results?q=1", 11)
    r.navigated("https://shop.example.com/other", 11)                           # no action just before
    steps = r.steps
    assert [s["type"] for s in steps] == ["fill", "fill", "fill", "select", "check", "press", "click", "wait_for"]
    assert steps[0]["value"] == "boston" and steps[1] == {"type": "fill", "target": PW, "value": "{{ pass_word }}",
                                                           "secret": True}
    assert steps[2]["value"] == "{{ pass_word }}" and r.variables == [{"name": "pass_word", "kind": "secret"}]
    assert steps[4]["target"]["frame"] == "https://shop.example.com/frame"
    assert steps[7]["url_contains"] == "/results"
    assert any("submits a form" in n for n in r.notices) and any("Enter in a form" in n for n in r.notices)
    a = r.build()
    assert a.name == "Shop" and len(a.steps) == 8 and a.variables[0].kind == "secret"


def test_page_data_is_not_trusted():
    r = Recording(draft())
    for bad in (None, "x", {"type": "eval"}, {"type": "click", "target": {"candidates": []}},
                {"type": "click", "target": {"candidates": [{"kind": "css", "value": "#a"}], "evil": 1}}):
        r.event(bad, None, 0)
    assert r.steps == [] and len(r.notices) == 2
    with pytest.raises(ValueError, match="Nothing was recorded"):
        r.build()


def test_tools():
    r = Recording(draft())
    r.goto("https://shop.example.com/a")
    r.event({"type": "fill", "target": T, "value": "visible"}, None, 0)
    r.event({"type": "click", "target": T}, None, 0)
    r.assert_text("Total")
    r.wait_text("Done")
    r.toggle_effect()
    assert r.steps[2]["effect"] is True
    r.mark_secret()
    assert r.steps[1]["secret"] and "visible" not in str(r.steps) and r.variables[0]["name"] == "secret_1"
    r.mark_secret()                     # nothing left to mark
    r.undo()
    r.undo()
    assert [s["type"] for s in r.steps] == ["goto", "fill", "click"]
    for _ in range(4):
        r.undo()
    r.toggle_effect()
    assert r.steps == []
    r.navigated("https://shop.example.com/x", 0)


def test_extract_next_click():
    r = Recording(draft())
    texts = ["$89.00", "1,234", "SJO to LIR", "$12.00", ""]
    for text in texts:
        r.extract_next = True
        r.event({"type": "click", "target": T | {"fingerprint": {"tag": "span", "text": text}}}, None, 0)
    assert not r.extract_next
    assert [(s["name"], s["fields"][0]["type"]) for s in r.steps] == [
        ("v_89_00", "money"), ("v_1_234", "number"), ("sjo_to_lir", "text"), ("v_12_00", "money"), ("value", "text")]
    assert describe(r.steps[2]) == "read sjo_to_lir (field from '#q')"
    r.extract_next = True
    r.event({"type": "click", "target": T | {"fingerprint": {"tag": "span", "text": "$89.00"}}}, None, 0)
    assert r.steps[-1]["name"] == "v_89_00_2" and any("Reading this element" in n for n in r.notices)
    assert len(r.build().steps) == 6


def test_descriptions_and_names():
    assert describe({"type": "fill", "target": {"candidates": [{"kind": "label", "value": "^From$"}]}, "value": "BOS"}) \
        == "fill 'From' with 'BOS'"
    assert describe({"type": "fill", "target": T, "value": "{{ pw }}", "secret": True}) == "fill '#q' with a secret"
    assert describe({"type": "goto", "url": "https://x/"}) == "go to https://x/"
    assert describe({"type": "assert", "text_contains": "Total"}) == "check for 'Total'"
    assert describe({"type": "wait_for", "url_contains": "/r"}) == "wait for '/r'"
    assert describe({"type": "select", "target": T, "value": "L"}) == "choose 'L' in '#q'"
    assert describe({"type": "check", "target": T, "checked": False, "effect": True}) == \
        "untick '#q' (changes something: needs approval)"
    assert describe({"type": "press", "key": "Enter", "target": T}) == "press Enter in '#q'"
    assert describe({"type": "click", "target": {"candidates": [{"kind": "role", "value": "button",
                                                                 "name": "^Buy\\ now$"}]}}) == "click 'Buy now'"
    assert variable_name("Pass-Word") == "pass_word" and variable_name("!!!") == "secret"
    assert variable_name("2fa code") == "s_2fa_code"
    assert live._number("x") == 0 and live._number(1e9) == 10000 and live._number(-5) == -5


def test_draft_checks():
    d = draft()
    assert d.allows("https://shop.example.com/x") and not d.allows("https://evil.org/")
    with pytest.raises(ValueError):
        Draft("x", "https://evil.org/", ["shop.example.com"]).automation([{"type": "pause", "seconds": 1}], [])


class FakeLive:
    def __init__(self, user_id):
        self.id, self.user_id, self.closed, self.started = f"s{user_id}", user_id, False, False

    def start(self):
        self.started = True
        return self

    def close(self):
        self.closed = True


def test_registry_limits_and_owners():
    reg = LiveSessions(limit=1)
    a = reg.add(FakeLive(1))
    with pytest.raises(RuntimeError, match="Another recording"):
        reg.add(FakeLive(2))
    assert reg.get("s1", 1) is a and reg.get("s1", 2) is None and reg.active_for(1) is a
    a.closed = True
    assert reg.active_for(1) is None
    b = reg.add(FakeLive(2))
    reg.discard("s2")
    assert b.closed and reg.get("s2", 2) is None
    reg.discard("nope")
    c = reg.add(FakeLive(3))
    reg.close_all()
    assert c.closed


# ---------- a real live session ----------
def wait_until(check, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    raise AssertionError("timed out")


@pytest.fixture
def live_session(recsite, config, tmp_path, monkeypatch):
    from web_autopilot.settings import Settings
    test_config = dataclasses.replace(config, data_dir=tmp_path, profile="live-test")
    monkeypatch.setattr(live, "browser_config", lambda settings, a: test_config)
    s = LiveSession(Settings(data_dir=tmp_path), Draft("Rec", recsite.url + "/rec", ["127.0.0.1"]), 1)
    s.start()
    wait_until(lambda: s.snapshot()["state"] == "live" and s.frame() is not None)
    yield s
    s.close()


def click(s, name):
    x, y = POSITIONS[name]
    s.send({"t": "mouse", "kind": "move", "x": x, "y": y})
    s.send({"t": "mouse", "kind": "down", "x": x, "y": y, "button": "left"})
    s.send({"t": "mouse", "kind": "up", "x": x, "y": y, "button": "bogus"})


def type_text(s, text):
    for ch in text:
        s.send({"t": "key", "key": ch, "mods": ["Shift"] if ch.isupper() else []})


def test_recording_through_the_live_view(live_session, recsite):
    s = live_session
    seq, data, meta = s.frame()
    assert live.decode_frame(data)[:2] == b"\xff\xd8" and meta["w"] == 1366
    assert live.frame_message(s.frame())["t"] == "frame"
    click(s, "q")
    type_text(s, "Shoes")
    s.send({"t": "key", "key": "Backspace"})
    s.send({"t": "key", "key": "s"})
    click(s, "go")
    wait_until(lambda: len(s.snapshot()["steps"]) >= 2)
    click(s, "pw")
    type_text(s, "hunter2")
    s.send({"t": "text", "text": "!"})
    s.send({"t": "assert_text", "text": "Found Shoes"})
    s.send({"t": "assert_text", "text": "not there"})
    s.send({"t": "wait_text", "text": ""})
    click(s, "next")
    wait_until(lambda: any(step.startswith("wait for '/next'") for step in s.snapshot()["steps"]))
    s.send({"t": "wheel", "dx": 0, "dy": 200})
    s.send({"t": "key", "key": "Enter", "mods": ["Control", "Bogus"]})
    s.send({"t": "key", "key": "F13"})
    s.send({"t": "key", "key": " "})
    s.send({"t": "extract_next"})
    click(s, "go")
    wait_until(lambda: any(step.startswith("read ") for step in s.snapshot()["steps"]))
    s.send({"t": "goto", "url": "https://evil.example/"})
    s.send({"t": "goto", "url": recsite.url + "/rec"})
    s.send({"t": "wait_text", "text": "Find"})
    wait_until(lambda: s.snapshot()["steps"][-1] == "wait for 'Find'")
    snap = s.snapshot()
    assert snap["steps"][:4] == ["fill 'Search' with 'Shoes'", "click 'Find'", "check for 'Found Shoes'",
                                 "fill 'Password' with a secret"] or snap["steps"][:4] == [
        "fill 'Search' with 'Shoes'", "click 'Find'", "fill 'Password' with a secret", "check for 'Found Shoes'"]
    assert "hunter2" not in str(s.recording.steps)
    assert any("isn't on the page" in n for n in snap["notices"])
    assert any("allowed domains" in n for n in snap["notices"])
    automation = s.recording.build()
    types = [step.type for step in automation.steps]
    assert types.count("fill") == 2 and "click" in types and types[-2:] == ["goto", "wait_for"]


def test_leaving_the_allowed_domains_goes_back(live_session, recsite):
    s = live_session
    other = recsite.url.replace("127.0.0.1", "localhost")
    recsite.pages["/rec"] = f"<a href='{other}/home' style='position:absolute;left:20px;top:200px;font-size:24px'>Away</a>"
    s.send({"t": "goto", "url": recsite.url + "/rec"})
    wait_until(lambda: s.snapshot()["steps"][-1:] == [f"go to {recsite.url}/rec"])
    time.sleep(0.5)
    click(s, "next")
    wait_until(lambda: any("isn't in the allowed domains: going back" in n for n in s.snapshot()["notices"]))


def test_popups_are_followed_and_commands_are_checked(live_session, recsite):
    s = live_session
    recsite.pages["/rec"] = ("<a href=/next target=_blank style='position:absolute;left:20px;top:200px;"
                             "font-size:24px'>Open</a>")
    s.send({"t": "goto", "url": recsite.url + "/rec"})
    time.sleep(1)
    click(s, "next")
    wait_until(lambda: s.page.url.endswith("/next"))
    assert not s.send("bad") and not s.send({"no": "t"})
    s.send({"t": "back"})       # nothing to go back to in the popup: reported, not fatal
    wait_until(lambda: s.snapshot()["state"] == "live")


def test_start_failures_are_reported(recsite, config, tmp_path, monkeypatch):
    from web_autopilot.settings import Settings
    monkeypatch.setattr(live, "browser_config", lambda settings, a: dataclasses.replace(config, data_dir=tmp_path))
    recsite.pages["/rec"] = "<h1>Access denied</h1>"
    s = LiveSession(Settings(data_dir=tmp_path), Draft("Rec", recsite.url + "/rec", ["127.0.0.1"]), 1).start()
    wait_until(lambda: s.snapshot()["state"] == "closed")
    assert "blocked" in s.snapshot()["error"] and s.closed


def test_idle_sessions_close(recsite, config, tmp_path, monkeypatch):
    from web_autopilot.settings import Settings
    monkeypatch.setattr(live, "browser_config", lambda settings, a: dataclasses.replace(config, data_dir=tmp_path))
    monkeypatch.setattr(live, "IDLE_LIMIT", 0.5)
    s = LiveSession(Settings(data_dir=tmp_path), Draft("Rec", recsite.url + "/rec", ["127.0.0.1"]), 1).start()
    wait_until(lambda: s.snapshot()["state"] == "closed")
    assert any("without activity" in n for n in s.snapshot()["notices"])


def test_full_command_queue(recsite, tmp_path):
    from web_autopilot.settings import Settings
    s = LiveSession(Settings(data_dir=tmp_path), Draft("Rec", recsite.url + "/rec", ["127.0.0.1"]), 1)
    for _ in range(200):
        assert s.send({"t": "mouse"})
    assert not s.send({"t": "mouse"})
