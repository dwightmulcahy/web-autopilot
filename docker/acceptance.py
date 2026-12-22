"""Acceptance test against the running container, from the host (standard library only).

    TOKEN=$(sudo cat data/setup-token) python3 docker/acceptance.py http://localhost:8080 "docker restart app"

Sets up the admin account, imports the example automation, test-runs it against www.example.com, reads its data,
turns its schedule on, starts a long run, restarts the container mid-run, and checks that everything survived
and the cut-off run was marked interrupted. --offline skips the steps that need the internet."""
import argparse
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "acceptance passphrase 42"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, base: str):
        self.base, self.cookies = base.rstrip("/"), {}
        self.opener = urllib.request.build_opener(NoRedirect)

    def request(self, path: str, data: dict | list | None = None) -> tuple[int, dict, str]:
        body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
        req = urllib.request.Request(self.base + path, data=body, method="POST" if body is not None else "GET")
        req.add_header("Origin", self.base)
        if self.cookies:
            req.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        try:
            response = self.opener.open(req, timeout=30)
        except urllib.error.HTTPError as e:
            response = e
        for header in response.headers.get_all("Set-Cookie") or []:
            name, _, rest = header.partition("=")
            self.cookies[name.strip()] = rest.split(";", 1)[0]
        return response.status, dict(response.headers), response.read().decode("utf-8", "replace")

    def get(self, path: str) -> str:
        status, _, text = self.request(path)
        check(status == 200, f"GET {path} returned {status}")
        return text

    def post(self, path: str, data: dict, expect: int = 303) -> str:
        status, headers, text = self.request(path, data)
        check(status == expect, f"POST {path} returned {status}: {text[:300]}")
        return headers.get("location", "")

    def csrf(self, path: str = "/") -> str:
        m = re.search(r'name="csrf" value="([^"]+)"', self.get(path))
        check(m is not None, f"no form token on {path}")
        return m.group(1) if m else ""


def check(ok: bool, message: str) -> None:
    if not ok:
        sys.exit(f"FAILED: {message}")


def step(message: str) -> None:
    print(f"- {message}", flush=True)


def wait_health(c: Client, seconds: int = 90) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if '"status":"ok"' in c.request("/health")[2]:
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(2)
    sys.exit("FAILED: the app didn't become healthy")


def run_status(c: Client, run_path: str) -> str:
    m = re.search(r'<span class="status ([a-z_]+)">', c.get(run_path))
    return m.group(1) if m else "?"


def wait_run(c: Client, run_path: str, until: tuple[str, ...], seconds: int = 180) -> str:
    end = time.monotonic() + seconds
    status = "?"
    while time.monotonic() < end:
        status = run_status(c, run_path)
        if status in until:
            return status
        time.sleep(2)
    sys.exit(f"FAILED: {run_path} still {status}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("base")
    parser.add_argument("restart", help="shell command that restarts the app")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    c = Client(args.base)
    wait_health(c)

    step("first-run setup")
    c.post("/setup", {"token": os.environ["TOKEN"], "username": "admin", "password": PASSWORD, "confirm": PASSWORD})
    check("Automations" in c.get("/"), "not signed in after setup")

    step("import the example automation")
    example = (ROOT / "examples" / "automation-example.json").read_text()
    page = c.post("/automations/import", {"csrf": c.csrf(), "definition": example})
    check(page.startswith("/automations/"), f"import went to {page!r}")

    form = {"kind": "interval", "every_minutes": "60", "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
            "grace_minutes": "30", "enabled": "on"}
    refused = c.post(page + "/schedule", {"csrf": c.csrf(page), **form})
    check("test run" in c.get(refused), "an untested version could be scheduled")

    if not args.offline:
        step("test run against www.example.com")
        run = c.post(page + "/run", {"csrf": c.csrf(page), "kind": "test"})
        status = wait_run(c, run, ("succeeded", "failed", "blocked", "awaiting_approval"))
        check(status == "succeeded", f"test run {status}: {c.get(run)[:2000]}")
        data = c.get(page.rstrip("/") + "/data/page.csv")
        check("domain is for use" in data, f"extracted data: {data[:200]!r}")
        step("schedule on")
        c.post(page + "/schedule", {"csrf": c.csrf(page), **form})
        check('<span class="status succeeded">on</span>' in c.get(page), "the schedule didn't turn on")

    step("a long run, cut off by a restart")
    slow = json.loads(example)
    slow.pop("uuid", None)
    slow.update(name="Acceptance: long wait", notifications=[],
                steps=[{"type": "wait_for", "text": "text that never appears", "timeout": 120}],
                limits={"max_pages": 5, "run_timeout": 300})
    slow_page = c.post("/automations/import", {"csrf": c.csrf(), "definition": json.dumps(slow)})
    long_run = c.post(slow_page + "/run", {"csrf": c.csrf(slow_page), "kind": "manual"})
    status = wait_run(c, long_run, ("running", "failed"), 60)
    if not args.offline:
        check(status == "running", f"the long run is {status}")
        time.sleep(3)
    subprocess.run(args.restart, shell=True, check=True)
    wait_health(c)

    step("after the restart")
    check("Automations" in c.get("/"), "the session didn't survive the restart")
    if not args.offline:
        cut = run_status(c, long_run)       # interrupted if the stop killed it, cancelled if it stopped cleanly
        check(cut in ("interrupted", "cancelled"), f"the cut-off run is {cut}")
        check('<span class="status succeeded">on</span>' in c.get(page), "the schedule is off after the restart")
        check("domain is for use" in c.get(page.rstrip("/") + "/data/page.csv"), "the data is gone")
    runs = c.get("/runs")
    check(runs.count('href="/runs/') >= (1 if args.offline else 2), "run history is missing")
    print("acceptance passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
