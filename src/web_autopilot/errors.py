"""Exceptions raised by the framework."""


class AutopilotError(RuntimeError):
    """Base class for everything this package raises on purpose."""


class Blocked(AutopilotError):
    """The site answered with a challenge or block page. Stop the run: don't retry or work around it."""

    def __init__(self, where, reason, screenshot=None):
        super().__init__(f"blocked at {where}: {reason}")
        self.where, self.reason, self.screenshot = where, reason, screenshot


class PageContractError(AutopilotError):
    """A page no longer has the elements the app relies on."""

    def __init__(self, page_name, missing):
        super().__init__(f"{page_name} is missing: {', '.join(missing)}")
        self.page_name, self.missing = page_name, list(missing)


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
