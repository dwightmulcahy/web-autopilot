"""Extract steps in a real browser: field, list, table and JSON, typed values, failures and schema rules."""
import json

import pytest
from web_autopilot.engine import schema as s
from web_autopilot.engine.replay import Replay

FARES = """<h1>Fares</h1><p id=total>Total: <b>$1,234.50</b></p>
<a id=more href="/details?id=7" title="More info">details</a>
<ul id=list>
 <li class=fare data-id=1><span class=route>SJO-LIR</span> <span class=price>$89.00</span> <i class=stops>0</i></li>
 <li class=fare data-id=2><span class=route>SJO-PTY</span> <span class=price>$129.50</span> <i class=stops>1</i></li>
 <li class=fare data-id=3><span class=route>SJO-MIA</span> <span class=price>call</span> <i class=stops>1</i></li>
</ul>
<table id=t><thead><tr><th>Flight</th><th>Departs</th><th>Price (USD)</th></tr></thead>
<tbody><tr><td>2385</td><td>Mar 5, 2027</td><td>89.00</td></tr><tr><td>415</td><td>Mar 6, 2027</td><td>99</td></tr></tbody></table>
<table id=plain><tr><td>a</td><td>b</td><td>c</td></tr><tr><td>d</td></tr></table>
<script>fetch('/api/fares.json').then(r => r.json()).then(d => document.title = 'loaded ' + d.data.items.length)</script>"""
API = {"data": {"items": [{"code": "SJO-LIR", "price": {"total": "89.00"}, "seats": 4},
                          {"code": "SJO-PTY", "price": {"total": "129.5"}, "seats": None}]}}


def css(value):
    return {"candidates": [{"kind": "css", "value": value}]}


@pytest.fixture
def fares(site):
    site.pages["/fares"] = FARES
    site.json["/api/fares.json"] = json.dumps(API)
    return site


def run(session, site, steps):
    a = s.parse({"name": "fares", "start_url": site.url + "/fares", "allowed_domains": ["127.0.0.1"],
                 "steps": steps, "behavior": {"humanize": False}})
    return Replay(session, a, {}, lambda step, key: False).run()


def test_field_list_table_and_json(fares, session):
    result = run(session, fares, [
        {"type": "extract", "name": "total", "target": css("#total"),
         "fields": [{"name": "amount", "type": "money", "pattern": r"Total:\s*(.+)"}]},
        {"type": "extract", "name": "link", "target": css("#more"),
         "fields": [{"name": "url", "attribute": "href", "type": "url"}, {"name": "title", "attribute": "title"}]},
        {"type": "extract", "name": "fares", "mode": "list", "target": css("#list"), "row": "li.fare", "key": ["id"],
         "fields": [{"name": "id", "attribute": "data-id", "type": "integer"},
                    {"name": "route", "css": ".route"},
                    {"name": "price", "css": ".price", "type": "money", "required": False},
                    {"name": "stops", "css": ".stops", "type": "integer"},
                    {"name": "note", "css": ".note", "required": False}]},
        {"type": "extract", "name": "flights", "mode": "table", "target": css("#t"),
         "fields": [{"name": "departs", "type": "date"}, {"name": "price_usd", "type": "number"},
                    {"name": "flight", "type": "integer"}]},
        {"type": "extract", "name": "plain", "mode": "table", "target": css("#plain"), "min_rows": 2},
        {"type": "extract", "name": "api", "mode": "json", "url_contains": "/api/fares", "items": "data.items",
         "fields": [{"name": "code", "path": "code"}, {"name": "total", "path": "price.total", "type": "number"},
                    {"name": "seats", "path": "seats", "type": "integer", "required": False}]},
    ])
    assert result.status == "succeeded", result.message
    out = result.outputs
    assert out["total"] == [{"amount": {"amount": "1234.50", "currency": "USD"}}]
    assert out["link"] == [{"url": fares.url + "/details?id=7", "title": "More info"}]
    assert out["fares"] == [
        {"id": 1, "route": "SJO-LIR", "price": {"amount": "89.00", "currency": "USD"}, "stops": 0, "note": None},
        {"id": 2, "route": "SJO-PTY", "price": {"amount": "129.50", "currency": "USD"}, "stops": 1, "note": None},
        {"id": 3, "route": "SJO-MIA", "price": None, "stops": 1, "note": None}]
    assert out["flights"] == [{"flight": 2385, "departs": "2027-03-05", "price_usd": "89"},
                              {"flight": 415, "departs": "2027-03-06", "price_usd": "99"}]
    assert out["plain"] == [{"column_1": "a", "column_2": "b", "column_3": "c"},
                            {"column_1": "d", "column_2": None, "column_3": None}]
    assert out["api"] == [{"code": "SJO-LIR", "total": "89", "seats": 4},
                          {"code": "SJO-PTY", "total": "129.5", "seats": None}]
    assert [r.detail for r in result.steps][:3] == ["1 row(s)", "1 row(s)", "3 row(s)"]


def test_list_rows_on_the_whole_page_and_a_single_json_object(fares, session):
    result = run(session, fares, [
        {"type": "extract", "name": "routes", "mode": "list", "row": ".route", "fields": [{"name": "route"}]},
        {"type": "wait_for", "url_contains": "fares"},
        {"type": "extract", "name": "first", "mode": "json", "url_contains": "fares.json", "items": "data.items.0",
         "fields": [{"name": "code", "path": "code"}]},
        {"type": "extract", "name": "none", "mode": "list", "row": ".nothing", "min_rows": 0, "timeout": 1,
         "fields": [{"name": "x"}]},
    ])
    assert result.status == "succeeded", result.message
    assert [r["route"] for r in result.outputs["routes"]] == ["SJO-LIR", "SJO-PTY", "SJO-MIA"]
    assert result.outputs["first"] == [{"code": "SJO-LIR"}] and result.outputs["none"] == []


@pytest.mark.parametrize("step, message", [
    ({"mode": "list", "row": "li.fare", "fields": [{"name": "p", "css": ".price", "type": "money"}]},
     "row 3: p: no number"),
    ({"mode": "list", "row": "li.fare", "fields": [{"name": "n", "css": ".note"}]}, "row 1: n is missing"),
    ({"mode": "list", "row": "li.fare", "max_rows": 2, "fields": [{"name": "r", "css": ".route"}]}, "more than"),
    ({"mode": "list", "row": ".nothing", "fields": [{"name": "r"}]}, "at least 1"),
    ({"mode": "list", "row": "li.fare", "fields": [{"name": "r", "css": "!!bad"}]}, "is missing"),
    ({"mode": "table", "target": css("#t"), "fields": [{"name": "nope"}]}, "no column nope"),
    ({"mode": "table", "target": css("#t"), "min_rows": 3}, "at least 3"),
    ({"mode": "json", "url_contains": "nothing", "items": "", "fields": [{"name": "a", "path": "a"}]},
     "no loaded JSON"),
    ({"mode": "json", "url_contains": "fares.json", "items": "data.missing", "fields": [{"name": "a", "path": "a"}]},
     "isn't a list"),
    ({"mode": "field", "target": css("#total"), "fields": [{"name": "d", "type": "date"}]}, "not a date"),
])
def test_bad_data_fails_the_step(fares, session, step, message):
    steps = [{"type": "extract", "name": "x", "timeout": 2, **step}]
    result = run(session, fares, steps)
    assert result.status == "failed" and result.error_kind == "extraction", result.message
    assert message in result.message and result.outputs == {}


def test_page_errors_become_extraction_failures(fares, session, monkeypatch):
    from playwright.sync_api import Error

    from web_autopilot.engine import extract

    def boom(*a):
        raise Error("Target closed\nmore")
    monkeypatch.setattr(extract, "from_list", boom)
    result = run(session, fares, [{"type": "extract", "name": "x", "mode": "list", "row": "li",
                                   "fields": [{"name": "a"}]}])
    assert result.error_kind == "extraction" and "Target closed" in result.message


@pytest.mark.parametrize("step, error", [
    ({"mode": "field", "fields": [{"name": "a"}]}, "needs a target"),
    ({"mode": "list", "fields": [{"name": "a"}]}, "needs row"),
    ({"mode": "table"}, "needs a target"),
    ({"mode": "json", "fields": [{"name": "a", "path": "a"}]}, "needs url_contains"),
    ({"mode": "json", "url_contains": "x", "items": "", "fields": [{"name": "a"}]}, "need a path"),
    ({"mode": "list", "row": "li", "fields": [{"name": "a"}, {"name": "a"}]}, "unique"),
    ({"mode": "list", "row": "li", "fields": [{"name": "a"}], "key": ["b"]}, "unknown fields: b"),
    ({"mode": "list", "row": "li", "fields": [{"name": "a"}], "min_rows": 9, "max_rows": 2}, "min_rows"),
    ({"mode": "list", "row": "li", "fields": [{"name": "a", "pattern": "("}]}, "invalid pattern"),
    ({"mode": "list", "row": "li", "fields": [{"name": "a", "formats": ["%Q"]}]}, "unsupported"),
    ({"mode": "list", "row": "li", "fields": [{"name": "a", "attribute": "onclick"}]}, "attribute"),
])
def test_schema_rules(step, error):
    with pytest.raises(ValueError, match=error):
        s.parse({"name": "x", "start_url": "https://a.example/", "allowed_domains": ["a.example"],
                 "steps": [{"type": "extract", "name": "x", **step}]})


def test_dataset_names_must_differ():
    step = {"type": "extract", "name": "x", "mode": "list", "row": "li", "fields": [{"name": "a"}]}
    with pytest.raises(ValueError, match="different names"):
        s.parse({"name": "x", "start_url": "https://a.example/", "allowed_domains": ["a.example"],
                 "steps": [step, {**step, "id": "other"}]})
