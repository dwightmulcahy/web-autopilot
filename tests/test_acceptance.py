"""Acceptance: import, test run, schedule, scheduled runs with change detection and an email, run history and
exports, then a crash and restart on the same data folder. Real browsers against a local fixture site."""
import csv
import dataclasses
import io
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from web_autopilot import automations, db, scheduler, security
from web_autopilot.notify import transport as transport_module
from web_autopilot.settings import Settings
from web_autopilot.web.app import create_app

from .test_web_automations import PASSWORD, csrf, text, wait_for_run

PAGE = "<h1>Fares</h1><ul>{}</ul>"


def fares(*prices):
    return PAGE.format("".join(f"<li data-id={i}><b>Route {i}</b> <span>${p}</span></li>"
                               for i, p in enumerate(prices, 1)))


class FakeSmtp:
    sent: list = []

    def __init__(self, settings):
        pass

    def __call__(self, to, subject, text, html, key):
        FakeSmtp.sent.append((to, subject, text, key))
        return "sent", "fake"


@pytest.fixture
def setup(tmp_path, config, monkeypatch, site):
    monkeypatch.setattr(security, "_N", 2**10)
    monkeypatch.setattr(transport_module, "SmtpTransport", FakeSmtp)
    FakeSmtp.sent = []
    settings = Settings(data_dir=tmp_path / "data", cookie_secure=False, smtp_host="smtp.example.com",
                        smtp_user="bot@example.com", smtp_password="x", notify_recipients=("me@example.com",),
                        admin_email="me@example.com", base_url="https://ap.example.lan")
    monkeypatch.setattr(automations, "browser_config",
                        lambda st, a: dataclasses.replace(config, data_dir=settings.data_dir))
    site.pages["/fares"] = fares(89, 129)
    return settings, site


def client_for(settings):
    return TestClient(create_app(settings), base_url="http://testserver")


def sign_in(client, settings, first=False):
    if first:
        token = (settings.data_dir / "setup-token").read_text().strip()
        client.post("/setup", data={"token": token, "username": "dwight", "password": PASSWORD, "confirm": PASSWORD})
    else:
        client.post("/login", data={"username": "dwight", "password": PASSWORD})
    client.settings = settings


def test_full_lifecycle_with_restart(setup):
    settings, site = setup
    definition = {
        "name": "Fare watch", "start_url": site.url + "/fares", "allowed_domains": ["127.0.0.1"],
        "steps": [{"type": "extract", "name": "fares", "mode": "list", "row": "li", "key": ["id"],
                   "fields": [{"name": "id", "attribute": "data-id", "type": "integer"},
                              {"name": "route", "css": "b"}, {"name": "price", "css": "span", "type": "money"}]}],
        "notifications": [{"when": "changed", "dataset": "fares", "auto_send": True, "to": ["me@example.com"],
                           "conditions": [{"field": "price", "op": "lt", "value": 100}],
                           "subject": "{{ automation }}: {{ data.fares.summary }}",
                           "body": "{% for r in matches %}{{ r.route }} {{ r.price.amount }}\n{% endfor %}"}]}
    with client_for(settings) as app:
        sign_in(app, settings, first=True)
        page_url = app.post("/automations/import", data={"csrf": csrf(app), "definition": json.dumps(definition)},
                            follow_redirects=False).headers["location"]
        aid = int(page_url.rsplit("/", 1)[1])
        # a schedule needs a passing test run first
        form = {"csrf": csrf(app, page_url), "kind": "interval", "every_minutes": "15", "days": ["mon", "tue", "wed",
                "thu", "fri", "sat", "sun"], "grace_minutes": "60", "enabled": "on"}
        refused = app.post(page_url + "/schedule", data=form, follow_redirects=False).headers["location"]
        assert "test run" in text(app.get(refused))
        run_url = app.post(page_url + "/run", data={"csrf": csrf(app, page_url), "kind": "test"},
                           follow_redirects=False).headers["location"]
        assert wait_for_run(app, int(run_url.rsplit("/", 1)[1])) == "succeeded"
        assert "first run: 2 row(s)" in text(app.get(run_url))
        app.post(page_url + "/schedule", data=form)
        con = db.connect(settings.db_path)
        assert scheduler.get(con, aid)["enabled"] == 1
        # two scheduled runs: prices drop below 100 on the second
        w = app.app.state.scheduler
        w.stop()                        # drive it by hand from here
        start = datetime.now(timezone.utc) - timedelta(minutes=31)
        with db.transaction(con):
            con.execute("UPDATE schedules SET planned_until = ?, anchor = ?", (start.isoformat(), start.isoformat()))
        w.plan(con)
        for prices in ((89, 129), (79, 99)):
            site.pages["/fares"] = fares(*prices)
            job = w.work(con)
            assert job is not None
            run_id = con.execute("SELECT run_id FROM jobs WHERE id = ?", (job,)).fetchone()[0]
            assert wait_for_run(app, run_id) == "succeeded"
            for _ in range(200):
                w._reap(con)            # finish the job without starting the next
                if con.execute("SELECT status FROM jobs WHERE id = ?", (job,)).fetchone()[0] == "done":
                    break
                time.sleep(0.05)
        assert [r[0] for r in con.execute("SELECT status FROM jobs ORDER BY id")] == ["done", "done"]
        assert len(FakeSmtp.sent) == 1
        to, subject, body, key = FakeSmtp.sent[0]
        assert (to, subject) == ("me@example.com", "Fare watch: 2 changed") and body.split("\n") == [
            "Route 1 79.00", "Route 2 99.00", ""] and key.startswith("run:")
        # history, filters and exports
        runs_page = text(app.get("/runs?kind=scheduled"))
        assert runs_page.count('<span class="status succeeded">') == 2 and "Fare watch" in runs_page
        history = list(csv.reader(io.StringIO(app.get(f"/automations/{aid}/data/fares/history.csv").text)))
        assert history[0][:3] == ["run", "at", "id"] and "route" in history[0] and len(history) == 7
        # leave a run, a job and a message as a crash would
        crashed = automations.create_run(con, aid, "scheduled", {}, None)
        with db.transaction(con):
            con.execute("UPDATE runs SET status = 'running' WHERE id = ?", (crashed,))
            con.execute("INSERT INTO jobs(automation_id, occurrence_key, planned_for, due_at, status, run_id, "
                        "created_at, updated_at) VALUES (?, 'crash', 'x', 'x', 'leased', ?, 'x', 'x')", (aid, crashed))
            con.execute("UPDATE outbox SET status = 'sending'")
        con.close()
        app.app.state.runner.busy = lambda: True        # keep the shutting-down scheduler idle
    # restart on the same data
    with client_for(settings) as app:
        sign_in(app, settings)
        con = db.connect(settings.db_path)
        assert con.execute("SELECT status FROM runs WHERE id = ?", (crashed,)).fetchone()[0] == "interrupted"
        assert con.execute("SELECT status FROM jobs WHERE occurrence_key = 'crash'").fetchone()[0] == "interrupted"
        assert con.execute("SELECT status FROM outbox").fetchone()[0] == "uncertain"
        page = text(app.get(page_url))
        assert "Fare watch" in page and '<span class="status succeeded">on</span>' in page and "next: " in page
        assert "2 changed" in page and "uncertain" in text(app.get("/outbox"))
        assert "interrupted" in text(app.get("/runs"))
        con.close()
