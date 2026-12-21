"""Browser framework: human-like input, sign-in with emailed codes, scheduling. Imports only the standard
library, third-party packages and its own modules."""
from .browser import BrowserConfig, BrowserSession
from .contract import PageContract, StructureChange, StructureWatch
from .cookies import parse_cookies
from .egress import EgressPolicy
from .errors import (AlreadyRunning, AutopilotError, Blocked, EgressDenied, ElementCovered, LoginFailed, MailboxError,
                     PageBudgetExceeded, PageContractError, SandboxUnavailable)
from .eventlog import EventLog
from .find import container_of, css, find, label, page_text, placeholder, role, text, type_checked
from .human import Human, persona
from .lock import RunLock
from .login import Credentials, LoginFlow, LoginResult, LoginSpec, console_assist, email_codes
from .mail import Mailer, render_notice
from .otp import EmailCodeReader, extract_code
from .pacing import daily_budget, habit_windows, step_pause, visit_order
from .protection import identify as identify_protection
from .report import ChangeReporter
from .runner import JobRunner, Outcome, Schedule
from .state import StateStore
from .steps import StepLog

__all__ = [
    "AlreadyRunning", "AutopilotError", "Blocked", "BrowserConfig", "BrowserSession", "ChangeReporter",
    "Credentials",
    "EgressDenied", "EgressPolicy", "ElementCovered", "EmailCodeReader", "EventLog", "Human", "JobRunner", "LoginFailed", "LoginFlow", "LoginResult", "LoginSpec",
    "MailboxError", "Mailer", "Outcome", "PageContract", "PageBudgetExceeded", "PageContractError", "RunLock", "SandboxUnavailable", "Schedule", "StateStore", "StepLog",
    "StructureChange", "StructureWatch", "console_assist", "daily_budget", "container_of", "css", "email_codes", "extract_code", "find", "habit_windows", "identify_protection",
    "label", "page_text", "parse_cookies", "persona", "placeholder", "render_notice", "role", "step_pause", "text", "type_checked", "visit_order",
]
