"""The automation format (version 1). Strict: unknown fields, unknown step types, oversized values and
references to undeclared variables are refused. Nothing in it is code."""
import hashlib
import json
import re
import uuid as uuidlib
from typing import Annotated, Literal, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..core.egress import canonical_host
from .variables import NAME, VariableError, check_date_expression, check_date_format, placeholders

SCHEMA_VERSION = 1
MAX_STEPS = 200
KEYS = ("Enter", "Tab", "Escape", "Backspace", "Delete", "Space", "ArrowDown", "ArrowUp", "ArrowLeft",
        "ArrowRight", "PageDown", "PageUp", "Home", "End")
Short = Annotated[str, Field(max_length=300)]
Text = Annotated[str, Field(max_length=2000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)


class Locator(Strict):
    kind: Literal["role", "label", "placeholder", "text", "css", "testid"]
    value: Annotated[str, Field(min_length=1, max_length=300)]
    name: Short | None = None           # accessible name (regex), for kind=role

    @model_validator(mode="after")
    def _regex(self):
        for pattern in ([self.name] if self.name else []) + ([self.value] if self.kind in ("label", "placeholder",
                                                                                            "text") else []):
            try:
                re.compile(pattern)
            except re.error as e:
                raise ValueError(f"invalid pattern {pattern!r}: {e}") from None
        return self


class Fingerprint(Strict):
    tag: Annotated[str, Field(max_length=20)]
    type: Annotated[str, Field(max_length=30)] | None = None
    name: Short | None = None
    id: Short | None = None
    role: Annotated[str, Field(max_length=40)] | None = None
    text: Annotated[str, Field(max_length=80)] | None = None


class Target(Strict):
    candidates: Annotated[list[Locator], Field(min_length=1, max_length=8)]
    frame: Short | None = None          # URL prefix of the frame; None = page, then its frames
    fingerprint: Fingerprint | None = None


class _Step(Strict):
    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")] = Field(default_factory=lambda: uuidlib.uuid4().hex[:12])
    label: Short = ""
    optional: bool = False              # a failure is logged and the run goes on
    timeout: Annotated[float, Field(ge=1, le=120)] = 15


class GoTo(_Step):
    type: Literal["goto"]
    url: Text


class Click(_Step):
    type: Literal["click"]
    target: Target
    effect: bool = False                # changes something on the site: needs approval


class Fill(_Step):
    type: Literal["fill"]
    target: Target
    value: Text
    secret: bool = False                # a password or code: value must be a secret variable, never stored


class Select(_Step):
    type: Literal["select"]
    target: Target
    value: Short


class Check(_Step):
    type: Literal["check"]
    target: Target
    checked: bool = True
    effect: bool = False


class Press(_Step):
    type: Literal["press"]
    key: Literal[KEYS]                  # type: ignore[valid-type]
    target: Target | None = None
    effect: bool = False


class WaitFor(_Step):
    type: Literal["wait_for"]
    target: Target | None = None
    url_contains: Short | None = None
    text: Short | None = None

    @model_validator(mode="after")
    def _one(self):
        if sum(x is not None for x in (self.target, self.url_contains, self.text)) != 1:
            raise ValueError("wait_for needs exactly one of target, url_contains, text")
        return self


class Assert(_Step):
    type: Literal["assert"]
    target: Target | None = None
    text_contains: Short | None = None  # in the target, or anywhere on the page without one
    url_contains: Short | None = None
    absent: bool = False                # the target must not be there

    @model_validator(mode="after")
    def _something(self):
        if self.target is None and self.text_contains is None and self.url_contains is None:
            raise ValueError("assert needs a target, text_contains or url_contains")
        if self.absent and self.target is None:
            raise ValueError("absent needs a target")
        return self


class Pause(_Step):
    type: Literal["pause"]
    seconds: Annotated[float, Field(gt=0, le=60)]


class Scroll(_Step):
    type: Literal["scroll"]
    target: Target | None = None        # scroll this into view; without it, scroll the page
    direction: Literal["down", "up"] = "down"
    pages: Annotated[int, Field(ge=1, le=10)] = 1


ATTRIBUTE = r"^(?:text|value|href|src|title|alt|aria-label|datetime|content|data-[a-z0-9-]{1,40})$"
VALUE_TYPES = ("text", "number", "integer", "money", "date", "url", "bool")
_PARSE_FORMAT = re.compile(r"^(?:%[YmdbBaAyjHIMSp%]|[^%])*$")


class ValueField(Strict):
    """One value of an extraction: where it is (relative to the element or row), and its type."""
    name: Annotated[str, Field(pattern=f"^{NAME}$")]
    css: Short | None = None            # inside the element/row; None = the element/row itself
    attribute: Annotated[str, Field(pattern=ATTRIBUTE)] = "text"      # text, value, an attribute or data-*
    type: Literal[VALUE_TYPES] = "text"         # type: ignore[valid-type]
    pattern: Short | None = None        # regex; group 1 (or the whole match) is converted
    formats: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=5)] = []
    path: Short | None = None           # json mode: dot path inside each item, e.g. price.total
    required: bool = True

    @model_validator(mode="after")
    def _check(self):
        if self.pattern:
            try:
                re.compile(self.pattern)
            except re.error as e:
                raise ValueError(f"invalid pattern {self.pattern!r}: {e}") from None
        for fmt in self.formats:
            if not _PARSE_FORMAT.match(fmt):
                raise ValueError(f"date format {fmt!r} uses unsupported directives")
        return self


class Extract(_Step):
    type: Literal["extract"]
    name: Annotated[str, Field(pattern=f"^{NAME}$")]       # the dataset this step produces
    mode: Literal["field", "list", "table", "json"] = "field"
    target: Target | None = None        # field: the element; list: the container (optional); table: the table
    row: Short | None = None            # list: CSS for each item, inside the target or the page
    fields: Annotated[list[ValueField], Field(max_length=30)] = []
    key: Annotated[list[str], Field(max_length=5)] = []    # fields that identify a row across runs
    min_rows: Annotated[int, Field(ge=0, le=500)] = 1
    max_rows: Annotated[int, Field(ge=1, le=1000)] = 200
    url_contains: Short | None = None   # json: which loaded response
    items: Short | None = None          # json: dot path to the list in it ("" = the whole response)

    @model_validator(mode="after")
    def _shape(self):
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError("field names must be unique")
        if self.mode == "field" and (self.target is None or not self.fields):
            raise ValueError("field extraction needs a target and at least one field")
        if self.mode == "list" and (not self.row or not self.fields):
            raise ValueError("list extraction needs row and at least one field")
        if self.mode == "table" and self.target is None:
            raise ValueError("table extraction needs a target (the table)")
        if self.mode == "json":
            if not self.url_contains or self.items is None or not self.fields:
                raise ValueError("json extraction needs url_contains, items and at least one field")
            if any(not f.path for f in self.fields):
                raise ValueError("json fields need a path")
        if self.min_rows > self.max_rows:
            raise ValueError("min_rows can't be more than max_rows")
        unknown = set(self.key) - set(names) if self.mode != "table" else set()
        if unknown:
            raise ValueError(f"key uses unknown fields: {', '.join(sorted(unknown))}")
        return self


Step = Annotated[Union[GoTo, Click, Fill, Select, Check, Press, WaitFor, Assert, Pause, Scroll, Extract],
                 Field(discriminator="type")]
EFFECT_STEPS = (Click, Check, Press)


class Variable(Strict):
    name: Annotated[str, Field(pattern=f"^{NAME}$")]
    kind: Literal["text", "number", "date", "secret"] = "text"
    default: Short | None = None        # for dates: today, today+7d ...
    format: Annotated[str, Field(max_length=40)] = "%Y-%m-%d"
    required: bool = True

    @model_validator(mode="after")
    def _check(self):
        try:
            if self.kind == "secret" and self.default is not None:
                raise VariableError("secret variables can't have a stored default")
            if self.kind == "date":
                check_date_format(self.format)
                if self.default is not None:
                    check_date_expression(self.default)
            if self.kind == "number" and self.default is not None:
                float(self.default)
        except (VariableError, ValueError) as e:
            raise ValueError(f"variable {self.name}: {e}") from None
        return self


class Limits(Strict):
    max_pages: Annotated[int, Field(ge=1, le=500)] = 50
    run_timeout: Annotated[int, Field(ge=10, le=3600)] = 300
    min_page_interval: Annotated[float, Field(ge=0, le=60)] = 0


class Behavior(Strict):
    humanize: bool = True               # human-like mouse, typing and scrolling
    typos: bool = True                  # occasional corrected typos (never in secret fields)
    look_around: bool = False           # scroll and read a little after each page load
    window: tuple[Annotated[int, Field(ge=800, le=3840)], Annotated[int, Field(ge=600, le=2160)]] = (1366, 768)


EMAIL = r"^[^@\s,;<>\"'()\[\]\\]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+$"


class Condition(Strict):
    """Compare a field of a row (dot path, e.g. price.amount) with a value. Numbers compare as numbers."""
    field: Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{0,39}(?:\.[a-z0-9_]{1,40}){0,3}$")]
    op: Literal["eq", "ne", "lt", "le", "gt", "ge", "contains", "exists", "missing"]
    value: Annotated[str, Field(max_length=200)] | int | float | bool | None = None

    @model_validator(mode="after")
    def _value(self):
        if self.op in ("exists", "missing") and self.value is not None:
            raise ValueError(f"{self.op} takes no value")
        if self.op not in ("exists", "missing") and self.value is None:
            raise ValueError(f"{self.op} needs a value")
        return self


def _template(text: str) -> str:
    from jinja2 import TemplateSyntaxError
    from jinja2.sandbox import SandboxedEnvironment
    try:
        SandboxedEnvironment().parse(text)
    except TemplateSyntaxError as e:
        raise ValueError(f"template error on line {e.lineno}: {e.message}") from None
    return text


class Notification(Strict):
    """An email after a run. Recipients must also be in the server's allowed list; templates can't add any.
    Messages wait for approval in the outbox unless auto_send is on."""
    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")] = Field(default_factory=lambda: uuidlib.uuid4().hex[:12])
    when: Literal["changed", "succeeded", "failed", "always"] = "changed"
    dataset: Annotated[str, Field(pattern=f"^{NAME}$")] | None = None
    conditions: Annotated[list[Condition], Field(max_length=10)] = []    # rows that match all of them
    to: Annotated[list[Annotated[str, Field(pattern=EMAIL, max_length=254)]], Field(min_length=1, max_length=5)]
    subject: Annotated[str, Field(min_length=1, max_length=200)]
    body: Annotated[str, Field(min_length=1, max_length=5000)]
    auto_send: bool = False
    min_interval_minutes: Annotated[int, Field(ge=0, le=10080)] = 0

    @model_validator(mode="after")
    def _check(self):
        if self.conditions and not self.dataset:
            raise ValueError("conditions need a dataset")
        if self.when == "failed" and (self.dataset or self.conditions):
            raise ValueError("a failed run has no data: drop dataset and conditions")
        if "\n" in self.subject or "\r" in self.subject:
            raise ValueError("the subject must be one line")
        _template(self.subject)
        _template(self.body)
        if len({t.lower() for t in self.to}) != len(self.to):
            raise ValueError("recipients repeat")
        return self


class Automation(Strict):
    schema_version: Literal[1] = 1
    uuid: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] = Field(default_factory=lambda: uuidlib.uuid4().hex)
    name: Annotated[str, Field(min_length=1, max_length=120)]
    description: Text = ""
    start_url: Text
    allowed_domains: Annotated[list[Annotated[str, Field(max_length=253)]], Field(min_length=1, max_length=20)]
    variables: Annotated[list[Variable], Field(max_length=30)] = []
    steps: Annotated[list[Step], Field(min_length=1, max_length=MAX_STEPS)]
    limits: Limits = Limits()
    behavior: Behavior = Behavior()
    notifications: Annotated[list[Notification], Field(max_length=10)] = []

    @field_validator("allowed_domains")
    @classmethod
    def _hosts(cls, hosts: list[str]) -> list[str]:
        out = []
        for host in hosts:
            dot = host.startswith(".")
            out.append(("." if dot else "") + canonical_host(host.lstrip(".")))
        return out

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return False
        host = canonical_host(parts.hostname)
        return any(host == d.lstrip(".") or (d.startswith(".") and host.endswith(d)) for d in self.allowed_domains)

    @model_validator(mode="after")
    def _consistent(self):
        names = [v.name for v in self.variables]
        if len(set(names)) != len(names):
            raise ValueError("variable names must be unique")
        kinds = {v.name: v.kind for v in self.variables}
        ids = [s.id for s in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("step ids must be unique")
        datasets = [s.name for s in self.steps if isinstance(s, Extract)]
        if len(set(datasets)) != len(datasets):
            raise ValueError("extract steps need different names")
        for n in self.notifications:
            if n.dataset and n.dataset not in datasets:
                raise ValueError(f"notification {n.id}: no extract step named {n.dataset}")
        if len({n.id for n in self.notifications}) != len(self.notifications):
            raise ValueError("notification ids must be unique")
        if placeholders(self.start_url):
            raise ValueError("start_url can't contain placeholders")
        if not self.allows(self.start_url):
            raise ValueError("start_url must be http(s) on one of allowed_domains")
        for i, step in enumerate(self.steps, 1):
            for field_name in ("url", "value", "text", "text_contains", "url_contains"):
                text = getattr(step, field_name, None)
                if not isinstance(text, str):
                    continue
                for name in placeholders(text):
                    if name not in kinds:
                        raise ValueError(f"step {i} uses {{{{ {name} }}}}, which isn't a declared variable")
                    if kinds[name] == "secret" and not (isinstance(step, Fill) and step.secret
                                                        and field_name == "value"):
                        raise ValueError(f"step {i}: secret variable {name} may only fill a secret field")
            if isinstance(step, Fill) and step.secret and not (
                    len(placeholders(step.value)) == 1 and step.value.strip().startswith("{{")
                    and kinds.get(next(iter(placeholders(step.value)))) == "secret"
                    and step.value.strip().endswith("}}")):
                raise ValueError(f"step {i}: a secret field must be filled with exactly one secret variable")
            if isinstance(step, GoTo) and not placeholders(step.url) and not self.allows(step.url):
                raise ValueError(f"step {i} goes to a host outside allowed_domains")
        return self

    def canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()


def parse(data: str | dict) -> Automation:
    """An Automation from JSON text or a dict; raises ValueError with readable messages."""
    try:
        if isinstance(data, str):
            if len(data) > 1_000_000:
                raise ValueError("automation is larger than 1 MB")
            return Automation.model_validate_json(data)
        return Automation.model_validate(data)
    except ValidationError as e:
        problems = []
        for err in e.errors()[:20]:
            where = ".".join(str(p) for p in err["loc"]) or "automation"
            problems.append(f"{where}: {err['msg'].removeprefix('Value error, ')}")
        raise ValueError("; ".join(problems)) from None


def target_key(target: Target | None, candidate: int = 0) -> str:
    """Identity of a step's target for approvals: its fingerprint and first locator, plus which candidate
    matched (a fallback needs its own approval)."""
    if target is None:
        return f"page#{candidate}"
    body = json.dumps({"fp": target.fingerprint.model_dump() if target.fingerprint else None,
                       "loc": target.candidates[min(candidate, len(target.candidates) - 1)].model_dump()},
                      sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:24] + f"#{candidate}"
