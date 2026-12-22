"""CSV and JSON exports of extracted data. CSV cells that a spreadsheet would run as a formula are neutralised."""
import csv
import io
import json
import re
from typing import Any

_FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if text.startswith(_FORMULA) and not _NUMBER.fullmatch(text):
        return "'" + text
    return text


def flatten(row: dict) -> dict:
    """Money and other objects become name.amount, name.currency ... columns."""
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, dict):
            for sub, v in value.items():
                out[f"{key}.{sub}"] = v
        else:
            out[key] = value
    return out


def to_csv(rows: list[dict], leading: dict[str, Any] | None = None) -> str:
    """`leading` columns (run id, time) go first on every row."""
    flat = [{**(leading or {}), **flatten(r)} for r in rows]
    columns: list[str] = []
    for r in flat:
        columns += [c for c in r if c not in columns]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([cell(c) for c in columns])
    for r in flat:
        writer.writerow([cell(r.get(c)) for c in columns])
    return buffer.getvalue()


def history_csv(history: list[dict]) -> str:
    out = []
    for entry in history:
        out += [{"run": entry["run_id"], "at": entry["at"], **flatten(r)} for r in entry["rows"]]
    return to_csv(out)


def to_json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"
