"""Value conversion, change detection and CSV/JSON export (no browser)."""
import csv
import io
import json

import pytest

from web_autopilot import export
from web_autopilot.engine import changes
from web_autopilot.engine.convert import ConversionError, convert, money, number
from web_autopilot.engine.extract import column_name, dig


@pytest.mark.parametrize("text, value", [
    ("1,234.50", "1234.50"), ("1.234,50", "1234.50"), ("$ 89", "89"), ("-3", "-3"), ("12%", "12"),
    ("0.125", "0.125"), ("1.234", "1234"), ("12,5", "12.5"), ("(45.00)", "-45"), ("1,000", "1000"),
    ("1.000.000", "1000000"), ("1,000,000.5", "1000000.5"), ("\u22127", "-7"), ("1000", "1000"),
])
def test_numbers(text, value):
    assert convert(text, "number") == value


@pytest.mark.parametrize("text, amount, currency", [
    ("$1,234.50", "1234.50", "USD"), ("1.234,50 €", "1234.50", "EUR"), ("₡ 5.000", "5000.00", "CRC"),
    ("MX$ 99", "99.00", "MXN"), ("120 SEK", "120.00", "SEK"), ("89", "89.00", None),
    ("=SUM(A1) $79", "79.00", "USD"), ("-$5.00", "-5.00", "USD"), ("$-5", "-5.00", "USD"),
    ("(45.00)", "-45.00", None), ("2 items for $30", "30.00", "USD"), ("30 USD incl. 2 taxes", "30.00", "USD"),
    ("save 10-20 $5", "5.00", "USD"),
])
def test_money(text, amount, currency):
    assert money(text) == {"amount": amount, "currency": currency}


@pytest.mark.parametrize("text, kind, kw, value", [
    ("  hello \n world ", "text", {}, "hello world"),
    ("7 left", "integer", {}, 7),
    ("Mar 5, 2027", "date", {}, "2027-03-05"),
    ("05.03.2027", "date", {"formats": ["%d.%m.%Y"]}, "2027-03-05"),
    ("2027-03-05T10:00:00Z", "date", {}, "2027-03-05"),
    ("/x?y=1", "url", {"base": "https://a.example/p/q"}, "https://a.example/x?y=1"),
    ("Sold out", "bool", {}, False), ("Yes", "bool", {}, True),
    ("Total: $12.00 (tax incl.)", "money", {"pattern": r"Total: (\S+)"}, {"amount": "12.00", "currency": "USD"}),
    ("Flight 2385", "integer", {"pattern": r"\d+"}, 2385), ("Flight 2385", "integer", {}, 2385),
])
def test_conversions(text, kind, kw, value):
    assert convert(text, kind, **kw) == value


@pytest.mark.parametrize("text, kind, kw", [
    ("none", "number", {}), ("1.5", "integer", {}), ("soon", "date", {}), ("javascript:alert(1)", "url", {}),
    ("maybe", "bool", {}), ("abc", "text", {"pattern": r"\d+"}), ("1", "colour", {}), ("1..2,3,4", "number", {}),
])
def test_bad_values_raise(text, kind, kw):
    with pytest.raises(ConversionError):
        convert(text, kind, **kw)


def test_money_without_a_number():
    with pytest.raises(ConversionError):
        money("$ call")


def test_number_is_decimal():
    assert str(number("0.10") + number("0.20")) == "0.30"


def test_column_names_and_paths():
    taken: set[str] = set()
    assert [column_name(h, i, taken) for i, h in enumerate(["Price (USD)", "Price (USD)", "", "1st", "x" * 60])] == \
        ["price_usd", "price_usd_2", "column_3", "c_1st", "x" * 40]
    data = {"a": {"b": [{"c": 1}, {"c": 2}]}}
    assert dig(data, "a.b.1.c") == 2 and dig(data, "") == data
    assert dig(data, "a.b.9.c") is None and dig(data, "a.x") is None and dig(data, "a.b.c") is None


def test_changes_by_key_and_by_content():
    old = [{"id": 1, "price": "10"}, {"id": 2, "price": "20"}, {"id": 3, "price": "30"}]
    new = [{"id": 1, "price": "10"}, {"id": 2, "price": "25"}, {"id": 4, "price": "40"}]
    diff = changes.compare(old, new, ["id"])
    assert diff["counts"] == {"added": 1, "removed": 1, "changed": 1, "unchanged": 1}
    assert diff["changed"] == [{"key": [2], "fields": {"price": ["20", "25"]}}]
    assert diff["added"] == [{"id": 4, "price": "40"}] and diff["removed"] == [{"id": 3, "price": "30"}]
    assert changes.summary(diff) == "1 added, 1 removed, 1 changed"
    by_content = changes.compare(old, new, [])
    assert by_content["counts"] == {"added": 2, "removed": 2, "changed": 0, "unchanged": 1}
    assert changes.summary(changes.compare(old, list(reversed(old)), [])) == "no changes"
    first = changes.compare(None, new, [])
    assert first == {"first": True, "rows": 3} and changes.summary(first) == "first run: 3 row(s)"


@pytest.mark.parametrize("value, cell", [
    ("=HYPERLINK(\"x\")", "'=HYPERLINK(\"x\")"), ("+1+1", "'+1+1"), ("@SUM(A1)", "'@SUM(A1)"),
    ("\tx", "'\tx"), ("-5", "-5"), ("-12.5", "-12.5"), ("-x", "'-x"), (None, ""), (True, "yes"), (False, "no"),
    (3, "3"), (["a"], '["a"]'), ("plain", "plain"),
])
def test_csv_cells_are_neutralised(value, cell):
    assert export.cell(value) == cell


def test_csv_and_json_exports():
    rows = [{"route": "SJO-LIR", "price": {"amount": "89.00", "currency": "USD"}},
            {"route": "=cmd", "price": None, "extra": 1}]
    parsed = list(csv.reader(io.StringIO(export.to_csv(rows))))
    assert parsed == [["route", "price.amount", "price.currency", "price", "extra"],
                      ["SJO-LIR", "89.00", "USD", "", ""], ["'=cmd", "", "", "", "1"]]
    history = [{"run_id": 2, "at": "t2", "rows": rows[:1]}, {"run_id": 1, "at": "t1", "rows": rows[:1]}]
    parsed = list(csv.reader(io.StringIO(export.history_csv(history))))
    assert parsed[0] == ["run", "at", "route", "price.amount", "price.currency"] and parsed[2][0] == "1"
    assert json.loads(export.to_json(rows)) == rows
