# web-autopilot

[![CI](https://github.com/dwightmulcahy/web-autopilot/actions/workflows/ci.yml/badge.svg)](https://github.com/dwightmulcahy/web-autopilot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A self-hosted app for automating websites, built on `web_autopilot.core`, a Python framework extracted from swa-fare-watcher and noip-bot. The app so far has the admin account, sign-in and the container; recording, replay, extraction, notifications and scheduling follow the plan in [docs/EXTRACTION.md](docs/EXTRACTION.md).

Framework modules (`web_autopilot.core`):

| Module | What it does | From |
|---|---|---|
| `human` | Mouse paths, typing rhythm, typos, scrolling, per-profile habits | swa-fare-watcher |
| `browser` | Persistent profile, Xvfb on servers, screenshots, stops on block pages | swa-fare-watcher |
| `find` | Finds elements by role, label or CSS, in order; checked typing | swa-fare-watcher |
| `login` | Sign-in described by a `LoginSpec`, including one-time codes (one box or one per digit) | both |
| `otp` | Reads codes from Gmail or any IMAP mailbox | noip-bot |
| `pacing` | Varied pauses, visit order, daily budgets and time-of-day windows | swa-fare-watcher |
| `protection` | Names the bot-protection product from cookie and header names, for logs | swa-fare-watcher |
| `cookies` | Imports a login from another browser | swa-fare-watcher |
| `contract`, `report` | Detects changed pages and emails a screenshot and the HTML | both |
| `mail` | Sends HTML email with attachments over Gmail or any SMTP server | swa-fare-watcher |
| `steps` | Numbered steps, screenshots and requests of one run | swa-fare-watcher |
| `eventlog` | Keeps log records in SQLite; deletes old diagnostics | swa-fare-watcher |
| `runner`, `lock`, `state` | Schedule with jitter, backoff, one run at a time, pause after a block | both |
| `egress` | Keeps the browser off private networks (rebinding-resistant proxy) | new |

## Run the app

```bash
pip install -e . && playwright install --with-deps chromium
WA_DATA_DIR=./data WA_COOKIE_SECURE=false web-autopilot serve      # http://127.0.0.1:8080
```

On first start the log shows a one-time setup token (also in `data/setup-token`); open `/setup` to create the admin account, or run `web-autopilot create-admin NAME`. `web-autopilot check` reports whether the app can run here; `web-autopilot migrate` upgrades the database.

| Setting | Default | |
|---|---|---|
| `WA_DATA_DIR` | `data` | Database, secret key, browser profiles, logs. Owner-only. |
| `WA_HOST`, `WA_PORT` | `127.0.0.1`, `8080` | |
| `WA_COOKIE_SECURE` | `true` | `false` only for plain-http use on a trusted LAN |
| `WA_SESSION_HOURS` | `12` | |
| `WA_TIMEZONE` | `UTC` | IANA name |
| `WA_LOG_LEVEL`, `WA_LOG_RETENTION_DAYS` | `INFO`, `14` | |
| `WA_SMTP_HOST`, `WA_SMTP_PORT` | none, `0` | Email server; port `0` tries 465 (TLS), then 587 (STARTTLS). Certificates are always checked. |
| `WA_SMTP_USER`, `WA_SMTP_PASSWORD` or `WA_SMTP_PASSWORD_FILE` | | Sender address and password (for Gmail, an app password) |
| `WA_NOTIFY_RECIPIENTS` | none | Comma-separated: the only addresses notifications may go to |
| `WA_ADMIN_EMAIL` | none | Alerts about blocked runs and failed scheduled runs |
| `WA_BASE_URL` | none | This app's address, for links in emails |
| `WA_RUN_RETENTION_DAYS`, `WA_SCREENSHOT_RETENTION_DAYS` | `180`, `30` | |

### Recording in the web page

**Record new** opens a browser on the server and shows it in the page. Do the task once: clicks, typing, choices and Enter become steps, with locators and a fingerprint for each element. The tools beside the picture add a text check or a wait, read the value of the next element clicked, undo the last step, mark the last click as one that changes something, or mark the last entry as secret. Password, one-time-code and similar fields are recorded as secret variables, never their contents. Pages outside the allowed domains are refused. **Save** stores it as version 1; **Test run** runs it in another browser. The automation's page lists runs, steps and screenshots, approvals, versions, **Edit** (step list and JSON) and **Export**.

### Automations

An automation is a JSON file in a strict, versioned format: a start page, allowed domains, variables and a list of steps (`goto`, `click`, `fill`, `select`, `check`, `press`, `wait_for`, `assert`, `pause`, `scroll`, `extract`). There are no scripts or expressions: placeholders are `{{ name }}` and nothing more. See [examples/automation-example.json](examples/automation-example.json).

```bash
web-autopilot import examples/automation-example.json     # each change becomes a new, immutable version
web-autopilot run "Example: search and read the result" --test --var term=shoes
web-autopilot approve RUN_ID                               # if the run stopped for approval
```

- **Targets** list several ranked locators (role, label, placeholder, text, CSS, test id) plus a fingerprint of the element. A locator must match exactly one visible element whose fingerprint agrees.
- **Approval:** clicks, checks and keys marked `effect`, submit buttons, and Enter in a form stop the run until approved for that version. A match by a fallback locator needs its own approval.
- **Secrets:** a `secret` variable can only fill a field marked `secret`. It's asked for at run time, never stored, never typed with typos, and masked in logs.
- **Limits:** pages per run, run time, the gap between page loads. The run fails if the page leaves `allowed_domains`.
- **Retries:** only steps that are safe to repeat are retried, and only after a browser error. A block page stops the run.
- A version is marked tested when a `--test` run of exactly that version passes.
- **Extraction:** an `extract` step reads a named dataset in one of four modes: `field` (one element), `list` (repeated `row` elements), `table` (columns named from the header) or `json` (a JSON response the page already loaded from an allowed host, by `url_contains` and an `items` path). Each field reads text, `value`, an attribute or `data-*`, optionally through a `pattern`, and converts to `text`, `number`, `integer`, `money` (amount and currency), `date`, `url` or `bool`. A missing or invalid required value, or a row count outside `min_rows`/`max_rows`, fails the step: bad data is never stored.
- **Changes:** each successful run's data is stored, unchangeable, and compared with the previous run's, matching rows by the `key` fields (or their whole content): added, removed and changed rows show on the run page. The automation page downloads the latest data or the full history as CSV or JSON. CSV cells that a spreadsheet would run as a formula start with `'`.

### Schedules

An automation's page has a **Schedule**: every N minutes (15 or more), at set times, or every N minutes between two times. Each can be limited to some weekdays and given its own time zone, a random delay of up to an hour, and a grace period. Schedules are kept with the app, not in the exported definition.

- **Only a tested version runs:** scheduled runs use the latest version once it has passed a test run. An automation that needs secret values, or variables without defaults, can't be scheduled.
- **One run at a time,** shared with manual runs. Each planned time becomes one job with a unique key, so it runs at most once. A job that can't start within its grace period is recorded as missed.
- **Clock changes:** intervals count real minutes. Set times follow the wall clock. A time skipped by a spring-forward change moves forward by the gap (02:30 runs at 03:30). A time repeated by a fall-back change runs once.
- **Restarts:** a run in progress when the app stopped is marked interrupted and isn't repeated. Times missed while the app was down are recorded as missed. With **catch up**, only the latest missed time runs, and nothing older than two days is planned.
- **Watchdog:** a run that outlives its time limit plus two minutes is cancelled.
- **Blocks:** a blocked run pauses the schedule until you resume it on the automation's page.

### Run history and retention

**Runs** lists every run, filtered by automation, status and kind. Each run page shows its steps, screenshots of failed steps, extracted data, changes and notification status. Old records are deleted hourly (or with `web-autopilot cleanup`):

- runs, with their data and messages, after `WA_RUN_RETENTION_DAYS` (default 180);
- screenshots after `WA_SCREENSHOT_RETENTION_DAYS` (default 30);
- finished jobs and messages after the run retention period.

The latest run of each automation, and the run holding each dataset's latest data, are always kept.

### Notifications

An automation's `notifications` send email after a run: `when` is `changed` (a dataset differs from the previous run), `succeeded`, `failed` or `always`, optionally for one `dataset` and only when some rows match all `conditions` (`{"field": "price", "op": "lt", "value": 100}`; operators `eq ne lt le gt ge contains exists missing`, money compares by amount).

- **Recipients** come only from the automation's `to` list and must also be in `WA_NOTIFY_RECIPIENTS`; others are recorded as refused. Templates can't add recipients.
- **Approval:** messages wait in the **Outbox** page until you send them, unless the notification has `auto_send: true`. Messages from test runs always wait. `min_interval_minutes` limits how often one notification emails.
- **Templates:** `subject` and `body` are sandboxed Jinja2 with strict variables and a short list of filters. They can use `automation`, `run` (id, status, kind, error, message), `data.NAME` (rows, count, summary, added, removed, changed), `matches` and `link`; never variable values or secrets. Bodies are plain text, and the HTML part escapes them.
- **Delivery:** each event makes one message per recipient, never two. Another port is tried only before anything is handed over. If the connection drops while a message is being sent, it is marked **uncertain** and waits for you to check, instead of being sent again.
- **Alerts:** a blocked run, or a failed scheduled run, emails `WA_ADMIN_EMAIL` without approval. The alert carries the run's status and reason, never extracted data.

### In Docker

```bash
cp .env.example .env
docker compose up -d --build        # or compose.qnap.yaml to pull ghcr.io/dwightmulcahy/web-autopilot
docker compose logs app | grep "setup token"
```

The container runs as uid 1000 with a read-only root, no capabilities and `no-new-privileges`. Its seccomp profile is Docker's default plus the four calls Chromium's sandbox needs (`docker/README.md`); the host must allow unprivileged user namespaces (Ubuntu 24.04: `sysctl kernel.apparmor_restrict_unprivileged_userns=0`). Images are built natively for amd64 and arm64.

## Use the framework in your own code

```bash
pip install "web-autopilot @ git+https://github.com/dwightmulcahy/web-autopilot"
playwright install --with-deps chromium     # and Xvfb on a server without a display
```

Linux and macOS, Python 3.11+.

### Example

```python
from datetime import timedelta
from web_autopilot.core import *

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

### Browser options

```python
BrowserConfig(
    profile="alice",
    window=(1440, 900), screen=(1920, 1080), window_position=(80, 40),   # per profile
    lang="en-US", gpu=True,                 # gpu: real GPU via /dev/dri/renderD128
    max_pages_per_day=200,                  # open() raises PageBudgetExceeded after that; runner retries tomorrow
    min_page_interval=8,                    # seconds between open() calls
    restore_chrome_defaults=True,           # popups, back/forward cache etc. as in normal Chrome
    extra_args=os.environ.get("EXTRA_ARGS", ""),    # added to the launch defaults; a list or a command-line string
    extra_gpu_args=[], extra_ignore_default_args=[],
)
```

Varied pacing: give a range instead of a number, and use windows instead of a fixed interval:

```python
BrowserConfig(profile="alice", max_pages_per_day=(150, 220), min_page_interval=(6, 14))
Schedule(windows=habit_windows("alice"), skip_chance=0.1, timezone="America/Costa_Rica")
for date in visit_order(dates): ...; session.human.sleep(step_pause(10, 25))
```

`Blocked.protection` and a log line at the end of each session name the bot-protection product a site uses.

### Running on a server

Install Xvfb and a desktop-sized font set; a near-empty font list renders pages oddly:

```bash
apt-get install -y --no-install-recommends xvfb fonts-liberation fonts-liberation2 fonts-noto-color-emoji \
  fonts-dejavu-core fonts-dejavu-extra fonts-noto-core fonts-noto-cjk fonts-freefont-ttf fonts-croscore \
  fonts-crosextra-carlito fonts-crosextra-caladea fonts-urw-base35
# for gpu=True: mesa-vulkan-drivers libvulkan1, and pass /dev/dri to the container
```

## Behaviour to know

- **Blocked means stop.** On HTTP 403/429 or a challenge page, `Blocked` is raised and the runner pauses for 36 hours, even with `force=True`. There is no CAPTCHA solving or browser-fingerprint masking, so sites can tell that the browser is automated.
- **Pages run in Chromium's sandbox.** It needs a normal (non-root) user with user namespaces; as root, `SandboxUnavailable` explains the options. `verify_sandbox=True` checks chrome://sandbox at start.
- **Private networks are off limits.** All browser traffic goes through a local proxy that resolves each host, refuses loopback, private, link-local and cloud-metadata addresses, and connects only to the address it checked. Default: any public host, https only, ports 443 and 80. `BrowserConfig(egress=EgressPolicy(allowed_hosts=(".example.com",)))` narrows it; `test_hosts` is for local test sites only.
- **One sign-in attempt per run.** A wrong password isn't retried, so accounts don't get locked. Credentials are only typed on the login URL's domain (or `LoginSpec.hosts`).
- **Codes.** Only mail that arrived after the sign-in was submitted counts, from the sender's real address. Gmail needs an [app password](https://support.google.com/accounts/answer/185833), which gives access to the whole mailbox: a separate mailbox for codes is safer.
- **`data/` is private.** Profiles hold login cookies and screenshots can show account details.
- Check that a site's terms allow automated use.

## Development

```bash
pip install -e . -r requirements-dev.txt && playwright install chromium
pytest
ruff check . --select F
mypy
```

Release: set the version in `pyproject.toml`, merge, then `git tag v0.1.0 && git push origin v0.1.0`.

## License

[MIT](LICENSE)
