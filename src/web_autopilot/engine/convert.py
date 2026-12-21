"""Typed conversion of extracted text. A value that doesn't convert raises ConversionError: bad data fails the
extraction instead of being stored."""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin, urlsplit

CURRENCIES = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₡": "CRC", "C$": "CAD", "A$": "AUD",
              "R$": "BRL", "₹": "INR", "CHF": "CHF", "MX$": "MXN"}
TRUE, FALSE = {"true", "yes", "y", "1", "on", "✓", "✔", "available", "si", "sí"}, \
              {"false", "no", "n", "0", "off", "✗", "✘", "unavailable", "sold out"}


_TOKEN = re.compile(r"\d(?:[\d.,]*\d)?")


class ConversionError(ValueError):
    pass


def number(text: str) -> Decimal:
    """'1,234.50', '1.234,50', '$ 89', '-3', '12%' -> Decimal. Comma or dot as decimal separator, whichever
    comes last when both appear; a lone separator followed by exactly three digits is a thousands separator."""
    clean = text.replace("\u2212", "-")
    m = _TOKEN.search(clean)
    if not m:
        raise ConversionError(f"no number in {text[:40]!r}")
    s = m.group(0)
    negative = clean[:m.start()].rstrip().endswith("-") or text.strip().startswith("(") and text.strip().endswith(")")
    if "," in s and "." in s:
        decimal_sep = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if decimal_sep == "," else ",", "").replace(decimal_sep, ".")
    elif s.count(",") == 1 and not re.search(r",\d{3}$", s):
        s = s.replace(",", ".")
    elif s.count(".") == 1 and re.search(r"\.\d{3}$", s) and len(s) > 4 and not s.startswith("0"):
        s = s.replace(".", "")          # 1.234 (thousands) — but 0.125 stays a fraction
    else:
        s = s.replace(",", "")
        if s.count(".") > 1:
            s = s.replace(".", "")
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ConversionError(f"not a number: {text[:40]!r}") from None
    return -value if negative else value


def money(text: str) -> dict:
    """{'amount': '89.00', 'currency': 'USD' or None}."""
    stripped = text.strip()
    currency = next((code for sym, code in sorted(CURRENCIES.items(), key=lambda kv: -len(kv[0]))
                     if sym in stripped), None)
    code = re.search(r"\b([A-Z]{3})\b", stripped)
    if currency is None and code:
        currency = code.group(1)
    # the number nearest the currency sign ($89, 89 €, 30 USD), else the first one
    spans = [(stripped.find(sym), stripped.find(sym) + len(sym)) for sym, c in CURRENCIES.items()
             if c == currency and sym in stripped]
    if not spans and code and currency == code.group(1):
        spans = [code.span()]
    tokens = list(_TOKEN.finditer(stripped))
    if not tokens:
        raise ConversionError(f"no number in {text[:40]!r}")
    best = tokens[0]
    if spans:
        a, b = min(spans)
        best = min(tokens, key=lambda m: m.start() - b if m.start() >= b else a - m.end() if m.end() <= a else 0)
    value = number(best.group(0))
    lead = stripped[:best.start()].replace("\u2212", "-").rstrip()
    if lead.endswith("-") or re.match(r"^\D{0,4}-", lead) or stripped.startswith("(") and stripped.endswith(")"):
        value = -value
    return {"amount": str(value.quantize(Decimal("0.01"))), "currency": currency}


def to_date(text: str, formats: list[str]) -> str:
    s = re.sub(r"\s+", " ", text.strip())
    for fmt in [*formats, "%Y-%m-%d", "%m/%d/%Y", "%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%a, %b %d, %Y"]:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        raise ConversionError(f"not a date: {text[:40]!r}") from None


def to_url(text: str, base: str) -> str:
    url = urljoin(base, text.strip())
    if urlsplit(url).scheme not in ("http", "https"):
        raise ConversionError(f"not a web address: {text[:60]!r}")
    return url


def to_bool(text: str) -> bool:
    s = text.strip().lower()
    if s in TRUE:
        return True
    if s in FALSE:
        return False
    raise ConversionError(f"not yes/no: {text[:40]!r}")


def convert(text: str, kind: str, *, pattern: str | None = None, formats: list[str] | None = None,
            base: str = "") -> object:
    """Convert one value. `pattern` (group 1) picks the part of the text to use first."""
    if pattern:
        m = re.search(pattern, text)
        if not m:
            raise ConversionError(f"pattern didn't match {text[:40]!r}")
        text = m.group(1) if m.groups() else m.group(0)
    text = text.strip()
    if kind == "text":
        return re.sub(r"\s+", " ", text)[:2000]
    if kind == "number":
        value = number(text)
        return format(value.normalize(), "f") if value == value.to_integral() else str(value)
    if kind == "integer":
        value = number(text)
        if value != value.to_integral():
            raise ConversionError(f"not a whole number: {text[:40]!r}")
        return int(value)
    if kind == "money":
        return money(text)
    if kind == "date":
        return to_date(text, formats or [])
    if kind == "url":
        return to_url(text, base)
    if kind == "bool":
        return to_bool(text)
    raise ConversionError(f"unknown type {kind}")
