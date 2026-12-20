"""Build small apps that operate websites: human-like input, sign-in with emailed codes, safe scheduling."""
from .browser import BrowserConfig, BrowserSession
from .contract import PageContract, StructureChange, StructureWatch
from .errors import (AlreadyRunning, AutopilotError, Blocked, LoginFailed, MailboxError,
                     PageContractError)
from .find import container_of, css, find, label, page_text, placeholder, role, text, type_checked
from .human import Human, persona
from .lock import RunLock
from .login import Credentials, LoginFlow, LoginResult, LoginSpec, email_codes
from .otp import EmailCodeReader, extract_code
from .runner import JobRunner, Outcome, Schedule
from .state import StateStore

__all__ = [
    "AlreadyRunning", "AutopilotError", "Blocked", "BrowserConfig", "BrowserSession", "Credentials",
    "EmailCodeReader", "Human", "JobRunner", "LoginFailed", "LoginFlow", "LoginResult", "LoginSpec",
    "MailboxError", "Outcome", "PageContract", "PageContractError", "RunLock", "Schedule", "StateStore",
    "StructureChange", "StructureWatch", "container_of", "css", "email_codes", "extract_code", "find",
    "label", "page_text", "persona", "placeholder", "role", "text", "type_checked",
]
