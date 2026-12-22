"""Which rows match a notification's conditions. No expressions: fixed operators on dot-path fields."""
from decimal import Decimal, InvalidOperation
from typing import Any

from ..engine.extract import dig
from ..engine.schema import Condition


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, dict) and "amount" in value:      # money compares by amount
        value = value["amount"]
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def holds(row: dict, c: Condition) -> bool:
    value = dig(row, c.field)
    if c.op == "exists":
        return value is not None
    if c.op == "missing":
        return value is None
    if value is None:
        return False
    if c.op == "contains":
        return str(c.value).lower() in (str(value) if not isinstance(value, dict) else str(value.get("amount"))).lower()
    left, right = _number(value), _number(c.value)
    if left is not None and right is not None:
        a: Any = left
        b: Any = right
    elif c.op in ("eq", "ne"):
        a, b = str(value.get("amount") if isinstance(value, dict) else value).lower(), str(c.value).lower()
    else:
        return False
    return {"eq": a == b, "ne": a != b, "lt": a < b, "le": a <= b, "gt": a > b, "ge": a >= b}[c.op]


def matching(rows: list[dict], conditions: list[Condition]) -> list[dict]:
    return [r for r in rows if all(holds(r, c) for c in conditions)]
