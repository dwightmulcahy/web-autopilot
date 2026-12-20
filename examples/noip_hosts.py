"""Sign in to No-IP with an emailed code and list the hostnames. Read-only.

NOIP_USERNAME, NOIP_PASSWORD, GMAIL_ADDRESS, GMAIL_APP_PASSWORD must be set.
"""
import logging
import os

from web_autopilot.core import (BrowserConfig, Credentials, EmailCodeReader, JobRunner, LoginFlow, LoginSpec,
                           PageContract, css, email_codes)

LOGIN = LoginSpec(
    url="https://www.noip.com/login",
    signed_in=[css("a[href='/dns/records'], a[href*='logout']")],
    username=[css("form#clogs input[name='username']")],
    password=[css("form#clogs input[name='password']")],
    submit=[css("#clogs-captcha-button")],
    code_boxes="#otp-input input",
    code_submit=[css("#ManualSubmitMfa")],
)
HOSTS = PageContract("No-IP hosts", {"host rows": "div.zone-record[data-name][data-zone]"})


def list_hosts(session):
    reader = EmailCodeReader(os.environ["GMAIL_ADDRESS"], os.environ["GMAIL_APP_PASSWORD"])
    LoginFlow(session, LOGIN, Credentials.from_env("NOIP"), email_codes(reader, "noip.com")).run().raise_for_status()
    session.open("https://my.noip.com/dns/records", look_around=True)
    session.page.locator("div.zone-record").first.wait_for()
    HOSTS.check(session.page)
    return session.page.locator("div.zone-record").evaluate_all(
        "rows => rows.map(r => `${r.dataset.name}.${r.dataset.zone}`)")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(JobRunner("noip", list_hosts, BrowserConfig(profile="noip")).run_once())
