"""Variables and {{ name }} placeholders. No expressions: a placeholder is a name, nothing else."""
import calendar
import re
from datetime import date, timedelta

NAME = r"[a-z_][a-z0-9_]{0,39}"
PLACEHOLDER = re.compile(r"\{\{\s*(" + NAME + r")\s*\}\}")
_DATE = re.compile(r"^today(?:\s*([+-])\s*(\d{1,4})\s*([dwmy]))?$")
_FORMAT_OK = re.compile(r"^(?:%[YmdbBaAyj%]|[^%])*$")


class VariableError(ValueError):
    pass


def placeholders(text: str) -> set[str]:
    return set(PLACEHOLDER.findall(text))


def render(text: str, values: dict[str, str]) -> str:
    """Replace each {{ name }}; every name must have a value."""
    def one(m: re.Match) -> str:
        name = m.group(1)
        if name not in values:
            raise VariableError(f"no value for {{{{ {name} }}}}")
        return values[name]
    return PLACEHOLDER.sub(one, text)


def check_date_expression(text: str) -> None:
    if not _DATE.match(text.strip().lower()):
        raise VariableError(f"dates are 'today' or 'today+N' / 'today-N' with d, w, m or y, not {text!r}")


def check_date_format(fmt: str) -> None:
    if not _FORMAT_OK.match(fmt) or len(fmt) > 40:
        raise VariableError("date formats may use %Y %m %d %b %B %a %A %y %j and plain characters only")


def resolve_date(text: str, today: date) -> date:
    m = _DATE.match(text.strip().lower())
    if not m:
        raise VariableError(f"not a date expression: {text!r}")
    sign, amount, unit = m.groups()
    if sign is None:
        return today
    n = int(amount) * (1 if sign == "+" else -1)
    if unit == "d":
        return today + timedelta(days=n)
    if unit == "w":
        return today + timedelta(weeks=n)
    months = today.month - 1 + (n if unit == "m" else 12 * n)
    year, month = today.year + months // 12, months % 12 + 1
    return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))
