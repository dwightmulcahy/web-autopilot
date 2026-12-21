"""Automation pages through FastAPI's test client, with real browsers behind recording and runs."""
import dataclasses
import html
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from web_autopilot import automations, db, live, security
from web_autopilot.engine import schema
from web_autopilot.settings import Settings
from web_autopilot.web.app import create_app

from .conftest import POSITIONS

PASSWORD = "correct horse battery"


@pytest.fixture
def app(tmp_path, config, monkeypatch, recsite):
    monkeypatch.setattr(security, "_N", 2**10)
    settings = Settings(data_dir=tmp_path / "data", cookie_secure=False)
    test_config = dataclasses.replace(config, data_dir=settings.data_dir)
    monkeypatch.setattr(live, "browser_config", lambda s, a: dataclasses.replace(test_config, profile="rec"))
    monkeypatch.setattr(automations, "browser_config", lambda s, a: test_config)
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        token = (settings.data_dir / "setup-token").read_text().strip()
        client.post("/setup", data={"token": token, "username": "dwight", "password": PASSWORD, "confirm": PASSWORD})
        client.settings, client.site = settings, recsite
        yield client


def csrf(client, path="/"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).text).group(1)


def text(response):
    return html.unescape(response.text)


def definition(site, **kw):
    data = {"name": "Find shoes", "start_url": site.url + "/rec", "allowed_domains": ["127.0.0.1"],
            "variables": [{"name": "term", "default": "shoes"}, {"name": "pw", "kind": "secret", "required": False}],
            "steps": [{"type": "fill", "target": {"candidates": [{"kind": "css", "value": "#q"}]}, "value": "{{ term }}"},
                      {"type": "click", "target": {"candidates": [{"kind": "css", "value": "#go"}]}, "effect": True},
                      {"type": "assert", "text_contains": "Found {{ term }}"}],
            "behavior": {"typos": False}}
    data.update(kw)
    return json.dumps(data)


def wait_for_run(client, run_id, timeout=60):
    end = time.monotonic() + timeout
    con = db.connect(client.settings.db_path)
    try:
        while time.monotonic() < end:
            status = con.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()[0]
            if status not in ("queued", "running"):
                return status
            time.sleep(0.2)
    finally:
        con.close()
    raise AssertionError("run didn't finish")


def import_(client, data):
    return client.post("/automations/import", data={"csrf": csrf(client), "definition": data}, follow_redirects=False)


def test_empty_list_and_pages_need_sign_in(app):
    assert "No automations yet" in app.get("/").text
    assert TestClient(app.app).get("/automations/new", follow_redirects=False).status_code == 303


def test_import_view_edit_export(app):
    bad = import_(app, '{"name": "x"}')
    assert bad.status_code == 400 and "start_url" in text(bad)
    response = import_(app, definition(app.site))
    assert response.status_code == 303
    page_url = response.headers["location"]
    page = text(app.get(page_url))
    assert "Find shoes" in page and "not tested" in page and "click '#go' (changes something" in page
    assert "Find shoes" in app.get("/").text
    exported = app.get(page_url + "/export")
    assert exported.headers["content-disposition"] == 'attachment; filename="Find shoes v1.json"'
    data = exported.json()
    edit_csrf = csrf(app, page_url + "/edit")
    assert app.post(page_url + "/edit", data={"csrf": edit_csrf, "definition": "{"}).status_code == 400
    other = json.loads(definition(app.site))
    assert "can't change" in text(app.post(page_url + "/edit", data={"csrf": edit_csrf, "definition": json.dumps(other)}))
    data["description"] = "now with a description"
    saved = app.post(page_url + "/edit", data={"csrf": edit_csrf, "definition": json.dumps(data)}, follow_redirects=False)
    assert saved.headers["location"].endswith("?saved=1") and "v2" in app.get(page_url).text
    same = app.post(page_url + "/edit", data={"csrf": edit_csrf, "definition": json.dumps(data)}, follow_redirects=False)
    assert not same.headers["location"].endswith("?saved=1")
    assert app.get("/automations/999").status_code == 404
    assert app.post(page_url + "/edit", data={"csrf": "forged", "definition": "{}"}).status_code == 403


def test_test_run_approval_and_rerun(app):
    page_url = import_(app, definition(app.site)).headers["location"]
    form = {"csrf": csrf(app, page_url), "kind": "test", "var_term": "boots", "var_pw": "s3cret!"}
    run_url = app.post(page_url + "/run", data=form, follow_redirects=False).headers["location"]
    run_id = int(run_url.rsplit("/", 1)[1])
    assert wait_for_run(app, run_id) == "awaiting_approval"
    page = text(app.get(run_url))
    assert "Approve and allow" in page and "/artifacts/shots/" in page and "s3cret" not in page
    shot = re.search(r'src="(/artifacts/[^"]+)"', page).group(1)
    assert app.get(shot).headers["content-type"] == "image/png"
    app.post(run_url + "/approve", data={"csrf": csrf(app)})
    again = app.post(page_url + "/run", data=form, follow_redirects=False).headers["location"]
    assert wait_for_run(app, int(again.rsplit("/", 1)[1])) == "succeeded"
    assert "tested" in app.get(page_url).text and "boots" not in json.dumps(app.get(page_url + "/export").json())
    manual = app.post(page_url + "/run", data={"csrf": csrf(app), "kind": "manual"}, follow_redirects=False)
    assert wait_for_run(app, int(manual.headers["location"].rsplit("/", 1)[1])) == "succeeded"
    assert app.get("/runs/999").status_code == 404


def test_cancel_a_running_run(app):
    data = json.loads(definition(app.site))
    data["steps"] = [{"type": "wait_for", "text": "never appears", "timeout": 20}]
    page_url = import_(app, json.dumps(data)).headers["location"]
    run_url = app.post(page_url + "/run", data={"csrf": csrf(app, page_url), "kind": "test"},
                       follow_redirects=False).headers["location"]
    assert 'http-equiv="refresh"' in app.get(run_url).text
    app.post(run_url + "/cancel", data={"csrf": csrf(app)})
    assert wait_for_run(app, int(run_url.rsplit("/", 1)[1])) in ("failed", "cancelled")


@pytest.mark.parametrize("path", ["/artifacts/../app.db", "/artifacts/profiles/x.png", "/artifacts/shots/none.png",
                                  "/artifacts/shots/../secret.key", "/artifacts/events.db"])
def test_artifacts_are_limited_to_screenshots(app, path):
    (app.settings.data_dir / "profiles").mkdir(exist_ok=True)
    (app.settings.data_dir / "profiles" / "x.png").write_bytes(b"png")
    assert app.get(path).status_code == 404


def test_new_recording_validation(app):
    page = app.post("/automations/new", data={"csrf": csrf(app), "name": "x", "start_url": "ftp://x/"})
    assert page.status_code == 400 and "http(s)" in text(page)
    page = app.post("/automations/new", data={"csrf": csrf(app), "name": "x", "start_url": "https://a.example/",
                                              "domains": "b.example"})
    assert page.status_code == 400 and "start_url" in text(page)
    assert app.get("/record/nope").status_code == 404


def test_record_save_through_the_websocket(app):
    site = app.site
    response = app.post("/automations/new", data={"csrf": csrf(app), "name": "Recorded", "start_url": site.url + "/rec"},
                        follow_redirects=False)
    record_url = response.headers["location"]
    sid = record_url.rsplit("/", 1)[1]
    assert "Recording: Recorded" in app.get(record_url).text and "recording is open" in app.get("/").text
    blocked = app.post("/automations/new", data={"csrf": csrf(app), "name": "two", "start_url": site.url + "/rec"})
    assert "Another recording" in text(blocked)
    with app.websocket_connect(f"/record/{sid}/ws", headers={"origin": "http://testserver"}) as ws:
        seen = set()
        while not {"frame", "live"} <= seen:
            m = ws.receive_json()
            seen.add(m["t"])
            if m["t"] == "state" and m["state"] == "live":
                seen.add("live")
        x, y = POSITIONS["q"]
        for kind in ("down", "up"):
            ws.send_json({"t": "mouse", "kind": kind, "x": x, "y": y})
        for ch in "abc":
            ws.send_json({"t": "key", "key": ch})
        ws.send_text("not json")
        ws.send_text("x" * 5000)
        x, y = POSITIONS["go"]
        for kind in ("down", "up"):
            ws.send_json({"t": "mouse", "kind": kind, "x": x, "y": y})
        steps = []
        while len(steps) < 2:
            m = ws.receive_json()
            if m["t"] == "state":
                steps = m["steps"]
                assert m["control"] is True
    assert steps == ["fill 'Search' with 'abc'", "click 'Find'"]
    saved = app.post(f"/record/{sid}/save", data={"csrf": csrf(app)}, follow_redirects=False)
    assert "?saved=1" in saved.headers["location"]
    assert "fill 'Search' with 'abc'" in text(app.get(saved.headers["location"]))
    assert app.get(record_url).status_code == 404


def test_saving_an_empty_recording_and_discarding(app):
    site = app.site
    sid = app.post("/automations/new", data={"csrf": csrf(app), "start_url": site.url + "/rec"},
                   follow_redirects=False).headers["location"].rsplit("/", 1)[1]
    assert app.post(f"/record/{sid}/save", data={"csrf": csrf(app)}, follow_redirects=False).headers["location"] \
        == f"/record/{sid}"
    deadline = time.monotonic() + 10
    while "Nothing was recorded" not in str(app.app.state.live_sessions.get(sid, 1).snapshot()["notices"]):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert app.post(f"/record/{sid}/discard", data={"csrf": csrf(app)}, follow_redirects=False).headers["location"] == "/"
    assert app.post(f"/record/{sid}/discard", data={"csrf": csrf(app)}).status_code == 404


def test_websocket_refusals(app):
    sid = app.post("/automations/new", data={"csrf": csrf(app), "start_url": app.site.url + "/rec"},
                   follow_redirects=False).headers["location"].rsplit("/", 1)[1]
    from starlette.websockets import WebSocketDisconnect
    for headers, client in (({"origin": "https://evil.example"}, app), ({}, app),
                            ({"origin": "http://testserver"}, TestClient(app.app))):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"/record/{sid}/ws", headers=headers) as ws:
                ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with app.websocket_connect("/record/nope/ws", headers={"origin": "http://testserver"}) as ws:
            ws.receive_json()
    with app.websocket_connect(f"/record/{sid}/ws", headers={"origin": "http://testserver"}) as first:
        first.receive_json()
        with app.websocket_connect(f"/record/{sid}/ws", headers={"origin": "http://testserver"}) as second:
            second.receive_json()
            assert app.app.state.live_sessions.get(sid, 1).controller is not None
    app.app.state.live_sessions.discard(sid)


def test_interrupted_runs_are_marked_at_start_up(tmp_path, monkeypatch):
    from web_autopilot.web.runs import recover
    monkeypatch.setattr(security, "_N", 2**10)
    settings = Settings(data_dir=tmp_path)
    with TestClient(create_app(settings)):
        pass
    con = db.connect(settings.db_path)
    v = automations.save(con, schema.parse(definition(type("S", (), {"url": "https://x.example"})(),
                                                      allowed_domains=["x.example"])), "t")
    run_id = automations.create_run(con, v.automation_id, "manual", {}, "t")
    assert recover(settings) == 1
    assert con.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()[0] == "interrupted"
    assert recover(settings) == 0


def test_runner_cancel_of_unknown_run(tmp_path):
    from web_autopilot.web.runs import Runner
    runner = Runner(Settings(data_dir=tmp_path), execute=lambda *a, **kw: "done")
    assert runner.submit(1, {}).result(5) == "done" and runner.cancel(1) is False
    runner.shutdown()


def test_data_tables_changes_and_exports(app):
    app.site.pages["/fares"] = "<ul><li data-id=1>=SUM(A1) $89</li><li data-id=2>PTY $129</li></ul>"
    data = json.loads(definition(app.site, start_url=app.site.url + "/fares", variables=[]))
    data["steps"] = [{"type": "extract", "name": "fares", "mode": "list", "row": "li", "key": ["id"],
                      "fields": [{"name": "id", "attribute": "data-id", "type": "integer"},
                                 {"name": "label", "pattern": r"^(\S+)"}, {"name": "price", "type": "money"}]}]
    page_url = import_(app, json.dumps(data)).headers["location"]
    base = page_url + "/data/fares"
    assert app.get(base + ".csv").status_code == 404

    def run_once():
        url = app.post(page_url + "/run", data={"csrf": csrf(app, page_url), "kind": "test"},
                       follow_redirects=False).headers["location"]
        assert wait_for_run(app, int(url.rsplit("/", 1)[1])) == "succeeded"
        return text(app.get(url))
    assert "first run: 2 row(s)" in run_once()
    app.site.pages["/fares"] = "<ul><li data-id=1>=SUM(A1) $79</li><li data-id=2>PTY $129</li></ul>"
    page = run_once()
    assert "1 changed" in page and "What changed" in page and "price.amount" in page
    assert "1 changed" in text(app.get(page_url)) and "/data/fares/history.csv" in app.get(page_url).text
    latest = app.get(base + ".csv")
    assert latest.headers["content-disposition"] == 'attachment; filename="fares.csv"'
    assert latest.text.splitlines()[:2] == ["id,label,price.amount,price.currency", "1,'=SUM(A1),79.00,USD"]
    assert app.get(base + ".json").json()["rows"][0]["price"]["amount"] == "79.00"
    history = app.get(base + "/history.csv").text.splitlines()
    assert len(history) == 5 and history[0].startswith("run,at,id")
    assert len(app.get(base + "/history.json").json()) == 2
    for bad in (base + ".xml", base + "/history.xml", page_url + "/data/Bad-Name.csv", page_url + "/data/none.json"):
        assert app.get(bad).status_code == 404


def test_outbox_pages_and_actions(app, tmp_path):
    data = json.loads(definition(app.site, variables=[], steps=[{"type": "assert", "text_contains": "Find"}]))
    data["notifications"] = [{"when": "succeeded", "to": ["me@example.com"], "subject": "Done {{ run.id }}",
                              "body": "<script>x</script> {{ automation }}"}]
    page_url = import_(app, json.dumps(data)).headers["location"]
    assert "after approval in the outbox" in text(app.get(page_url))
    run_url = app.post(page_url + "/run", data={"csrf": csrf(app, page_url), "kind": "manual"},
                       follow_redirects=False).headers["location"]
    assert wait_for_run(app, int(run_url.rsplit("/", 1)[1])) == "succeeded"
    assert "refused" in app.get(run_url).text            # me@example.com isn't an allowed recipient here
    page = app.get("/outbox").text
    assert "Email isn't set up" in page and "none (set WA_NOTIFY_RECIPIENTS)" in page and "Done" in page
    message = app.get("/outbox/1").text
    assert "&lt;script&gt;" in message and "<script>x" not in message and "/outbox/1/discard" not in message
    assert app.post("/outbox/1/send", data={"csrf": csrf(app)}).status_code == 409
    assert app.post("/outbox/1/explode", data={"csrf": csrf(app)}).status_code == 404
    assert app.post("/outbox/9/send", data={"csrf": csrf(app)}).status_code == 404
    assert app.get("/outbox/9").status_code == 404
    assert app.post("/outbox-test", data={"csrf": csrf(app)}).status_code == 409


def test_outbox_send_and_test_email(tmp_path, monkeypatch, config, recsite):
    monkeypatch.setattr(security, "_N", 2**10)
    settings = Settings(data_dir=tmp_path / "data", cookie_secure=False, notify_recipients=("me@example.com",),
                        admin_email="me@example.com")
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        token = (settings.data_dir / "setup-token").read_text().strip()
        client.post("/setup", data={"token": token, "username": "dwight", "password": PASSWORD, "confirm": PASSWORD})
        sent = []
        from web_autopilot.notify import outbox
        monkeypatch.setattr(outbox, "deliver", lambda con, i, t: sent.append(i) or "sent")
        assert client.post("/outbox-test", data={"csrf": csrf(client)}, follow_redirects=False).status_code == 303
        page = client.get("/outbox?sent=1").text
        assert "Test email queued" in page and "Alerts go to me@example.com" in page
        for _ in range(50):
            if sent:
                break
            time.sleep(0.05)
        assert sent == [1]
        con = db.connect(settings.db_path)
        a = automations.save(con, schema.parse(definition(recsite, notifications=[
            {"when": "always", "to": ["me@example.com"], "subject": "x", "body": "y"}])), "dwight")
        run_id = automations.create_run(con, a.automation_id, "manual", {}, None)
        with db.transaction(con):
            con.execute("UPDATE runs SET status = 'succeeded' WHERE id = ?", (run_id,))
        outbox.queue_for_run(con, settings, run_id)
        mid = con.execute("SELECT id FROM outbox WHERE run_id = ?", (run_id,)).fetchone()[0]
        assert client.post(f"/outbox/{mid}/send", data={"csrf": csrf(client)}, follow_redirects=False).status_code == 303
        for _ in range(50):
            if mid in sent:
                break
            time.sleep(0.05)
        assert mid in sent
        assert client.post(f"/outbox/{mid}/discard", data={"csrf": csrf(client)}).status_code == 409   # queued now
        con.close()


def test_schedule_form_resume_and_cancel(app):
    from web_autopilot import scheduler
    page_url = import_(app, definition(app.site, variables=[{"name": "term", "default": "shoes"}]))\
        .headers["location"]
    aid = int(page_url.rsplit("/", 1)[1])
    form = {"csrf": csrf(app, page_url), "kind": "daily", "times": "07:30, 18:00", "days": ["mon", "fri"],
            "timezone": "America/Costa_Rica", "jitter_minutes": "5", "grace_minutes": "30", "enabled": "on"}
    response = app.post(page_url + "/schedule", data=form, follow_redirects=False)
    assert "schedule_error=" in response.headers["location"]
    assert "hasn't passed a test run" in text(app.get(response.headers["location"]))
    assert "Can't run on a schedule yet" in text(app.get(page_url))
    bad = app.post(page_url + "/schedule", data={**form, "times": "", "every_minutes": "x"}, follow_redirects=False)
    assert "at least one time" in text(app.get(bad.headers["location"]))
    con = db.connect(app.settings.db_path)
    with db.transaction(con):
        con.execute("UPDATE automation_versions SET tested_at = 'x' WHERE automation_id = ?", (aid,))
    app.post(page_url + "/schedule", data=form)
    page = text(app.get(page_url))
    assert "at 07:30, 18:00, Mon, Fri, ±5 min (America/Costa_Rica)" in page and "next: " in page
    with db.transaction(con):
        con.execute("UPDATE schedules SET paused_reason = 'run 1 was blocked: review'")
        con.execute("INSERT INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, created_at, "
                    "updated_at) VALUES (?, 'k', '2027-01-01T00:00:00+00:00', 'x', 'pending', 'x', 'x')", (aid,))
    assert "I've checked: resume" in text(app.get(page_url))
    app.post(page_url + "/schedule/resume", data={"csrf": csrf(app)})
    assert scheduler.get(con, aid)["paused_reason"] is None
    app.post("/jobs/1/cancel", data={"csrf": csrf(app)})
    assert con.execute("SELECT status FROM jobs WHERE id = 1").fetchone()[0] == "cancelled"
    with db.transaction(con):
        con.execute("UPDATE jobs SET status = 'leased', run_id = NULL WHERE id = 1")
    assert app.post("/jobs/1/cancel", data={"csrf": csrf(app)}, follow_redirects=False).status_code == 303
    assert app.post("/jobs/9/cancel", data={"csrf": csrf(app)}).status_code == 404
    assert app.post("/automations/99/schedule", data={"csrf": csrf(app)}).status_code == 404
    con.close()


def test_a_scheduled_run_goes_through_the_runner(app):
    from datetime import datetime, timedelta, timezone
    page_url = import_(app, definition(app.site, variables=[], steps=[{"type": "assert", "text_contains": "Find"}]))\
        .headers["location"]
    aid = int(page_url.rsplit("/", 1)[1])
    con = db.connect(app.settings.db_path)
    with db.transaction(con):
        con.execute("UPDATE automation_versions SET tested_at = 'x' WHERE automation_id = ?", (aid,))
    from web_autopilot import scheduler
    start = datetime.now(timezone.utc) - timedelta(minutes=16)
    scheduler.save(con, aid, scheduler.Schedule(kind="interval", every_minutes=15), True, "dwight", now=start)
    w = app.app.state.scheduler
    w.plan(con)
    assert w.work(con) is not None
    run_id = con.execute("SELECT run_id FROM jobs").fetchone()[0]
    assert wait_for_run(app, run_id) == "succeeded"
    for _ in range(100):
        w.work(con)
        if con.execute("SELECT status FROM jobs").fetchone()[0] == "done":
            break
        time.sleep(0.05)
    assert con.execute("SELECT status, detail FROM jobs").fetchone()[:] == ("done", "run succeeded")
    con.close()


def test_run_history_filters_and_pages(app):
    page_url = import_(app, definition(app.site)).headers["location"]
    aid = int(page_url.rsplit("/", 1)[1])
    con = db.connect(app.settings.db_path)
    ids = [automations.create_run(con, aid, "scheduled" if i % 2 else "manual", {}, None) for i in range(55)]
    with db.transaction(con):
        con.execute("UPDATE runs SET status = 'failed', error_kind = 'timeout' WHERE id = ?", (ids[0],))
    con.close()
    first = text(app.get("/runs"))
    assert first.count('href="/runs/') == 50 and f"/runs?before={ids[5]}" in first
    assert text(app.get(f"/runs?before={ids[5]}")).count('href="/runs/') == 5
    failed = text(app.get(f"/runs?status=failed&automation={aid}"))
    assert failed.count('href="/runs/') == 1 and "timeout" in failed
    scheduled = text(app.get("/runs?kind=scheduled&status=bogus&automation=x"))
    assert scheduled.count('href="/runs/') == 27 and "/runs?before=" not in scheduled
    assert "No runs match" in text(app.get("/runs?automation=999"))
