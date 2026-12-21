"""Exceptions raised by the framework."""


class AutopilotError(RuntimeError):
    """Base class for everything this package raises on purpose."""


class Blocked(AutopilotError):
    """The site answered with a challenge or block page. Stop the run: don't retry or work around it."""

    def __init__(self, where, reason, screenshot=None, protection=None):
        super().__init__(f"blocked at {where}: {reason}")
        self.where, self.reason, self.screenshot = where, reason, screenshot
        self.protection = protection or {}      # {vendor: [cookie/header names]}, informational


class SandboxUnavailable(AutopilotError):
    """Chromium's sandbox can't run here (as root, or without user namespaces)."""


class EgressDenied(AutopilotError):
    """The egress policy doesn't allow the browser to reach this host."""

    def __init__(self, host, reason):
        super().__init__(f"{host or '?'}: {reason}")
        self.host, self.reason = host, reason


class ElementCovered(AutopilotError):
    """A click wouldn't reach the element (a banner or dialog is on top of it, or it was removed)."""


class PageContractError(AutopilotError):
    """A page no longer has the elements the app relies on."""

    def __init__(self, page_name, missing):
        super().__init__(f"{page_name} is missing: {', '.join(missing)}")
        self.page_name, self.missing = page_name, list(missing)


class PageBudgetExceeded(AutopilotError):
    """The profile has used its page loads for today (BrowserConfig.max_pages_per_day)."""


class LoginFailed(AutopilotError):
    def __init__(self, result):
        super().__init__(f"sign-in failed: {result.status} ({result.detail})")
        self.result = result


class MailboxError(AutopilotError):
    """The mailbox refused the sign-in or a command (wrong app password, IMAP disabled)."""


class AlreadyRunning(AutopilotError):
    """Another process holds the lock."""

    def __init__(self, path, owner):
        super().__init__(f"{path} is held by pid {owner.get('pid', '?')} on {owner.get('hostname', '?')}")
        self.owner = owner
