"""End to end in real browsers: sign in, record a task through the live view, save it and test-run it.

The app runs in uvicorn on a local port; a second browser (the "viewer") uses its pages and live.js exactly
as a person would, so the WebSocket, CSP, coordinate mapping and the injected recorder all run for real.
"""
import dataclasses
import re
import socket
import threading
import time

import pytest
import uvicorn

from web_autopilot import automations, db, live, security
from web_autopilot.core import BrowserSession, EgressPolicy
from web_autopilot.settings import Settings
from web_autopilot.web.app import create_app

from .conftest import POSITIONS

PASSWORD = "correct horse battery"


@pytest.fixture
def server(tmp_path, config, monkeypatch, recsite):
    monkeypatch.setattr(security, "_N", 2**10)
    settings = Settings(data_dir=tmp_path / "data", cookie_secure=False)
    backend = dataclasses.replace(config, data_dir=settings.data_dir)
    monkeypatch.setattr(live, "browser_config", lambda s, a: dataclasses.replace(backend, profile="rec"))
    monkeypatch.setattr(automations, "browser_config", lambda s, a: backend)
    app = create_app(settings)
    con = db.connect(settings.db_path)
    with db.transaction(con):
        security.create_user(con, "dwight", PASSWORD, is_admin=True)
    con.close()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", settings, recsite
    srv.should_exit = True
    thread.join(10)


def test_record_save_and_test_run_in_the_browser(server, config, tmp_path):
    base, settings, site = server
    viewer_config = dataclasses.replace(config, data_dir=tmp_path / "viewer", profile="viewer",
                                        egress=EgressPolicy(test_hosts=("127.0.0.1",)))
    with BrowserSession(viewer_config, sleep=lambda s: None) as viewer:
        page = viewer.page
        console = []
        page.on("console", lambda m: console.append(m.text) if m.type in ("error", "warning") else None)
        page.goto(base + "/login")
        page.fill("input[name=username]", "dwight")
        page.fill("input[name=password]", PASSWORD)
        page.click("button:has-text('Sign in')")
        assert "Automations" in page.inner_text("main"), page.inner_text("body")
        page.click("text=Record new")
        page.fill("input[name=name]", "Shoe search")
        page.fill("input[name=start_url]", site.url + "/rec")
        page.click("button:has-text('Open the browser')")
        page.wait_for_url(re.compile(r"/record/"))
        # the app's CSP forbids eval, so waits use selectors, not wait_for_function
        try:
            page.wait_for_selector("#status:has-text('Recording')", timeout=20000)
        except Exception:
            raise AssertionError(f"status={page.inner_text('#status')!r} console={console}")
        page.wait_for_selector("#screen[src^='data:image/jpeg']")
        screen = page.locator("#screen")
        box = screen.bounding_box()

        def click(name):
            box = screen.bounding_box()
            x, y = POSITIONS[name]
            scale = box["width"] / 1366         # the picture keeps the page's proportions; it's 1366 CSS px wide
            page.mouse.click(box["x"] + x * scale, box["y"] + y * scale)
            page.wait_for_timeout(300)

        click("q")
        page.keyboard.type("Shoes", delay=60)
        click("go")
        click("pw")
        page.keyboard.type("hunter2-secret", delay=30)
        page.fill("#assert-text", "Found Shoes")
        page.click("button:has-text('Check text')")
        try:
            page.wait_for_selector("#steps li:nth-child(4)", timeout=15000)
        except Exception:
            raise AssertionError(f"steps={page.locator('#steps li').all_inner_texts()} "
                                 f"notices={page.locator('#notices li').all_inner_texts()} box={box}")
        steps = page.locator("#steps li").all_inner_texts()
        assert steps[0] == "fill 'Search' with 'Shoes'" and "click 'Find'" in steps
        assert "fill 'Password' with a secret" in steps and "check for 'Found Shoes'" in steps
        page.click("button:has-text('Save')")
        page.wait_for_url(re.compile(r"/automations/\d+\?saved=1"))
        assert "not tested" in page.inner_text("main")
        page.fill("input[name=var_pw]", "hunter2-secret")
        page.click("button:has-text('Test run')")
        page.wait_for_url(re.compile(r"/runs/\d+"))
        page.wait_for_selector("main p .status:text-matches('succeeded|failed|awaiting approval')", timeout=60000)
        assert "succeeded" in page.inner_text("main"), page.inner_text("main")
        assert not [c for c in console if "Content Security Policy" in c or "WebSocket" in c], console
    con = db.connect(settings.db_path)
    stored = con.execute("SELECT definition FROM automation_versions").fetchone()[0]
    con.close()
    assert "hunter2" not in stored and '"secret":true' in stored
