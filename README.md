# web-autopilot

[![CI](https://github.com/dwightmulcahy/web-autopilot/actions/workflows/ci.yml/badge.svg)](https://github.com/dwightmulcahy/web-autopilot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Python framework for small apps that operate websites. Extracted from swa-fare-watcher and noip-bot.

| Module | What it does | From |
|---|---|---|
| `human` | Mouse paths, typing rhythm, typos, scrolling, per-profile habits | swa-fare-watcher |
| `browser` | Persistent profile, Xvfb on servers, screenshots, stops on block pages | swa-fare-watcher |
| `find` | Finds elements by role, label or CSS, in order; checked typing | swa-fare-watcher |
| `login` | Sign-in described by a `LoginSpec`, including one-time codes (one box or one per digit) | both |
| `otp` | Reads codes from Gmail or any IMAP mailbox | noip-bot |
| `cookies` | Imports a login from another browser | swa-fare-watcher |
| `contract`, `report` | Detects changed pages and emails a screenshot and the HTML | both |
| `mail` | Sends HTML email with attachments over Gmail or any SMTP server | swa-fare-watcher |
| `steps` | Numbered steps, screenshots and requests of one run | swa-fare-watcher |
| `eventlog` | Keeps log records in SQLite; deletes old diagnostics | swa-fare-watcher |
| `runner`, `lock`, `state` | Schedule with jitter, backoff, one run at a time, pause after a block | both |

## Install

```bash
pip install "web-autopilot @ git+https://github.com/dwightmulcahy/web-autopilot"
playwright install --with-deps chromium     # and Xvfb on a server without a display
```

Linux and macOS, Python 3.11+.

## An app

```python
from datetime import timedelta
from web_autopilot import *

LOGIN = LoginSpec(url="https://example.com/login", signed_in=[role("link", "log out")])

def job(session):
    reader = EmailCodeReader("me@gmail.com", app_password)
    codes = email_codes(reader, "example.com")
    LoginFlow(session, LOGIN, Credentials.from_env("EXAMPLE"), codes).run().raise_for_status()
    session.open("https://example.com/report", look_around=True)
    session.human.click(find(session.page, [role("button", "download"), css("#download")]))
    return session.page.title()

JobRunner("report", job, BrowserConfig(profile="report"), Schedule(every=timedelta(days=1)),
          on_outcome=lambda o: print(o.status, o.value or o.error)).run_forever()
```

[`examples/noip_hosts.py`](examples/noip_hosts.py) is a complete one.

### Optional pieces

```python
logging.getLogger().addHandler(EventLog("data"))            # data/events.db, kept 14 days

config = BrowserConfig(profile="report", channel="chrome",  # falls back to Playwright's Chromium
                       cookies=parse_cookies(Path("export.json").read_text(), "example.com"))

mailer = Mailer("bot@gmail.com", app_password)
store = StateStore("data/changes.json")
changes = ChangeReporter(store, mailer, to="me@gmail.com")

def job(session):
    steps = StepLog(session, "login")                       # data/steps/login-<time>/
    steps.watch_network("example.com")
    LoginFlow(session, LOGIN, creds, codes, manual_assist=console_assist, steps=steps).run().raise_for_status()
    changes.contract(session, PageContract("report", {"table": "#report"}))
    changes.structure(session, StructureWatch(store), "report")
```

## Behaviour to know

- **Blocked means stop.** On HTTP 403/429 or a challenge page, `Blocked` is raised and the runner pauses for 36 hours, even with `force=True`. There is no CAPTCHA solving or browser-fingerprint masking, so sites can tell that the browser is automated.
- **One sign-in attempt per run.** A wrong password isn't retried, so accounts don't get locked. Credentials are only typed on the login URL's domain (or `LoginSpec.hosts`).
- **Codes.** Only mail that arrived after the sign-in was submitted counts, from the sender's real address. Gmail needs an [app password](https://support.google.com/accounts/answer/185833), which gives access to the whole mailbox: a separate mailbox for codes is safer.
- **`data/` is private.** Profiles hold login cookies and screenshots can show account details.
- Check that a site's terms allow automated use.

## Development

```bash
pip install -e . -r requirements-dev.txt && playwright install chromium
pytest
ruff check . --select F
```

Release: set the version in `pyproject.toml`, merge, then `git tag v0.1.0 && git push origin v0.1.0`.

## License

[MIT](LICENSE)
