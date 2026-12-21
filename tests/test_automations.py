"""Storing automations and running them with a recorded history."""
import dataclasses
import json
import sqlite3

import pytest

from web_autopilot import __main__ as cli
from web_autopilot import automations, db
from web_autopilot.core import BrowserSession
from web_autopilot.engine import schema as s
from web_autopilot.settings import Settings, prepare_data_dir


@pytest.fixture
def app(tmp_path, config, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", browser_headless=True)
    prepare_data_dir(settings.data_dir)
    con = db.connect(settings.db_path)
    db.migrate(con)
    test_config = dataclasses.replace(config, data_dir=settings.data_dir)
    monkeypatch.setattr(automations, "browser_config", lambda st, a: test_config)
    return settings, con


def definition(site, **kw):
    data = {"name": "demo", "start_url": site.url + "/page", "allowed_domains": ["127.0.0.1"],
            "variables": [{"name": "term"}, {"name": "pw", "kind": "secret", "required": False}],
            "steps": [{"type": "fill", "target": {"candidates": [{"kind": "css", "value": "#q"}]}, "value": "{{ term }}"},
                      {"type": "click", "target": {"candidates": [{"kind": "css", "value": "#go"}]}, "effect": True}],
            "behavior": {"typos": False}}
    data.update(kw)
    return s.parse(data)


@pytest.fixture
def page(site):
    site.pages["/page"] = "<input id=q><button id=go onclick=\"document.title='went'\">Go</button>"
    return site


def test_versions_are_kept_and_immutable(app, page):
    settings, con = app
    a = definition(page)
    v1 = automations.save(con, a, "dwight")
    assert automations.save(con, a, "dwight").id == v1.id          # unchanged: same version
    v2 = automations.save(con, a.model_copy(update={"description": "changed"}), "dwight")
    assert (v1.version, v2.version) == (1, 2) and automations.latest(con, v1.automation_id).id == v2.id
    assert automations.version(con, v1.id).automation == a
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with db.transaction(con):
            con.execute("UPDATE automation_versions SET definition = '{}' WHERE id = ?", (v1.id,))
    assert automations.find(con, "demo") == automations.find(con, a.uuid) == automations.find(con, str(v1.automation_id))
    assert [r["name"] for r in automations.listing(con)] == ["demo"]
    for missing in (lambda: automations.find(con, "nope"), lambda: automations.latest(con, 99),
                    lambda: automations.version(con, 99), lambda: automations.approve_run(con, 99, "x")):
        with pytest.raises(LookupError):
            missing()


def test_a_run_is_recorded_and_approval_lets_it_finish(app, page):
    settings, con = app
    v = automations.save(con, definition(page), "dwight")
    run_id = automations.create_run(con, v.automation_id, "test", {"term": "shoes"}, "dwight")
    first = automations.execute(settings, run_id, {"pw": "s3cret-value"},
                                session_factory=lambda c: BrowserSession(c, sleep=lambda x: None))
    assert first.status == "awaiting_approval"
    run = con.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert run["status"] == "awaiting_approval" and json.loads(run["values_json"]) == {"term": "shoes"}
    steps = con.execute("SELECT status, screenshot FROM run_steps WHERE run_id = ? ORDER BY idx", (run_id,)).fetchall()
    assert [r["status"] for r in steps] == ["ok", "awaiting_approval"]
    assert (settings.data_dir / steps[1]["screenshot"]).exists()
    assert automations.approve_run(con, run_id, "dwight") == [v.automation.steps[1].id]
    assert automations.version(con, v.id).tested_at is None
    second = automations.create_run(con, v.automation_id, "test", {"term": "shoes"}, "dwight")
    assert automations.execute(settings, second).status == "succeeded"
    assert automations.version(con, v.id).tested_at is not None
    assert automations.revoke_approvals(con, v.id, "dwight") == 1
    third = automations.create_run(con, v.automation_id, "manual", {"term": "x"}, "dwight")
    assert automations.execute(settings, third).status == "awaiting_approval"


def test_missing_values_and_crashes_fail_the_run(app, page):
    settings, con = app
    v = automations.save(con, definition(page), "dwight")
    run_id = automations.create_run(con, v.automation_id, "manual", {}, None)
    assert automations.execute(settings, run_id).error_kind == "variables"

    def broken(config):
        raise RuntimeError("no browser")
    run_id = automations.create_run(con, v.automation_id, "manual", {"term": "x"}, None)
    result = automations.execute(settings, run_id, session_factory=broken)
    assert result.error_kind == "internal" and "no browser" in result.message
    assert automations._relative(settings.data_dir, "/etc/passwd") is None


def test_browser_config_comes_from_settings_and_the_automation(tmp_path, page):
    from web_autopilot.automations import browser_config
    a = definition(page, behavior={"window": [1440, 900]}, limits={"min_page_interval": 2})
    c = browser_config(Settings(data_dir=tmp_path, browser_sandbox=False, timezone="America/Costa_Rica"), a)
    assert (c.window, c.sandbox, c.timezone, c.min_page_interval) == ((1440, 900), False, "America/Costa_Rica", 2)
    assert c.profile == f"auto-{a.uuid[:16]}" and c.egress is not None


def test_cli_import_export_list_run_and_approve(app, page, tmp_path, monkeypatch, capsys):
    settings, con = app
    monkeypatch.setattr(cli, "_settings", lambda: settings)
    monkeypatch.setattr(cli, "setup_logging", lambda st: None)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "s3cret-pw")
    path = tmp_path / "demo.json"
    path.write_text(definition(page).canonical_json())
    assert cli.main(["import", str(path)]) == 0 and "version 1" in capsys.readouterr().out
    (tmp_path / "bad.json").write_text('{"name": 1}')
    assert cli.main(["import", str(tmp_path / "bad.json")]) == 1
    assert cli.main(["list"]) == 0 and "demo  v1" in capsys.readouterr().out
    assert cli.main(["export", "demo"]) == 0 and json.loads(capsys.readouterr().out)["name"] == "demo"
    assert cli.main(["export", "nope"]) == 1
    assert cli.main(["run", "demo", "--var", "nope"]) == 2
    assert cli.main(["run", "nope"]) == 1
    assert cli.main(["run", "demo", "--test", "--var", "term=hi", "--secret", "pw"]) == 1
    out = capsys.readouterr().out
    assert "awaiting_approval" in out and "web-autopilot approve" in out
    run_id = int(out.split("Approve with: web-autopilot approve ")[1].split()[0])
    assert cli.main(["approve", str(run_id)]) == 0 and "approved 1 step" in capsys.readouterr().out
    assert cli.main(["approve", "999"]) == 1
    assert cli.main(["run", "demo", "--var", "term=hi"]) == 0


def test_outputs_are_stored_and_compared_with_the_previous_run(app, site):
    settings, con = app
    site.pages["/list"] = "<ul><li data-id=1>SJO $89</li><li data-id=2>PTY $129</li></ul>"
    a = s.parse({"name": "prices", "start_url": site.url + "/list", "allowed_domains": ["127.0.0.1"],
                 "steps": [{"type": "extract", "name": "fares", "mode": "list", "row": "li", "key": ["id"],
                            "fields": [{"name": "id", "attribute": "data-id", "type": "integer"},
                                       {"name": "price", "type": "money"}]}]})
    v = automations.save(con, a, "dwight")

    def go():
        run_id = automations.create_run(con, v.automation_id, "manual", {}, None)
        assert automations.execute(settings, run_id).status == "succeeded"
        return run_id
    first = go()
    assert automations.outputs_of(con, first)[0]["summary"] == "first run: 2 row(s)"
    site.pages["/list"] = "<ul><li data-id=1>SJO $79</li><li data-id=3>MIA $199</li></ul>"
    second = go()
    out = automations.outputs_of(con, second)[0]
    assert out["count"] == 2 and out["summary"] == "1 added, 1 removed, 1 changed"
    assert out["changes"]["changed"] == [{"key": [1], "fields": {"price": [{"amount": "89.00", "currency": "USD"},
                                                                             {"amount": "79.00", "currency": "USD"}]}}]
    assert automations.datasets(con, v.automation_id) == [
        {"name": "fares", "run_id": second, "count": 2, "at": out_at(con, second), "summary": out["summary"]}]
    assert [h["run_id"] for h in automations.history(con, v.automation_id, "fares")] == [second, first]
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with db.transaction(con):
            con.execute("UPDATE run_outputs SET rows = '[]' WHERE run_id = ?", (first,))
    site.pages["/list"] = "<p>nothing</p>"
    run_id = automations.create_run(con, v.automation_id, "manual", {}, None)
    assert automations.execute(settings, run_id).error_kind == "extraction"
    assert automations.outputs_of(con, run_id) == []


def out_at(con, run_id):
    return con.execute("SELECT created_at FROM run_outputs WHERE run_id = ?", (run_id,)).fetchone()[0]


def test_notifications_are_sent_after_a_run(app, site, monkeypatch):
    settings, con = app
    settings = dataclasses.replace(settings, notify_recipients=("me@example.com",))
    site.pages["/list"] = "<ul><li>SJO $89</li></ul>"
    a = s.parse({"name": "notify", "start_url": site.url + "/list", "allowed_domains": ["127.0.0.1"],
                 "steps": [{"type": "extract", "name": "fares", "mode": "list", "row": "li",
                            "fields": [{"name": "price", "type": "money"}]}],
                 "notifications": [{"when": "succeeded", "to": ["me@example.com"], "auto_send": True,
                                    "subject": "{{ data.fares.count }} fare(s)", "body": "{{ data.fares.rows[0].price.amount }}"}]})
    v = automations.save(con, a, "dwight")
    sent = []
    run_id = automations.create_run(con, v.automation_id, "manual", {}, None)
    automations.execute(settings, run_id, transport=lambda *m: sent.append(m) or ("sent", "fake"))
    assert [(m[0], m[1], m[2]) for m in sent] == [("me@example.com", "1 fare(s)", "89.00")]
    run_id = automations.create_run(con, v.automation_id, "manual", {}, None)
    automations.execute(settings, run_id)          # SMTP not set up: recorded as failed, the run still succeeds
    assert con.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()[0] == "succeeded"
    assert con.execute("SELECT status FROM outbox WHERE run_id = ?", (run_id,)).fetchone()[0] == "failed"
    from web_autopilot.notify import outbox
    monkeypatch.setattr(outbox, "queue_for_run", lambda *a: 1 / 0)
    run_id = automations.create_run(con, v.automation_id, "manual", {}, None)
    assert automations.execute(settings, run_id).status == "succeeded"
