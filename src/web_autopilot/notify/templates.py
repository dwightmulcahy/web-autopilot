"""Sandboxed Jinja2 for notification subjects and bodies: strict variables, a short list of filters, no
globals, and an output limit. Bodies are plain text; the HTML part escapes them, so templates can't add markup."""
import html

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import ImmutableSandboxedEnvironment

FILTERS = ("default", "length", "join", "round", "upper", "lower", "title", "capitalize", "truncate", "first",
           "last", "sort", "int", "float", "abs", "trim", "replace", "list", "map", "selectattr", "rejectattr",
           "select", "reject", "sum", "min", "max", "unique", "batch", "string", "wordcount", "dictsort", "items")
MAX_OUTPUT = 20_000


class RenderError(ValueError):
    pass


def environment() -> ImmutableSandboxedEnvironment:
    env = ImmutableSandboxedEnvironment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=False)
    env.filters = {name: env.filters[name] for name in FILTERS if name in env.filters}
    env.globals = {}
    env.tests = {k: v for k, v in env.tests.items() if k in ("defined", "undefined", "none", "number", "string",
                                                             "even", "odd", "true", "false", "in", "eq", "ne")}
    return env


ENV = environment()


def render(template: str, context: dict, limit: int = MAX_OUTPUT) -> str:
    try:
        out = ENV.from_string(template).render(**context)
    except (TemplateError, TypeError, ValueError, ArithmeticError, AttributeError, IndexError, KeyError) as e:
        raise RenderError(f"{e.__class__.__name__}: {e}"[:300]) from None
    if len(out) > limit:
        raise RenderError(f"the message is longer than {limit} characters")
    return out


def subject(template: str, context: dict) -> str:
    """One line, no control characters (no header injection), at most 200 characters."""
    text = render(template, context, 2000)
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:200] or "(no subject)"


def body_html(text: str, title: str, link: str | None) -> str:
    e, font = html.escape, "font-family:Arial,Helvetica,sans-serif"
    paragraphs = "".join(f"<p style='{font};font-size:14px;color:#222;white-space:pre-wrap'>{e(p)}</p>"
                         for p in text.split("\n\n") if p.strip())
    button = (f"<p><a href='{e(link)}' style='{font};font-size:14px'>Open in Web Autopilot</a></p>" if link else "")
    return (f"<!doctype html><html><body style='margin:0;padding:16px;background:#f2f2f2'><div style='max-width:640px;"
            f"margin:auto;background:#fff;border:1px solid #ccc;border-radius:6px;padding:14px 16px'>"
            f"<div style='{font};font-size:18px;font-weight:bold'>{e(title)}</div>{paragraphs}{button}</div>"
            f"</body></html>")
