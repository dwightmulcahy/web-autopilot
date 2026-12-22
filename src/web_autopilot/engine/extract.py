"""Read data from the page (or from JSON it already loaded) and convert it. Page content is data only."""
import json
import re
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from .convert import ConversionError, convert
from .schema import Extract, ValueField
from .variables import NAME

READ_JS = """(rows, spec) => rows.slice(0, spec.max).map(row => Object.fromEntries(spec.fields.map(f => {
  let el = row;
  if (f.css) { try { el = row.querySelector(f.css); } catch (e) { el = null; } }
  if (!el) return [f.name, null];
  let v = f.attr === 'text' ? el.innerText : f.attr === 'value' ? el.value : el.getAttribute(f.attr);
  return [f.name, v == null ? null : String(v).slice(0, 5000)];
})))"""
TABLE_JS = """(t, max) => {
  const rows = Array.from(t.rows);
  let head = t.tHead && t.tHead.rows.length ? t.tHead.rows[0] : rows.find(r => r.querySelector('th')) || null;
  const body = rows.filter(r => r !== head && !(t.tHead && t.tHead.contains(r)));
  const cells = r => Array.from(r.cells).map(c => (c.innerText || '').slice(0, 5000));
  return { headers: head ? cells(head) : [], rows: body.slice(0, max).map(cells), total: body.length };
}"""


class ExtractionFailed(Exception):
    pass


def column_name(header: str, index: int, taken: set[str]) -> str:
    name = re.sub(r"[^a-z0-9]+", "_", header.lower()).strip("_")[:40] or f"column_{index + 1}"
    if not re.match(NAME, name):
        name = f"c_{name}"[:40]
    base, n = name, 2
    while name in taken:
        name = f"{base[:36]}_{n}"
        n += 1
    taken.add(name)
    return name


def _convert_row(raw: dict[str, Any], fields: list[ValueField], base: str, row_no: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields:
        value = raw.get(f.name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if f.required:
                raise ExtractionFailed(f"row {row_no}: {f.name} is missing")
            out[f.name] = None
            continue
        try:
            out[f.name] = convert(value if isinstance(value, str) else json.dumps(value) if isinstance(
                value, (dict, list)) else str(value), f.type, pattern=f.pattern, formats=f.formats, base=base)
        except ConversionError as e:
            if f.required:
                raise ExtractionFailed(f"row {row_no}: {f.name}: {e}") from None
            out[f.name] = None
    return out


def _check_count(step: Extract, count: int) -> None:
    if count < step.min_rows:
        raise ExtractionFailed(f"found {count} rows, expected at least {step.min_rows}")
    if count > step.max_rows:
        raise ExtractionFailed(f"found {count} rows, more than the limit of {step.max_rows}")


def _spec(fields: list[ValueField], max_rows: int) -> dict:
    return {"max": max_rows, "fields": [{"name": f.name, "css": f.css, "attr": f.attribute} for f in fields]}


def from_element(element, step: Extract, base: str) -> list[dict]:
    raw = element.evaluate(f"(el, spec) => ({READ_JS})([el], spec)[0]", _spec(step.fields, 1))
    return [_convert_row(raw, step.fields, base, 1)]


def from_list(page: Page, scope, step: Extract, base: str) -> list[dict]:
    rows = (scope or page).locator(step.row or "")
    count = rows.count()
    _check_count(step, count)
    raw = rows.evaluate_all(READ_JS, _spec(step.fields, step.max_rows)) if count else []
    return [_convert_row(r, step.fields, base, i + 1) for i, r in enumerate(raw)]


def from_table(table, step: Extract, base: str) -> list[dict]:
    data = table.evaluate(TABLE_JS, step.max_rows)
    _check_count(step, data["total"])
    taken: set[str] = set()
    width = max([len(data["headers"]), *(len(r) for r in data["rows"])], default=0)
    headers = data["headers"] + [""] * (width - len(data["headers"]))
    names = [column_name(h, i, taken) for i, h in enumerate(headers)]
    overrides = {f.name: f for f in step.fields}
    unknown = set(overrides) - set(names)
    if unknown:
        raise ExtractionFailed(f"the table has no column {', '.join(sorted(unknown))} (columns: {', '.join(names)})")
    fields = [overrides.get(n) or ValueField(name=n, required=False) for n in names]
    rows = [dict(zip(names, cells + [None] * (width - len(cells)))) for cells in data["rows"]]
    return [_convert_row(r, fields, base, i + 1) for i, r in enumerate(rows)]


def dig(data: Any, path: str) -> Any:
    """'a.b.0.c' into nested dicts and lists; None when the path isn't there."""
    for part in [p for p in path.split(".") if p]:
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def from_json(responses: list[tuple[str, Any]], step: Extract, base: str) -> list[dict]:
    body = next((data for url, data in reversed(responses) if step.url_contains and step.url_contains in url), None)
    if body is None:
        raise ExtractionFailed(f"no loaded JSON response matched {step.url_contains!r}")
    items = dig(body, step.items or "")
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        raise ExtractionFailed(f"{step.items!r} isn't a list in that response")
    _check_count(step, len(items))
    raw = [{f.name: dig(item, f.path or "") for f in step.fields} for item in items[:step.max_rows]]
    return [_convert_row(r, step.fields, base, i + 1) for i, r in enumerate(raw)]


def run(page: Page, step: Extract, element, scope, responses: list[tuple[str, Any]]) -> list[dict]:
    """The rows for one extract step. `element` is the resolved target (field, table), `scope` the list container."""
    base = page.url
    try:
        if step.mode == "field":
            return from_element(element, step, base)
        if step.mode == "list":
            return from_list(page, scope, step, base)
        if step.mode == "table":
            return from_table(element, step, base)
        return from_json(responses, step, base)
    except PlaywrightError as e:
        raise ExtractionFailed((str(e).splitlines() or ["page error"])[0][:200]) from None
