"""Build small apps that operate websites: human-like input, sign-in with emailed codes, safe scheduling."""
from .browser import BrowserConfig, BrowserSession
from .contract import PageContract, StructureChange, StructureWatch
from .cookies import parse_cookies
from .errors import (AlreadyRunning, AutopilotError, Blocked, LoginFailed, MailboxError,
                     PageContractError)
from .eventlog import EventLog
from .find import container_of, css, find, label, page_text, placeholder, role, text, type_checked
from .human import Human, persona
from .lock import RunLock
from .login import Credentials, LoginFlow, LoginResult, LoginSpec, console_assist, email_codes
from .mail import Mailer, render_notice
from .otp import EmailCodeReader, extract_code
from .report import ChangeReporter
from .runner import JobRunner, Outcome, Schedule
from .state import StateStore
from .steps import StepLog

__all__ = [
    "AlreadyRunning", "AutopilotError", "Blocked", "BrowserConfig", "BrowserSession", "ChangeReporter",
    "Credentials",
    "EmailCodeReader", "EventLog", "Human", "JobRunner", "LoginFailed", "LoginFlow", "LoginResult", "LoginSpec",
    "MailboxError", "Mailer", "Outcome", "PageContract", "PageContractError", "RunLock", "Schedule", "StateStore", "StepLog",
    "StructureChange", "StructureWatch", "console_assist", "container_of", "css", "email_codes", "extract_code", "find",
    "label", "page_text", "parse_cookies", "persona", "placeholder", "render_notice", "role", "text", "type_checked",
]
